"""Sorgente tag OPC UA (S7-1500 o qualunque server OPC UA) basata su asyncua.

Caratteristiche:
- connessione supervisionata con riconnessione e backoff esponenziale (config `opcua.reconnect`);
- subscription OPC UA create on-demand quando un tag riceve il primo iscritto e ricreate a ogni
  riconnessione;
- un tag che non risponde (node_id errato, nodo inesistente, errore di lettura) produce qualità
  BAD e un log, ma non ferma il daemon;
- scrittura consentita solo sui tag `writable=true`, con il VariantType esatto richiesto dal PLC
  e senza timestamp (l'S7-1500 rifiuta le scritture che li contengono);
- ora dei campioni (`timestamps`): di norma quella di ricezione sul PC, così trend e storico non
  dipendono dall'orologio del PLC; lo sfasamento dell'orologio del PLC viene comunque misurato
  sulle variazioni e segnalato nel log se supera CLOCK_SKEW_WARN_S.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timezone
from typing import Any

from asyncua import Client, ua
from asyncua.common.node import Node
from asyncua.common.subscription import Subscription as UaSubscription
from asyncua.crypto import security_policies
from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import SourceNotConnectedError, TagCommunicationError
from scada_core.interfaces import BaseTagSource
from scada_core.models import Quality, TagValue, utc_now
from scada_core.registry import TagRegistry

from .config import OpcUaConfig

CLOCK_SKEW_WARN_S = 60.0       # sfasamento dell'orologio del PLC oltre il quale si avvisa
CLOCK_SKEW_REPEAT_S = 600.0    # al massimo un avviso ogni 10 minuti

_POLICIES = {
    "Basic256Sha256": security_policies.SecurityPolicyBasic256Sha256,
    "Aes128Sha256RsaOaep": security_policies.SecurityPolicyAes128Sha256RsaOaep,
    "Aes256Sha256RsaPss": security_policies.SecurityPolicyAes256Sha256RsaPss,
}
_MODES = {
    "Sign": ua.MessageSecurityMode.Sign,
    "SignAndEncrypt": ua.MessageSecurityMode.SignAndEncrypt,
}


async def create_client(cfg: OpcUaConfig) -> Client:
    """Client asyncua configurato (utente, sicurezza, timeout) ma non ancora connesso."""
    client = Client(cfg.endpoint, timeout=cfg.timeout_s, watchdog_intervall=cfg.watchdog_interval_s)
    client.application_uri = cfg.application_uri
    client.session_timeout = int(cfg.session_timeout_s * 1000)
    client.name = client.description = "scada-lite"
    if cfg.username:
        client.set_user(cfg.username)
    if cfg.password:
        client.set_password(cfg.password)
    if cfg.security.enabled:
        sec = cfg.security
        await client.set_security(
            _POLICIES[sec.policy],
            str(sec.certificate),
            str(sec.private_key),
            private_key_password=sec.private_key_password,
            server_certificate=str(sec.server_certificate) if sec.server_certificate else None,
            mode=_MODES.get(sec.mode, ua.MessageSecurityMode.SignAndEncrypt),
        )
    return client


def format_skew(seconds: float) -> str:
    s = abs(int(round(seconds)))
    if s >= 86400:
        return f"{s // 86400} g {s % 86400 // 3600} h"
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60} min"
    if s >= 60:
        return f"{s // 60} min {s % 60} s"
    return f"{s} s"


def validate_node_id(address: str) -> str:
    """Messaggio d'errore se `address` non è un NodeId OPC UA valido ("" se va bene)."""
    try:
        ua.NodeId.from_string(address.strip())
    except Exception as exc:
        return f"NodeId non valido: {exc}"
    return ""


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


def data_value_to_tag_value(name: str, dv: ua.DataValue, source_time: bool = False) -> TagValue:
    """`source_time`: usa l'ora del PLC (SourceTimestamp); altrimenti l'ora di ricezione sul PC."""
    status = dv.StatusCode or ua.StatusCode()
    if status.is_good():
        quality = Quality.GOOD
    elif status.is_uncertain():
        quality = Quality.UNCERTAIN
    else:
        quality = Quality.BAD
    value = dv.Value.Value if dv.Value is not None else None
    timestamp = (dv.SourceTimestamp or dv.ServerTimestamp or utc_now()) if source_time else utc_now()
    return TagValue(name, value, quality, timestamp, status="" if quality is Quality.GOOD else status.name)


