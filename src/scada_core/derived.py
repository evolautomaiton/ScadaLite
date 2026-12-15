"""Sorgente dei tag calcolati (driver `derived`): valori ottenuti da una formula su altri tag.

Non comunica con alcun dispositivo: si iscrive ai tag usati dalle formule (attraverso la
sorgente complessiva, quindi anche ad altri tag calcolati) e ricalcola a ogni variazione.

- Qualità: se un tag usato è BAD il risultato è BAD (con il motivo); se è UNCERTAIN lo è anche il
  risultato; un errore di calcolo (divisione per zero, radice di un negativo...) dà BAD.
- Tipo: il risultato è convertito nel tipo del tag (gli interi sono arrotondati).
- Scrittura: con la formula di scrittura `Destinazione = f(value)` il valore scritto è convertito
  e scritto nel tag destinazione (es. setpoint in °C → valore grezzo nel PLC).
"""

from __future__ import annotations

import math
from typing import Any

from loguru import logger

from .config import ConfigFile
from .errors import ConfigError, TagNotWritableError, TagValueError
from .formulas import (
    WRITE_VALUE,
    Formula,
    FormulaEvalError,
    FormulaError,
    WriteFormula,
    parse_formula,
    parse_write_formula,
)
from .interfaces import BaseTagSource, Subscription, TagSource
from .models import DataType, Quality, TagValue, coerce_value, utc_now
from .registry import TagRegistry

NOT_BOUND = "sorgente dei tag calcolati non collegata"


def convert_result(data_type: DataType, value: Any) -> Any:
    """Risultato di una formula nel tipo del tag: interi arrotondati, numeri → bool se ≠ 0."""
    if data_type.is_bool and isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            raise TagValueError(f"risultato non finito: {value}")
        return value != 0
    if data_type.is_integer and isinstance(value, float):
        if not math.isfinite(value):
            raise TagValueError(f"risultato non finito: {value}")
        value = round(value)
    if data_type.is_numeric and isinstance(value, str):
        raise TagValueError(f"la formula restituisce un testo ({value!r}) ma il tag è {data_type.siemens_name}")
    return coerce_value(data_type, value)


