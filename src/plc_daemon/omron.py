"""Driver Omron FINS (CJ, CS, CP, NJ/NX con variabili mappate in memoria), su UDP o TCP.

Impostazioni della connessione (connections.yaml): host, port (9600), protocol (udp | tcp),
dest_node / source_node (vuoto = automatici: ultimo ottetto degli indirizzi IP), dest_net,
word_order (low_first | high_first), poll_ms, timeout_s. Indirizzi dei tag: vedi `fins.py`.
Le letture sono raggruppate in blocchi contigui per area, così molti tag costano poche richieste.
"""

from __future__ import annotations

import asyncio
from typing import Any

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError, TagCommunicationError
from scada_core.models import TagDefinition, TagValue
from scada_core.registry import TagRegistry

from .fins import FINS_PORT, FinsAddress, FinsClient, FinsError, decode, encode, parse_address, plan_reads, word_count
from .polling import PollingTagSource, describe, soft_coerce


def _optional_int(value: Any, what: str) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{what} deve essere un intero") from None


class OmronFinsTagSource(PollingTagSource):
    driver_label = "Omron"

    def __init__(self, registry: TagRegistry, client: FinsClient, *, high_first: bool = False, **kwargs: Any) -> None:
        super().__init__(registry, **kwargs)
        self.client = client
        self.high_first = high_first
        self.addresses: dict[str, FinsAddress] = {}
        self.invalid: dict[str, str] = {}
        for definition in registry:
            try:
                self.addresses[definition.name] = parse_address(definition.node_id)
            except ValueError as exc:
                self.invalid[definition.name] = str(exc)

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "OmronFinsTagSource":
        from scada_core.connections import driver_settings

        settings = driver_settings(config, spec)
        host = str(settings.get("host") or "").strip()
        if not host:
            raise ConfigError(f"connessione {spec.name}: manca l'indirizzo IP del PLC (host)")
        protocol = str(settings.get("protocol") or "udp").lower()
        if protocol not in ("udp", "tcp"):
            raise ConfigError(f"connessione {spec.name}: protocol deve essere udp o tcp")
        timeout = float(settings.get("timeout_s") or 2.0)
        client = FinsClient(
            host,
            int(settings.get("port") or FINS_PORT),
            protocol=protocol,
            dest_node=_optional_int(settings.get("dest_node"), "dest_node"),
            source_node=_optional_int(settings.get("source_node"), "source_node"),
            dest_net=_optional_int(settings.get("dest_net"), "dest_net") or 0,
            timeout_s=timeout,
        )
        return cls(
            registry,
            client,
            high_first=str(settings.get("word_order") or "low_first") == "high_first",
            name=spec.name,
            poll_ms=float(settings.get("poll_ms") or 500),
            timeout_s=timeout,
            reconnect=settings.get("reconnect") or None,
        )

    async def _open(self) -> None:
        await self.client.close()
        await self.client.open()
        await self.client.controller_model()   # verifica che il PLC risponda davvero (UDP non ha connessione)

    async def _close(self) -> None:
        await self.client.close()

    async def _read(self, names: list[str]) -> dict[str, TagValue]:
        results: dict[str, TagValue] = {}
        items: list[tuple[str, FinsAddress, int]] = []
        for name in names:
            if name in self.invalid:
                results[name] = TagValue.bad(name, self.invalid[name])
                continue
            definition = self.registry.get(name)
            address = self.addresses[name]
            items.append((name, address, word_count(address, definition.data_type)))
        memory: dict[tuple[str, int], int] = {}
        for area, start, count in plan_reads([(a, c) for _n, a, c in items]):
            try:
                words = await self.client.read_words(area, start, count)
            except FinsError as exc:
                # area o indirizzo rifiutati: BAD solo i tag di questo blocco, la connessione resta
                for name, address, size in items:
                    if address.area == area and start <= address.word < start + count:
                        results[name] = TagValue.bad(name, str(exc))
                continue
            memory.update({(area, start + i): w for i, w in enumerate(words)})
        for name, address, size in items:
            if name in results:
                continue
            definition = self.registry.get(name)
            try:
                words = [memory[(address.area, address.word + i)] for i in range(size)]
                value = decode(words, address, definition.data_type, self.high_first)
            except (KeyError, ValueError, UnicodeError) as exc:
                results[name] = TagValue.bad(name, f"decodifica fallita: {describe(exc)}")
                continue
            results[name] = TagValue(name, soft_coerce(definition, value))
        return results

    async def _write(self, definition: TagDefinition, value: Any) -> None:
        if definition.name in self.invalid:
            raise TagCommunicationError(f"tag {definition.name}: {self.invalid[definition.name]}")
        address = self.addresses[definition.name]
        try:
            if address.bit is not None:
                await self.client.write_bit(address, bool(value))
            else:
                await self.client.write_words(address, encode(value, address, definition.data_type, self.high_first))
        except FinsError as exc:
            raise TagCommunicationError(f"scrittura di {definition.name} rifiutata dal PLC: {exc}") from exc


def probe_connection(config: ConfigFile, spec: Any) -> str:
    """Prova di connessione (editor delle connessioni): modello del PLC o eccezione."""
    source = OmronFinsTagSource.from_connection(TagRegistry(), config, spec)

    async def run() -> str:
        try:
            await source.client.open()
            model = await source.client.controller_model()
        finally:
            await source.client.close()
        return f"connesso a {source.client.host} (FINS/{source.client.protocol.upper()}, nodo {source.client.dest_node}): {model}"

    return asyncio.run(run())

