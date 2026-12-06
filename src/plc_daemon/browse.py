"""Navigazione dello spazio degli indirizzi di un server OPC UA (editor dei tag dell'HMI).

`OpcUaBrowser` tiene una connessione dedicata in un thread con il proprio loop asyncio: i metodi
restituiscono `concurrent.futures.Future`, così l'interfaccia grafica non si blocca mai.

    browser = OpcUaBrowser.from_connection(config, spec)
    browser.connect().result()
    for node in browser.children().result():      # figli della cartella Objects
        print(node.node_id, node.display_name, node.data_type)
    browser.close()
"""

from __future__ import annotations

import asyncio
import re
import threading
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Coroutine, TypeVar

from asyncua import Client, ua

from scada_core.config import ConfigFile
from scada_core.models import DataType

from .client import _describe, create_client
from .config import OpcUaConfig

T = TypeVar("T")

OBJECTS_FOLDER = "i=85"
READ_CHUNK = 100  # nodi per richiesta di lettura (i server limitano MaxNodesPerRead)

# tipi di dato OPC UA standard (namespace 0) gestiti dai tag
_BUILTIN_TYPES: dict[int, DataType] = {
    ua.ObjectIds.Boolean: DataType.BOOL,
    ua.ObjectIds.SByte: DataType.SBYTE,
    ua.ObjectIds.Byte: DataType.BYTE,
    ua.ObjectIds.Int16: DataType.INT16,
    ua.ObjectIds.UInt16: DataType.UINT16,
    ua.ObjectIds.Int32: DataType.INT32,
    ua.ObjectIds.UInt32: DataType.UINT32,
    ua.ObjectIds.Int64: DataType.INT64,
    ua.ObjectIds.UInt64: DataType.UINT64,
    ua.ObjectIds.Float: DataType.FLOAT,
    ua.ObjectIds.Double: DataType.DOUBLE,
    ua.ObjectIds.String: DataType.STRING,
}
_ATTRIBUTES = (
    ua.AttributeIds.DataType,
    ua.AttributeIds.ValueRank,
    ua.AttributeIds.UserAccessLevel,
    ua.AttributeIds.Value,
)
_WRITE_BIT = 1 << ua.AccessLevel.CurrentWrite.value


@dataclass(frozen=True)
class BrowseNode:
    """Un nodo figlio: cartella/oggetto, oppure variabile con tipo, accesso e valore attuale."""

    node_id: str
    browse_name: str
    display_name: str
    is_variable: bool
    data_type: DataType | None = None   # None: tipo non gestito dai tag (strutture, array…) o non variabile
    type_name: str = ""                 # tipo come lo descrive il server, per l'utente
    is_array: bool = False
    writable: bool = False
    value: Any = None
    error: str = ""                     # lettura degli attributi non riuscita

    @property
    def usable(self) -> bool:
        """Utilizzabile come indirizzo di un tag (variabile scalare di tipo gestito)."""
        return self.is_variable and self.data_type is not None and not self.is_array


def _type_name(type_id: ua.NodeId | None, variant: ua.VariantType | None) -> str:
    if type_id is not None and type_id.NamespaceIndex == 0 and isinstance(type_id.Identifier, int):
        name = ua.ObjectIdNames.get(type_id.Identifier)
        if name:
            return name
    if variant is not None and variant is not ua.VariantType.Null:
        return variant.name
    return type_id.to_string() if type_id is not None else "?"


def describe_variable(ref: ua.ReferenceDescription, values: list[ua.DataValue]) -> BrowseNode:
    """Costruisce un `BrowseNode` di variabile dagli attributi letti (`_ATTRIBUTES`, nell'ordine)."""
    node_id = ref.NodeId.to_string()
    base = {"node_id": node_id, "browse_name": ref.BrowseName.Name or "", "display_name": ref.DisplayName.Text or ref.BrowseName.Name or node_id}
    dtype, rank, access, value = values
    if not dtype.StatusCode.is_good():
        return BrowseNode(**base, is_variable=True, error=dtype.StatusCode.name)
    type_id = dtype.Value.Value if dtype.Value is not None else None
    variant = value.Value.VariantType if value.Value is not None else None
    data_type = None
    if type_id is not None and type_id.NamespaceIndex == 0 and isinstance(type_id.Identifier, int):
        data_type = _BUILTIN_TYPES.get(type_id.Identifier)
    if data_type is None and variant is not None:  # tipo derivato (es. enumerazione): vale il valore
        data_type = next((dt for dt in DataType if dt.value == variant.name), None)
    value_rank = rank.Value.Value if rank.StatusCode.is_good() and rank.Value is not None else -1
    is_array = isinstance(value_rank, int) and value_rank >= 0
    level = access.Value.Value if access.StatusCode.is_good() and access.Value is not None else 0
    shown = value.Value.Value if value.StatusCode.is_good() and value.Value is not None else None
    return BrowseNode(
        **base,
        is_variable=True,
        data_type=data_type,
        type_name=_type_name(type_id, variant) + ("[]" if is_array else ""),
        is_array=is_array,
        writable=bool(int(level or 0) & _WRITE_BIT),
        value=shown,
    )