class OpcUaTagSource(BaseTagSource):
    def __init__(self, registry: TagRegistry, config: OpcUaConfig, name: str = "") -> None:
        super().__init__(registry)
        self.config = config
        self.name = name or config.endpoint
        self._client: Client | None = None
        self._nodes: dict[str, Node] = {}
        self._node_ids: dict[str, ua.NodeId] = {}
        self._invalid: dict[str, str] = {}
        self._names_by_node: dict[ua.NodeId, list[str]] = {}
        # una subscription OPC UA per intervallo di aggiornamento (poll_ms dei tag)
        self._subscriptions: dict[float, UaSubscription] = {}
        self._monitored: dict[ua.NodeId, tuple[float, int]] = {}
        self._sub_lock = asyncio.Lock()
        self._supervisor: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._lost_event: asyncio.Event | None = None
        self._lost_reason = ""
        self._attempted = False  # True dopo il primo tentativo di connessione (riuscito o no)
        self._background: set[asyncio.Task[Any]] = set()
        self._source_time = config.timestamps == "plc"
        self._notified: set[ua.NodeId] = set()      # nodi che hanno già mandato la prima notifica
        self.clock_skew_s: float | None = None      # orologio del PLC meno orologio del PC (ultima misura)
        self._skew_warned_at = -CLOCK_SKEW_REPEAT_S

        for definition in registry:
            try:
                node_id = ua.NodeId.from_string(definition.node_id)
            except Exception as exc:
                self._invalid[definition.name] = f"node_id non valido: {exc}"
                logger.error("Tag {}: node_id {!r} non valido ({}); il tag sarà BAD", definition.name, definition.node_id, exc)
                continue
            self._node_ids[definition.name] = node_id
            self._names_by_node.setdefault(node_id, []).append(definition.name)

    @classmethod
    def from_config(cls, registry: TagRegistry, config: ConfigFile) -> "OpcUaTagSource":
        return cls(registry, OpcUaConfig.from_config(config))

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "OpcUaTagSource":
        """Connessione di `connections.yaml`: sezione opcua di plant.yaml + impostazioni proprie."""
        from scada_core.connections import driver_settings

        try:
            opcua = OpcUaConfig.from_dict(driver_settings(config, spec), config)
        except Exception as exc:
            raise type(exc)(f"connessione {spec.name}: {exc}") from None
        return cls(registry, opcua, spec.name)

    def poll_interval_ms(self, name: str) -> float:
        return float(self.registry.get(name).poll_ms or self.config.publishing_interval_ms)

    # ---- ciclo di vita ---------------------------------------------------
    async def start(self) -> None:
        if self._supervisor is not None:
            return
        self._stop_event = asyncio.Event()
        self._lost_event = asyncio.Event()
        self._supervisor = asyncio.create_task(self._supervise(), name="opcua-supervisor")

    async def stop(self) -> None:
        if self._supervisor is None:
            return
        assert self._stop_event is not None
        self._stop_event.set()
        self._supervisor.cancel()
        try:
            await self._supervisor
        except asyncio.CancelledError:
            pass
        self._supervisor = None
        await self._teardown()
        self._set_connected(False)
        for task in list(self._background):
            task.cancel()
        logger.info("Sorgente OPC UA fermata")

    @property
    def _stopping(self) -> bool:
        return self._stop_event is not None and self._stop_event.is_set()

    async def _supervise(self) -> None:
        backoff = self.config.make_backoff()
        while not self._stopping:
            try:
                await self._connect()
                self._attempted = True
                backoff.reset()
                self._set_connected(True)
                logger.success("Connesso al server OPC UA {} ({})", self.config.endpoint, self.name)
                await self._sync_subscriptions()
                await self._watch_connection()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._stopping:
                    state = "persa" if self.connected else "non riuscita"
                    logger.warning("Connessione OPC UA {} {} ({}): {}", self.name, state, self.config.endpoint, _describe(exc))
            self._attempted = True
            self._set_connected(False)
            self._mark_all_bad("Connessione OPC UA assente")
            await self._teardown()
            if self._stopping:
                break
            delay = backoff.next_delay()
            logger.info("{}: nuovo tentativo di connessione tra {:.1f} s (tentativo {})", self.name, delay, backoff.attempt)
            assert self._stop_event is not None
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _connect(self) -> None:
        client = await create_client(self.config)
        self._client = client
        assert self._lost_event is not None
        self._lost_event.clear()
        self._lost_reason = ""
        if hasattr(client, "connection_lost_callback"):
            client.connection_lost_callback = self._on_connection_lost
        await client.connect()
        self._nodes = {name: client.get_node(node_id) for name, node_id in self._node_ids.items()}

    async def _on_connection_lost(self, exc: Exception) -> None:
        self._lost_reason = _describe(exc)
        if self._lost_event is not None:
            self._lost_event.set()

    async def _watch_connection(self) -> None:
        """Ritorna (sollevando) solo quando la connessione è persa."""
        assert self._client is not None and self._lost_event is not None
        while not self._stopping:
            try:
                await asyncio.wait_for(self._lost_event.wait(), timeout=self.config.watchdog_interval_s)
            except asyncio.TimeoutError:
                # Sonda esplicita: rileva anche connessioni "morte ma non chiuse".
                await asyncio.wait_for(self._client.nodes.server_state.read_value(), timeout=self.config.timeout_s)
                continue
            raise TagCommunicationError(self._lost_reason or "connessione persa")

    async def _teardown(self) -> None:
        client, self._client = self._client, None
        self._subscriptions.clear()
        self._monitored.clear()
        self._nodes.clear()
        if client is None:
            return
        try:
            await asyncio.wait_for(client.disconnect(), timeout=self.config.timeout_s)
        except Exception as exc:
            logger.debug("Disconnessione non pulita: {}", _describe(exc))

    # ---- subscription ----------------------------------------------------
    def _on_first_subscriber(self, name: str) -> None:
        if name in self._invalid:
            self._dispatch(TagValue.bad(name, self._invalid[name]))
        elif self.connected:
            self._spawn(self._sync_subscriptions())
        elif self._attempted and name not in self._cache:
            # Solo se un tentativo è già fallito: all'avvio non si registrano BAD spuri.
            self._dispatch(TagValue.bad(name, "Connessione OPC UA assente"))

    def _on_last_unsubscribe(self, name: str) -> None:
        node_id = self._node_ids.get(name)
        if node_id is None or node_id not in self._monitored:
            return
        if any(other in self._subscribers for other in self._names_by_node[node_id]):
            return  # altri tag usano lo stesso nodo
        interval, handle = self._monitored.pop(node_id)
        subscription = self._subscriptions.get(interval)
        if subscription is not None and self.connected:
            self._spawn(self._unsubscribe_handle(subscription, handle))

    async def _unsubscribe_handle(self, subscription: UaSubscription, handle: int) -> None:
        try:
            await subscription.unsubscribe(handle)
        except Exception as exc:
            logger.debug("Unsubscribe fallito: {}", _describe(exc))

    async def _sync_subscriptions(self) -> None:
        """Crea i monitored item per tutti i tag con iscritti non ancora monitorati."""
        async with self._sub_lock:
            if not self.connected or self._client is None:
                return
            pending: dict[float, dict[ua.NodeId, str]] = {}
            for name in self.subscribed_names():
                if name in self._invalid:
                    self._dispatch(TagValue.bad(name, self._invalid[name]))
                    continue
                node_id = self._node_ids[name]
                if node_id not in self._monitored and not any(node_id in group for group in pending.values()):
                    pending.setdefault(self.poll_interval_ms(name), {})[node_id] = name
            for interval, group in sorted(pending.items()):
                await self._subscribe_group(interval, group)
            logger.debug("{}: monitorati {} nodi in {} subscription", self.name, len(self._monitored), len(self._subscriptions))

    async def _subscribe_group(self, interval: float, group: dict[ua.NodeId, str]) -> None:
        """Monitored item per i nodi di `group`, nella subscription con il loro intervallo."""
        assert self._client is not None
        try:
            subscription = self._subscriptions.get(interval)
            if subscription is None:
                subscription = await self._client.create_subscription(interval, self)
                self._subscriptions[interval] = subscription
            sampling = min(self.config.sampling_interval_ms, interval / 2)
            results = await subscription.subscribe_data_change([self._nodes[name] for name in group.values()], sampling_interval=sampling)
        except Exception as exc:
            logger.error("{}: creazione subscription ({} ms) fallita: {}", self.name, interval, _describe(exc))
            for node_id in group:
                for name in self._names_by_node[node_id]:
                    if name in self._subscribers:
                        self._dispatch(TagValue.bad(name, f"subscription fallita: {_describe(exc)}"))
            return
        for (node_id, name), result in zip(group.items(), results):
            if isinstance(result, ua.StatusCode):
                logger.warning("Tag {} ({}): subscription rifiutata dal server: {}", name, node_id.to_string(), result.name)
                for alias in self._names_by_node[node_id]:
                    if alias in self._subscribers:
                        self._dispatch(TagValue.bad(alias, result.name))
            else:
                self._monitored[node_id] = (interval, result)

    # Callback chiamate da asyncua (handler della subscription)
    def datachange_notification(self, node: Node, val: Any, data: Any) -> None:
        dv = data.monitored_item.Value
        self._check_clock(node.nodeid, dv)
        for name in self._names_by_node.get(node.nodeid, ()):
            if name in self._subscribers:
                self._dispatch(data_value_to_tag_value(name, dv, self._source_time))

    def _check_clock(self, node_id: ua.NodeId, dv: ua.DataValue) -> None:
        """Misura lo sfasamento dell'orologio del PLC. La prima notifica di un nodo porta l'ora
        dell'ultima variazione (anche vecchia di ore): si misura solo dalle successive, che sono
        variazioni appena avvenute."""
        if node_id not in self._notified:
            self._notified.add(node_id)
            return
        stamp = dv.SourceTimestamp
        if stamp is None:
            return
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        skew = (stamp - utc_now()).total_seconds()
        self.clock_skew_s = skew
        if abs(skew) < CLOCK_SKEW_WARN_S:
            return
        now = time.monotonic()
        if now - self._skew_warned_at < CLOCK_SKEW_REPEAT_S:
            return
        self._skew_warned_at = now
        if self._source_time:
            logger.warning(
                "{}: l'orologio del PLC è {} di {} rispetto a questo PC e timestamps è 'plc': trend e storico"
                " risultano spostati nel tempo. Sincronizza l'orologio del PLC (NTP) o usa timestamps: pc",
                self.name, "avanti" if skew > 0 else "indietro", format_skew(skew),
            )
        else:
            logger.warning(
                "{}: l'orologio del PLC è {} di {} rispetto a questo PC (i campioni usano l'ora del PC: trend e storico corretti)",
                self.name, "avanti" if skew > 0 else "indietro", format_skew(skew),
            )

    def status_change_notification(self, status: Any) -> None:
        logger.warning("Cambio di stato della subscription OPC UA: {}", status)

    # ---- lettura / scrittura --------------------------------------------
    async def read_tag(self, name: str) -> TagValue:
        self.registry.get(name)
        if name in self._invalid:
            return TagValue.bad(name, self._invalid[name])
        node = self._nodes.get(name)
        if not self.connected or node is None:
            return TagValue.bad(name, "Connessione OPC UA assente")
        try:
            dv = await asyncio.wait_for(node.read_data_value(raise_on_bad_status=False), timeout=self.config.timeout_s)
        except Exception as exc:
            logger.warning("Lettura del tag {} fallita: {}", name, _describe(exc))
            return TagValue.bad(name, _describe(exc))
        value = data_value_to_tag_value(name, dv, self._source_time)
        if not value.is_good:
            logger.warning("Tag {}: qualità {} ({})", name, value.quality.value, value.status)
        return value

    async def write_tag(self, name: str, value: Any) -> None:
        definition, coerced = self._validate_write(name, value)
        if name in self._invalid:
            raise TagCommunicationError(f"tag {name}: {self._invalid[name]}")
        node = self._nodes.get(name)
        if not self.connected or node is None:
            raise SourceNotConnectedError(f"scrittura di {name} impossibile: PLC non connesso")
        # Nessun timestamp né status nel DataValue: l'S7-1500 rifiuterebbe la scrittura.
        data_value = ua.DataValue(ua.Variant(coerced, ua.VariantType[definition.data_type.value]))
        try:
            await asyncio.wait_for(node.write_value(data_value), timeout=self.config.timeout_s)
        except ua.UaStatusCodeError as exc:
            logger.error("WRITE {} = {!r} rifiutata dal server: {}", name, coerced, _describe(exc))
            raise TagCommunicationError(f"scrittura di {name} rifiutata dal server: {exc}") from exc
        except Exception as exc:
            logger.error("WRITE {} = {!r} fallita: {}", name, coerced, _describe(exc))
            raise TagCommunicationError(f"scrittura di {name} fallita: {_describe(exc)}") from exc
        logger.info("WRITE {} = {!r}", name, coerced)

    # ---- utilità ---------------------------------------------------------
    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)


async def _probe(source: OpcUaTagSource) -> str:
    try:
        await source._connect()
        assert source._client is not None
        state = await asyncio.wait_for(source._client.nodes.server_state.read_value(), timeout=source.config.timeout_s)
        namespaces = await asyncio.wait_for(source._client.get_namespace_array(), timeout=source.config.timeout_s)
    finally:
        await source._teardown()
    try:
        state_name = ua.ServerState(state).name
    except ValueError:
        state_name = str(state)
    return f"connesso a {source.config.endpoint}: server {state_name}, {len(namespaces)} namespace"


def probe_connection(config: ConfigFile, spec: Any) -> str:
    """Prova di connessione (editor delle connessioni): descrizione del server o eccezione."""
    source = OpcUaTagSource.from_connection(TagRegistry(), config, spec)

    async def run() -> str:
        source._lost_event = asyncio.Event()  # creato nel loop di asyncio.run
        return await _probe(source)

    return asyncio.run(run())
