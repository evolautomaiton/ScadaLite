"""Sorgente tag OPC UA (S7-1500 o qualunque server OPC UA) basata su asyncua.

Caratteristiche:
- connessione supervisionata con riconnessione e backoff esponenziale (config `opcua.reconnect`);
- subscription OPC UA create on-demand quando un tag riceve il primo iscritto e ricreate a ogni
  riconnessione;
- un tag che non risponde (node_id errato, nodo inesistente, errore di lettura) produce qualità
  BAD e un log, ma non ferma il daemon;
- scrittura consentita solo sui tag `writable=true`, con il VariantType esatto richiesto dal PLC
  e senza timestamp (l'S7-1500 rifiuta le scritture che li contengono).
"""

from __future__ import annotations

import asyncio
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

_POLICIES = {
    "Basic256Sha256": security_policies.SecurityPolicyBasic256Sha256,
    "Aes128Sha256RsaOaep": security_policies.SecurityPolicyAes128Sha256RsaOaep,
    "Aes256Sha256RsaPss": security_policies.SecurityPolicyAes256Sha256RsaPss,
}
_MODES = {
    "Sign": ua.MessageSecurityMode.Sign,
    "SignAndEncrypt": ua.MessageSecurityMode.SignAndEncrypt,
}


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


def data_value_to_tag_value(name: str, dv: ua.DataValue) -> TagValue:
    status = dv.StatusCode or ua.StatusCode()
    if status.is_good():
        quality = Quality.GOOD
    elif status.is_uncertain():
        quality = Quality.UNCERTAIN
    else:
        quality = Quality.BAD
    value = dv.Value.Value if dv.Value is not None else None
    timestamp = dv.SourceTimestamp or dv.ServerTimestamp or utc_now()
    return TagValue(name, value, quality, timestamp, status="" if quality is Quality.GOOD else status.name)


class OpcUaTagSource(BaseTagSource):
    def __init__(self, registry: TagRegistry, config: OpcUaConfig) -> None:
        super().__init__(registry)
        self.config = config
        self._client: Client | None = None
        self._nodes: dict[str, Node] = {}
        self._node_ids: dict[str, ua.NodeId] = {}
        self._invalid: dict[str, str] = {}
        self._names_by_node: dict[ua.NodeId, list[str]] = {}
        self._subscription: UaSubscription | None = None
        self._monitored: dict[ua.NodeId, int] = {}
        self._sub_lock = asyncio.Lock()
        self._supervisor: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._lost_event: asyncio.Event | None = None
        self._lost_reason = ""
        self._attempted = False  # True dopo il primo tentativo di connessione (riuscito o no)
        self._background: set[asyncio.Task[Any]] = set()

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
                logger.success("Connesso al server OPC UA {}", self.config.endpoint)
                await self._sync_subscriptions()
                await self._watch_connection()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._stopping:
                    state = "persa" if self.connected else "non riuscita"
                    logger.warning("Connessione OPC UA {} ({}): {}", state, self.config.endpoint, _describe(exc))
            self._attempted = True
            self._set_connected(False)
            self._mark_all_bad("Connessione OPC UA assente")
            await self._teardown()
            if self._stopping:
                break
            delay = backoff.next_delay()
            logger.info("Nuovo tentativo di connessione tra {:.1f} s (tentativo {})", delay, backoff.attempt)
            assert self._stop_event is not None
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _connect(self) -> None:
        cfg = self.config
        client = Client(cfg.endpoint, timeout=cfg.timeout_s, watchdog_intervall=cfg.watchdog_interval_s)
        self._client = client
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
        self._subscription = None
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
        handle = self._monitored.pop(node_id)
        if self._subscription is not None and self.connected:
            self._spawn(self._unsubscribe_handle(self._subscription, handle))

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
            pending: dict[ua.NodeId, str] = {}
            for name in self.subscribed_names():
                if name in self._invalid:
                    self._dispatch(TagValue.bad(name, self._invalid[name]))
                    continue
                node_id = self._node_ids[name]
                if node_id not in self._monitored:
                    pending.setdefault(node_id, name)
            if not pending:
                return
            try:
                if self._subscription is None:
                    self._subscription = await self._client.create_subscription(self.config.publishing_interval_ms, self)
                results = await self._subscription.subscribe_data_change(
                    [self._nodes[name] for name in pending.values()],
                    sampling_interval=self.config.sampling_interval_ms,
                )
            except Exception as exc:
                logger.error("Creazione subscription fallita: {}", _describe(exc))
                for node_id in pending:
                    for name in self._names_by_node[node_id]:
                        if name in self._subscribers:
                            self._dispatch(TagValue.bad(name, f"subscription fallita: {_describe(exc)}"))
                return
            for (node_id, name), result in zip(pending.items(), results):
                if isinstance(result, ua.StatusCode):
                    logger.warning("Tag {} ({}): subscription rifiutata dal server: {}", name, node_id.to_string(), result.name)
                    for alias in self._names_by_node[node_id]:
                        if alias in self._subscribers:
                            self._dispatch(TagValue.bad(alias, result.name))
                else:
                    self._monitored[node_id] = result
            logger.debug("Monitorati {} nodi", len(self._monitored))

    # Callback chiamate da asyncua (handler della subscription)
    def datachange_notification(self, node: Node, val: Any, data: Any) -> None:
        dv = data.monitored_item.Value
        for name in self._names_by_node.get(node.nodeid, ()):
            if name in self._subscribers:
                self._dispatch(data_value_to_tag_value(name, dv))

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
        value = data_value_to_tag_value(name, dv)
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