class OpcUaBrowser:
    def __init__(self, config: OpcUaConfig) -> None:
        self.config = config
        self._client: Client | None = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="opcua-browse", daemon=True)
        self._thread.start()
        self._closed = False

    @classmethod
    def from_connection(cls, config: ConfigFile, spec: Any) -> "OpcUaBrowser":
        """Connessione dell'editor (anche non salvata): sezione opcua di plant.yaml + impostazioni proprie."""
        from scada_core.connections import ConnectionSpec, driver_settings, expand_env

        expanded = ConnectionSpec(spec.name, spec.driver, spec.description, expand_env(dict(spec.settings)))
        return cls(OpcUaConfig.from_dict(driver_settings(config, expanded), config))

    # ---- esecuzione nel thread del loop ----
    def _submit(self, coro: Coroutine[Any, Any, T]) -> "Future[T]":
        if self._closed:
            coro.close()
            future: Future[T] = Future()
            future.set_exception(RuntimeError("navigazione chiusa"))
            return future
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    async def _timed(self, coro: Coroutine[Any, Any, T]) -> T:
        return await asyncio.wait_for(coro, timeout=self.config.timeout_s * 3)

    # ---- API ----
    def connect(self) -> "Future[str]":
        return self._submit(self._connect())

    def children(self, node_id: str = OBJECTS_FOLDER) -> "Future[list[BrowseNode]]":
        return self._submit(self._children(node_id))

    def read(self, node_id: str) -> "Future[BrowseNode]":
        """Rilegge una variabile (valore attuale aggiornato)."""
        return self._submit(self._read(node_id))

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._submit(self._disconnect()).result(timeout=self.config.timeout_s + 1)
        except Exception:
            pass
        self._closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)
        if not self._thread.is_alive():
            self._loop.close()

    # ---- implementazione ----
    async def _connect(self) -> str:
        await self._disconnect()
        client = await create_client(self.config)
        try:
            await self._timed(client.connect())
        except Exception as exc:
            raise ConnectionError(f"{self.config.endpoint}: {_describe(exc)}") from None
        self._client = client
        return self.config.endpoint

    async def _disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=self.config.timeout_s)
            except Exception:
                pass

    def _require(self) -> Client:
        if self._client is None:
            raise ConnectionError("non connesso al server OPC UA")
        return self._client

    async def _children(self, node_id: str) -> list[BrowseNode]:
        client = self._require()
        refs = await self._timed(
            client.get_node(node_id).get_references(
                refs=ua.ObjectIds.HierarchicalReferences,
                direction=ua.BrowseDirection.Forward,
                nodeclassmask=ua.NodeClass.Object | ua.NodeClass.Variable,
            )
        )
        seen: set[str] = set()
        unique = []
        for ref in refs:
            key = ref.NodeId.to_string()
            if key not in seen:  # lo stesso nodo può essere raggiunto da più riferimenti
                seen.add(key)
                unique.append(ref)
        variables = [ref for ref in unique if ref.NodeClass == ua.NodeClass.Variable]
        attributes = await self._read_attributes(client, [ref.NodeId for ref in variables])
        described = {ref.NodeId.to_string(): describe_variable(ref, values) for ref, values in zip(variables, attributes)}
        result = []
        for ref in unique:
            key = ref.NodeId.to_string()
            if key in described:
                result.append(described[key])
            else:
                name = ref.BrowseName.Name or ""
                result.append(BrowseNode(key, name, ref.DisplayName.Text or name or key, is_variable=False))
        folders = sorted((n for n in result if not n.is_variable), key=lambda n: n.display_name.lower())
        return folders + [n for n in result if n.is_variable]  # variabili nell'ordine del server

    async def _read(self, node_id: str) -> BrowseNode:
        client = self._require()
        nid = ua.NodeId.from_string(node_id)
        names = await self._read_attributes(client, [nid], (ua.AttributeIds.BrowseName, ua.AttributeIds.DisplayName))
        browse_name, display_name = names[0]
        ref = ua.ReferenceDescription()
        ref.NodeId = nid
        ref.BrowseName = browse_name.Value.Value if browse_name.StatusCode.is_good() else ua.QualifiedName("")
        ref.DisplayName = display_name.Value.Value if display_name.StatusCode.is_good() else ua.LocalizedText("")
        return describe_variable(ref, (await self._read_attributes(client, [nid]))[0])

    async def _read_attributes(
        self, client: Client, node_ids: list[ua.NodeId], attributes: tuple[int, ...] = _ATTRIBUTES
    ) -> list[list[ua.DataValue]]:
        result: list[list[ua.DataValue]] = []
        for start in range(0, len(node_ids), READ_CHUNK):
            chunk = node_ids[start:start + READ_CHUNK]
            params = ua.ReadParameters()
            for nid in chunk:
                for attribute in attributes:
                    item = ua.ReadValueId()
                    item.NodeId = nid
                    item.AttributeId = attribute
                    params.NodesToRead.append(item)
            values = await self._timed(client.uaclient.read(params))
            n = len(attributes)
            result += [values[i * n:(i + 1) * n] for i in range(len(chunk))]
        return result


def suggest_tag_name(name: str) -> str:
    """Nome di tag dal nome di una variabile: solo lettere, cifre e _ (niente spazi né virgolette)."""
    cleaned = re.sub(r"\W+", "_", name.strip()).strip("_") or "Tag"
    return "T_" + cleaned if cleaned[0].isdigit() else cleaned
