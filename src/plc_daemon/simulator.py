"""PLC simulato: server OPC UA che espone i tag della tabella con gli stessi node_id.

Serve a provare il daemon end-to-end senza S7-1500 e nei test d'integrazione.
I tag in sola lettura sono animati con le regole della sezione `mock.simulation`;
quelli scrivibili mantengono il valore scritto dai client (e possono pilotare i `follow`).

    python -m plc_daemon.simulator -c config/plant.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
from typing import Any

from asyncua import Server, ua
from asyncua.common.node import Node
from loguru import logger

from scada_core.config import ConfigFile
from scada_core.logging_setup import setup_logging
from scada_core.registry import TagRegistry
from scada_core.runtime import run_service
from scada_core.simulation import Simulator, default_value
from scada_core.sources import load_registry


S7_PATH = re.compile(r'"([^"]*)"')


def _browse_name(tag_name: str, nid: ua.NodeId) -> str:
    """Nome del nodo come su un S7-1500: l'ultimo elemento del NodeId ("DB"."Temp" → Temp)."""
    parts = S7_PATH.findall(nid.Identifier) if isinstance(nid.Identifier, str) else []
    return parts[-1] if len(parts) >= 2 else tag_name


class SimulatedPlc:
    def __init__(
        self,
        registry: TagRegistry,
        endpoint: str = "opc.tcp://127.0.0.1:4840",
        *,
        simulation: dict[str, Any] | None = None,
        update_interval_s: float = 0.25,
        animate: bool = True,
    ) -> None:
        self.registry = registry
        self.endpoint = endpoint
        self._simulator = Simulator(registry, simulation)
        self._interval = update_interval_s
        self._animate = animate
        self._server: Server | None = None
        self._nodes: dict[str, Node] = {}
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        server = Server()
        await server.init()
        server.set_endpoint(self.endpoint)
        server.set_server_name("scada-lite PLC simulator")
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])

        node_ids = {tag.name: ua.NodeId.from_string(tag.node_id) for tag in self.registry}
        max_ns = max((nid.NamespaceIndex for nid in node_ids.values()), default=1)
        namespaces = await server.get_namespace_array()
        while len(namespaces) <= max_ns:
            await server.register_namespace(f"urn:scada-lite:sim:ns{len(namespaces)}")
            namespaces = await server.get_namespace_array()

        initial = self._simulator.initial_values()
        parents = await self._build_folders(server, node_ids)
        for tag in self.registry:
            nid = node_ids[tag.name]
            node = await parents[tag.name].add_variable(
                nid,
                ua.QualifiedName(_browse_name(tag.name, nid), nid.NamespaceIndex),
                initial.get(tag.name, default_value(tag.data_type)),
                varianttype=ua.VariantType[tag.data_type.value],
            )
            if tag.writable:
                await node.set_writable()
            self._nodes[tag.name] = node

        await server.start()
        self._server = server
        if self._animate:
            self._task = asyncio.create_task(self._run(), name="plc-sim")
        logger.info("PLC simulato in ascolto su {} ({} tag)", self.endpoint, len(self._nodes))

    @staticmethod
    async def _build_folders(server: Server, node_ids: dict[str, ua.NodeId]) -> dict[str, Node]:
        """Struttura simile a un S7-1500: PLC > DataBlocksGlobal > DB > strutture > variabili.

        Le cartelle si ricavano dai NodeId nel formato S7 (ns=3;s="DB"."struttura"."variabile");
        gli altri tag stanno direttamente sotto il nodo del PLC.
        """
        ns = max((nid.NamespaceIndex for nid in node_ids.values()), default=1)
        plc = await server.nodes.objects.add_object(ua.NodeId("PLC_Simulato", ns), ua.QualifiedName("PLC_Simulato", ns))
        blocks = await plc.add_folder(ua.NodeId("DataBlocksGlobal", ns), ua.QualifiedName("DataBlocksGlobal", ns))
        folders: dict[tuple[int, tuple[str, ...]], Node] = {}
        parents: dict[str, Node] = {}
        for name, nid in node_ids.items():
            parts = S7_PATH.findall(nid.Identifier) if isinstance(nid.Identifier, str) else []
            if len(parts) < 2 or '"' + '"."'.join(parts) + '"' != nid.Identifier:
                parents[name] = plc
                continue
            parent = blocks
            for depth in range(1, len(parts)):
                key = (nid.NamespaceIndex, tuple(parts[:depth]))
                if key not in folders:
                    folder_id = ua.NodeId('"' + '"."'.join(parts[:depth]) + '"', nid.NamespaceIndex)
                    qname = ua.QualifiedName(parts[depth - 1], nid.NamespaceIndex)
                    folders[key] = await parent.add_object(folder_id, qname)
                parent = folders[key]
            parents[name] = parent
        return parents

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._server is not None:
            await self._server.stop()
            self._server = None

    async def get_value(self, name: str) -> Any:
        return await self._nodes[name].read_value()

    async def set_value(self, name: str, value: Any) -> None:
        tag = self.registry.get(name)
        await self._nodes[name].write_value(ua.DataValue(ua.Variant(value, ua.VariantType[tag.data_type.value])))

    async def _run(self) -> None:
        t0 = time.monotonic()
        last = 0.0
        while True:
            await asyncio.sleep(self._interval)
            t = time.monotonic() - t0
            values = {name: await node.read_value() for name, node in self._nodes.items()}
            for name, value in self._simulator.step(t, t - last, values).items():
                if values.get(name) != value:
                    await self.set_value(name, value)
            last = t


LOCAL_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0", "::1")


def simulated_endpoints(config: ConfigFile, registry: TagRegistry) -> list[tuple[str, str, TagRegistry]]:
    """(connessione, endpoint, tag) da simulare: le connessioni OPC UA su questo computer."""
    from urllib.parse import urlparse

    from scada_core.connections import driver_settings, load_connections

    specs = load_connections(config)
    groups = registry.by_connection(specs[0].name)
    result = []
    for spec in specs:
        if spec.driver != "opcua" or not groups.get(spec.name):
            continue
        endpoint = str(driver_settings(config, spec).get("endpoint", ""))
        if urlparse(endpoint).hostname not in LOCAL_HOSTS:
            logger.info("Connessione {}: {} non è locale, non simulata", spec.name, endpoint)
            continue
        result.append((spec.name, endpoint, registry.subset(t.name for t in groups[spec.name])))
    return result


async def _serve(stop: asyncio.Event, config: ConfigFile, endpoint: str | None) -> None:
    from scada_core.simulation import simulation_for

    registry = load_registry(config)
    mock = config.section("mock")
    targets = [("--endpoint", endpoint, registry)] if endpoint else simulated_endpoints(config, registry)
    if not targets:
        logger.error("Nessuna connessione OPC UA locale da simulare")
        return
    plcs = [
        SimulatedPlc(
            subset,
            url,
            simulation=simulation_for(subset, mock.get("simulation") or {}),
            update_interval_s=float(mock.get("update_interval_s", 0.25)),
        )
        for _name, url, subset in targets
    ]
    for plc in plcs:
        await plc.start()
    try:
        await stop.wait()
    finally:
        for plc in plcs:
            await plc.stop()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="PLC simulato via OPC UA per sviluppo e test")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    parser.add_argument("--endpoint", help="un solo server con tutti i tag (default: uno per connessione OPC UA locale)")
    args = parser.parse_args(argv)
    config = ConfigFile.load(args.config)
    setup_logging(config.section("logging"), base_dir=config.base_dir, component="simulator")
    sys.exit(run_service(lambda stop: _serve(stop, config, args.endpoint)))


if __name__ == "__main__":
    main()