class DerivedTagSource(BaseTagSource):
    def __init__(self, registry: TagRegistry, name: str = "calcolati") -> None:
        super().__init__(registry)
        self.name = name
        self._formulas: dict[str, Formula] = {}
        self._writes: dict[str, WriteFormula] = {}
        self._dependents: dict[str, list[str]] = {}     # tag usato -> tag calcolati che lo usano
        self._inputs: dict[str, TagValue] = {}
        self._upstream: TagSource | None = None
        self._subscriptions: list[Subscription] = []
        self._started = False
        for tag in registry:
            try:
                self._formulas[tag.name] = parse_formula(tag.node_id)
                if tag.write_formula:
                    self._writes[tag.name] = parse_write_formula(tag.write_formula)
            except FormulaError as exc:
                raise ConfigError(f"tag calcolato {tag.name}: {exc}") from None
            for dep in self._formulas[tag.name].names:
                self._dependents.setdefault(dep, []).append(tag.name)

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "DerivedTagSource":
        return cls(registry, getattr(spec, "name", "calcolati"))

    def bind(self, upstream: TagSource) -> None:
        """Sorgente da cui leggere i tag usati dalle formule (di solito la `MultiTagSource`)."""
        self._upstream = upstream

    def dependencies(self, name: str) -> frozenset[str]:
        return self._formulas[name].names

    # ---- ciclo di vita ---------------------------------------------------------------
    async def start(self) -> None:
        if self._started:
            return
        if self._upstream is None:
            raise ConfigError(NOT_BOUND)
        self._started = True
        self._set_connected(True)
        for dep in self._dependents:
            self._subscriptions.append(self._upstream.subscribe(dep, self._on_input))
        for name, formula in self._formulas.items():
            if not formula.names:  # costante: nessun tag da attendere
                self._recompute(name)
        logger.info("Tag calcolati {}: {} tag", self.name, len(self._formulas))

    async def stop(self) -> None:
        for subscription in self._subscriptions:
            subscription.unsubscribe()
        self._subscriptions.clear()
        self._started = False
        self._set_connected(False)

    # ---- calcolo ------------------------------------------------------------------------
    def _on_input(self, value: TagValue) -> None:
        self._inputs[value.name] = value
        for name in self._dependents.get(value.name, ()):
            self._recompute(name)

    def _recompute(self, name: str) -> None:
        result = self._evaluate(name, self._inputs)
        if result is None:
            return  # mancano ancora dei valori: si attende il primo di ciascun tag
        previous = self._cache.get(name)
        if (previous is not None and previous.quality == result.quality and previous.value == result.value
                and previous.status == result.status):
            return
        if not result.is_good and result.quality is Quality.BAD and (previous is None or previous.is_good):
            logger.warning("Tag calcolato {}: {}", name, result.status)
        self._dispatch(result)

    def _evaluate(self, name: str, inputs: dict[str, TagValue]) -> TagValue | None:
        formula = self._formulas[name]
        definition = self.registry.get(name)
        previous = self._cache.get(name)
        last = previous.value if previous is not None else None
        values: dict[str, Any] = {}
        quality = Quality.GOOD
        timestamp = None
        for dep in formula.names:
            sample = inputs.get(dep)
            if sample is None:
                return None
            if sample.quality is Quality.BAD:
                return TagValue(name, last, Quality.BAD, sample.timestamp, f"{dep}: {sample.status or 'BAD'}")
            if sample.quality is Quality.UNCERTAIN:
                quality = Quality.UNCERTAIN
            values[dep] = sample.value
            timestamp = sample.timestamp if timestamp is None else max(timestamp, sample.timestamp)
        try:
            value = convert_result(definition.data_type, formula.evaluate(values))
        except (FormulaEvalError, TagValueError) as exc:
            return TagValue(name, last, Quality.BAD, timestamp or utc_now(), f"calcolo: {exc}")
        return TagValue(name, value, quality, timestamp or utc_now())

    # ---- lettura / scrittura -----------------------------------------------------------
    async def read_tag(self, name: str) -> TagValue:
        self.registry.get(name)
        if self._upstream is None:
            return TagValue.bad(name, NOT_BOUND)
        inputs = {dep: await self._upstream.read_tag(dep) for dep in self._formulas[name].names}
        result = self._evaluate(name, inputs)
        return result if result is not None else TagValue.bad(name, "valori non disponibili")

    async def write_tag(self, name: str, value: Any) -> None:
        _, coerced = self._validate_write(name, value)
        write = self._writes.get(name)
        if write is None:
            raise TagNotWritableError(f"il tag calcolato {name} non ha una formula di scrittura")
        if self._upstream is None:
            raise TagNotWritableError(NOT_BOUND)
        values: dict[str, Any] = {WRITE_VALUE: coerced}
        for dep in write.tag_names:
            sample = self._upstream.last_value(dep) or await self._upstream.read_tag(dep)
            if not sample.is_good:
                raise TagValueError(f"{name}: valore di {dep} non disponibile ({sample.status or sample.quality.value})")
            values[dep] = sample.value
        try:
            raw = write.formula.evaluate(values)
        except FormulaEvalError as exc:
            raise TagValueError(f"{name}: formula di scrittura: {exc}") from None
        target_type = self._target_type(write.target)
        if target_type is not None:
            raw = convert_result(target_type, raw)
        logger.info("Tag calcolato {} = {!r} → {} = {!r}", name, coerced, write.target, raw)
        await self._upstream.write_tag(write.target, raw)

    def _target_type(self, target: str) -> DataType | None:
        registry = getattr(self._upstream, "registry", None)
        if registry is not None and target in registry:
            return registry.get(target).data_type
        return None
