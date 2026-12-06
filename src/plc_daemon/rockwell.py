"""Driver Rockwell / Allen-Bradley su EtherNet/IP (CIP), basato sulla libreria pycomm3.

Famiglie (impostazione `family` della connessione):
  logix     ControlLogix, CompactLogix, GuardLogix: tag per nome
            es. Motor_Start, Program:MainProgram.Speed, Recipe.Temp, Values[3], Status.5 (bit di un DINT)
  micro800  Micro820/850/870: tag globali per nome (niente tag di programma)
  slc       SLC 500, MicroLogix 1100/1400, PLC-5 via EtherNet/IP: indirizzi dei file dati
            es. N7:0, F8:2, B3:0/5, T4:0.ACC, ST9:0
Impostazioni: host (IP), slot (ControlLogix: slot della CPU nel rack, default 0), path (percorso
CIP completo, sostituisce host/slot), poll_ms, timeout_s.

Ogni connessione usa un solo thread per le chiamate a pycomm3 (la libreria è sincrona e non
gestisce chiamate concorrenti). Le letture di più tag vanno in un'unica richiesta multipla
(Logix); pycomm3 le spezza da sé se superano la dimensione del pacchetto.
"""

from __future__ import annotations

import re
from typing import Any

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError, TagCommunicationError
from scada_core.models import TagDefinition, TagValue
from scada_core.registry import TagRegistry

from .polling import PollingTagSource, describe, soft_coerce

FAMILIES = ("logix", "micro800", "slc")

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_INDEX = r"(?:\[\s*\d+\s*(?:,\s*\d+\s*){0,2}\])?"
_LOGIX = re.compile(rf"^(?:Program:{_IDENT}\.)?{_IDENT}{_INDEX}(?:\.(?:{_IDENT}{_INDEX}|\d+))*(?:\{{\d+\}})?$")
_SLC = re.compile(r"^(?:[ONBTCRSFAILDM]|ST|MG|PD|PLC)\d{0,3}:\d{1,3}(?:/\d{1,2}|\.(?:\d{1,2}|[A-Z]{2,3}))?(?:\{\d+\})?$|^B\d{1,3}/\d{1,5}$", re.IGNORECASE)


def validate_address(text: str) -> str:
    """"" se `text` è un tag Logix o un indirizzo SLC/MicroLogix valido."""
    address = text.strip()
    if _LOGIX.match(address) or _SLC.match(address):
        return ""
    return (f"indirizzo Rockwell {text!r} non valido: atteso un nome di tag (Motor_Start, Program:Main.Speed, "
            "Values[3], Status.5) oppure un indirizzo SLC/MicroLogix (N7:0, F8:2, B3:0/5, T4:0.ACC)")


def _pycomm3() -> Any:
    try:
        import pycomm3
    except ImportError:
        raise ConfigError("driver Rockwell: manca la libreria pycomm3 (pip install pycomm3)") from None
    return pycomm3


