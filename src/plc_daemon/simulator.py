"""PLC simulato: server OPC UA che espone i tag della tabella con gli stessi node_id.

Serve a provare il daemon end-to-end senza S7-1500 e nei test d'integrazione.
I tag in sola lettura sono animati con le regole della sezione `mock.simulation`;
quelli scrivibili mantengono il valore scritto dai client (e possono pilotare i `follow`).

    python -m plc_daemon.simulator -c config/plant.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import time
from typing import Any

from asyncua import Server, ua
from asyncua.common.node import Node
from loguru import logger

from scada_core.config import ConfigFile
from scada_core.logging_setup import setup_logging
from scada_core.registry import TagRegistry
from scada_core.simulation import Simulator, default_value
from scada_core.sources import load_registry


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
        objects = server.nodes.objects
        for tag in self.registry:
            nid = node_ids[tag.name]
            node = await objects.add_variable(
                nid,
                ua.QualifiedName(tag.name, nid.NamespaceIndex),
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


async def _serve(config: ConfigFile, endpoint: str) -> None:
    registry = load_registry(config)
    mock = config.section("mock")
    plc = SimulatedPlc(
        registry,
        endpoint,
        simulation=mock.get("simulation") or {},
        update_interval_s=float(mock.get("update_interval_s", 0.25)),
    )
    await plc.start()
    try:
        await asyncio.Event().wait()
    finally:
        await plc.stop()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="PLC simulato via OPC UA per sviluppo e test")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    parser.add_argument("--endpoint", help="default: opcua.endpoint della configurazione")
    args = parser.parse_args(argv)
    config = ConfigFile.load(args.config)
    setup_logging(config.section("logging"), base_dir=config.base_dir, component="simulator")
    endpoint = args.endpoint or config.section("opcua").get("endpoint", "opc.tcp://127.0.0.1:4840")
    try:
        asyncio.run(_serve(config, endpoint))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
