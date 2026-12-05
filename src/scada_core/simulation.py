"""Generatori di valori simulati, condivisi da `MockTagSource` e dal server OPC UA di simulazione.

Configurazione per tag (sezione `simulation`), tipi disponibili:
  sine    {min, max, period_s}         sinusoide
  ramp    {min, max, period_s}         dente di sega
  random  {min, max, step}             random walk limitato
  toggle  {period_s}                   bool che commuta ogni period_s
  counter {step, period_s}             contatore intero
  follow  {source, tau_s, invert, scale, offset}  copia (eventualmente filtrata) di un altro tag
  static  {value}                      valore fisso
I tag in sola lettura non configurati ricevono un generatore di default in base al tipo;
i tag scrivibili mantengono l'ultimo valore scritto.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from loguru import logger

from .errors import ConfigError, TagValueError
from .models import DataType, TagDefinition, coerce_value, int_range
from .registry import TagRegistry

Generator = Callable[[float, float, dict[str, Any]], Any]


def default_value(data_type: DataType) -> Any:
    if data_type.is_bool:
        return False
    if data_type.is_integer:
        return 0
    if data_type.is_float:
        return 0.0
    return ""


def fit_value(data_type: DataType, raw: Any) -> Any:
    """Adatta un valore simulato al tipo (arrotonda gli interi, satura ai limiti)."""
    if data_type.is_integer:
        lo, hi = int_range(data_type) or (0, 0)
        return max(lo, min(hi, int(round(float(raw)))))
    if data_type.is_bool:
        return bool(raw)
    try:
        return coerce_value(data_type, raw)
    except TagValueError:
        return default_value(data_type)


@dataclass
class _TagSim:
    definition: TagDefinition
    generator: Generator | None
    state: dict[str, Any] = field(default_factory=dict)


class Simulator:
    def __init__(self, registry: TagRegistry, config: dict[str, Any] | None = None, seed: int | None = None) -> None:
        self._registry = registry
        self._random = random.Random(seed)
        config = config or {}
        unknown = [name for name in config if name not in registry]
        if unknown:
            raise ConfigError(f"simulation: tag sconosciuti {unknown}")
        self._sims: dict[str, _TagSim] = {}
        for definition in registry:
            spec = config.get(definition.name)
            if spec is None and not definition.writable:
                spec = self._default_spec(definition)
            generator = self._build(definition, spec) if spec else None
            self._sims[definition.name] = _TagSim(definition, generator)

    def initial_values(self) -> dict[str, Any]:
        values = {name: default_value(sim.definition.data_type) for name, sim in self._sims.items()}
        values.update(self.step(0.0, 0.0, values))
        return values

    def step(self, t: float, dt: float, values: dict[str, Any]) -> dict[str, Any]:
        """Calcola i nuovi valori dei tag simulati al tempo `t` (s). Restituisce solo i valori generati."""
        out: dict[str, Any] = {}
        for name, sim in self._sims.items():
            if sim.generator is None:
                continue
            raw = sim.generator(t, dt, values)
            out[name] = fit_value(sim.definition.data_type, raw)
        return out

    # ---- costruzione generatori -------------------------------------------
    @staticmethod
    def _default_spec(definition: TagDefinition) -> dict[str, Any]:
        if definition.data_type.is_bool:
            return {"kind": "toggle", "period_s": 5}
        if definition.data_type.is_numeric:
            return {"kind": "sine", "min": 0, "max": 100, "period_s": 30}
        return {"kind": "static", "value": definition.name}

    def _build(self, definition: TagDefinition, spec: dict[str, Any]) -> Generator:
        kind = str(spec.get("kind", "")).lower()
        name = definition.name
        lo = float(spec.get("min", 0.0))
        hi = float(spec.get("max", 100.0))
        period = float(spec.get("period_s", 10.0))
        if period <= 0:
            raise ConfigError(f"simulation.{name}: period_s deve essere > 0")

        if kind == "sine":
            return lambda t, dt, v: (lo + hi) / 2 + (hi - lo) / 2 * math.sin(2 * math.pi * t / period)
        if kind == "ramp":
            return lambda t, dt, v: lo + (hi - lo) * ((t % period) / period)
        if kind == "toggle":
            return lambda t, dt, v: int(t // period) % 2 == 1
        if kind == "counter":
            step = float(spec.get("step", 1))
            return lambda t, dt, v: step * int(t // period)
        if kind == "static":
            value = spec.get("value", default_value(definition.data_type))
            return lambda t, dt, v: value
        if kind == "random":
            step = float(spec.get("step", (hi - lo) * 0.02))
            state = {"x": (lo + hi) / 2}

            def random_walk(t: float, dt: float, v: dict[str, Any]) -> float:
                state["x"] = min(hi, max(lo, state["x"] + self._random.uniform(-step, step)))
                return state["x"]

            return random_walk
        if kind == "follow":
            source = spec.get("source")
            if source not in self._registry:
                raise ConfigError(f"simulation.{name}: sorgente follow sconosciuta {source!r}")
            tau = float(spec.get("tau_s", 0.0))
            invert = bool(spec.get("invert", False))
            scale = float(spec.get("scale", 1.0))
            offset = float(spec.get("offset", 0.0))
            state = {"y": None}

            def follow(t: float, dt: float, v: dict[str, Any]) -> Any:
                target = v.get(source)
                if isinstance(target, bool) or definition.data_type.is_bool:
                    return (not bool(target)) if invert else bool(target)
                if not isinstance(target, (int, float)):
                    return target
                target = target * scale + offset
                if tau <= 0 or state["y"] is None:
                    state["y"] = float(target) if tau > 0 else target
                    return target
                alpha = min(1.0, dt / tau)  # filtro del primo ordine
                state["y"] += (target - state["y"]) * alpha
                return state["y"]

            return follow
        raise ConfigError(f"simulation.{name}: tipo {kind!r} sconosciuto")


def simulation_for(registry: TagRegistry, config: dict[str, Any] | None) -> dict[str, Any]:
    """Regole di simulazione applicabili ai soli tag di `registry` (es. una connessione):
    si scartano quelle di altri tag e i `follow` che copiano un tag assente."""
    result = {}
    for name, spec in (config or {}).items():
        if name not in registry:
            continue
        if isinstance(spec, dict) and spec.get("kind") == "follow" and spec.get("source") not in registry:
            logger.warning("Simulazione di {}: tag sorgente {!r} assente, regola ignorata", name, spec.get("source"))
            continue
        result[name] = spec
    return result