class RockwellTagSource(PollingTagSource):
    driver_label = "Rockwell"

    def __init__(self, registry: TagRegistry, *, path: str, family: str = "logix", **kwargs: Any) -> None:
        super().__init__(registry, **kwargs)
        if family not in FAMILIES:
            raise ConfigError(f"driver Rockwell: family {family!r} non valida (ammesse {', '.join(FAMILIES)})")
        self.path = path
        self.family = family
        self.driver: Any = None
        self.invalid = {d.name: msg for d in registry if (msg := validate_address(d.node_id))}

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "RockwellTagSource":
        from scada_core.connections import driver_settings

        settings = driver_settings(config, spec)
        return cls(
            registry,
            path=connection_path(settings, spec.name),
            family=str(settings.get("family") or "logix").lower(),
            name=spec.name,
            poll_ms=float(settings.get("poll_ms") or 500),
            timeout_s=float(settings.get("timeout_s") or 3.0),
            reconnect=settings.get("reconnect") or None,
        )

    # ---- connessione (tutto nel thread della connessione) ----
    def _make_driver(self) -> Any:
        pycomm3 = _pycomm3()
        if self.family == "slc":
            driver = pycomm3.SLCDriver(self.path)
        else:
            program_tags = any(d.node_id.strip().lower().startswith("program:") for d in self.registry)
            driver = pycomm3.LogixDriver(self.path, init_tags=True, init_program_tags=program_tags)
        driver._cfg["socket_timeout"] = self.timeout_s   # pycomm3 non lo espone nel costruttore
        return driver

    def _open_sync(self) -> None:
        driver = self._make_driver()
        if not driver.open():
            raise TagCommunicationError(f"connessione a {self.path} rifiutata")
        self.driver = driver

    def _close_sync(self) -> None:
        driver, self.driver = self.driver, None
        if driver is not None:
            try:
                driver.close()
            except Exception:
                pass

    async def _open(self) -> None:
        await self._blocking(self._close_sync)
        await self._blocking(self._open_sync)

    async def _close(self) -> None:
        if self.driver is not None:
            await self._blocking(self._close_sync)

    async def _read(self, names: list[str]) -> dict[str, TagValue]:
        results = {n: TagValue.bad(n, self.invalid[n]) for n in names if n in self.invalid}
        wanted = [n for n in names if n not in results]
        if not wanted:
            return results
        addresses = list(dict.fromkeys(self.registry.get(n).node_id.strip() for n in wanted))
        replies = await self._blocking(self._read_sync, addresses)
        by_address = dict(zip(addresses, replies))
        for name in wanted:
            definition = self.registry.get(name)
            reply = by_address.get(definition.node_id.strip())
            if reply is None:
                results[name] = TagValue.bad(name, "nessuna risposta per il tag")
            elif reply.error:
                results[name] = TagValue.bad(name, str(reply.error))
            else:
                results[name] = TagValue(name, soft_coerce(definition, reply.value))
        return results

    def _read_sync(self, addresses: list[str]) -> list[Any]:
        if self.driver is None or not self.driver.connected:
            raise TagCommunicationError("connessione EtherNet/IP chiusa")
        replies = self.driver.read(*addresses)
        replies = list(replies) if isinstance(replies, list) else [replies]
        if replies and all(r.error and _is_comm_error(str(r.error)) for r in replies):
            raise TagCommunicationError(str(replies[0].error))   # nessun tag letto: connessione persa
        return replies

    async def _write(self, definition: TagDefinition, value: Any) -> None:
        if definition.name in self.invalid:
            raise TagCommunicationError(f"tag {definition.name}: {self.invalid[definition.name]}")
        reply = await self._blocking(self._write_sync, definition.node_id.strip(), value)
        if reply.error:
            raise TagCommunicationError(f"scrittura di {definition.name} rifiutata dal PLC: {reply.error}")

    def _write_sync(self, address: str, value: Any) -> Any:
        if self.driver is None or not self.driver.connected:
            raise TagCommunicationError("connessione EtherNet/IP chiusa")
        return self.driver.write((address, value))


def _is_comm_error(text: str) -> bool:
    text = text.lower()
    return any(word in text for word in ("socket", "connection", "timed out", "timeout", "commerror", "failed to send", "failed to receive"))


def connection_path(settings: dict[str, Any], name: str = "") -> str:
    """Percorso CIP per pycomm3: `path` se indicato, altrimenti host (ControlLogix: host/slot)."""
    path = str(settings.get("path") or "").strip()
    if path:
        return path
    host = str(settings.get("host") or "").strip()
    if not host:
        raise ConfigError(f"connessione {name}: manca l'indirizzo IP del PLC (host)")
    family = str(settings.get("family") or "logix").lower()
    slot = settings.get("slot")
    if family == "logix" and slot not in (None, ""):
        try:
            return f"{host}/{int(slot)}"
        except (TypeError, ValueError):
            raise ConfigError(f"connessione {name}: slot deve essere un intero") from None
    return host


def probe_connection(config: ConfigFile, spec: Any) -> str:
    """Prova di connessione (editor delle connessioni): modello e stato del PLC, o eccezione."""
    source = RockwellTagSource.from_connection(TagRegistry(), config, spec)

    def run() -> str:
        source._open_sync()
        try:
            info = dict(getattr(source.driver, "info", {}) or {})
        finally:
            source._close_sync()
        parts = [info.get("product_name") or info.get("product_type") or "PLC"]
        revision = info.get("revision")
        if isinstance(revision, dict):
            parts.append(f"rev. {revision.get('major')}.{revision.get('minor')}")
        if info.get("name"):
            parts.append(f"programma {info['name']}")
        if info.get("keyswitch"):
            parts.append(str(info["keyswitch"]))
        return f"connesso a {source.path}: " + ", ".join(str(p) for p in parts)

    try:
        return run()
    except ConfigError:
        raise
    except Exception as exc:
        raise TagCommunicationError(f"connessione a {source.path} non riuscita: {describe(exc)}") from exc

