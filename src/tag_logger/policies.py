"""Politiche di registrazione: decidono *quando* un valore diventa un record.

Sono logica pura (nessun I/O), quindi facili da testare e da estendere: una nuova modalità
(es. media su finestra, min/max) è una nuova sottoclasse di `LogPolicy` più una voce in
`POLICY_TYPES`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import replace
from datetime import datetime, timedelta

from scada_core.models import TagValue

from .config import LogMode, TagLogRule


class LogPolicy(ABC):
    def __init__(self, rule: TagLogRule) -> None:
        self.rule = rule

    @abstractmethod
    def on_value(self, value: TagValue) -> TagValue | None:
        """Nuovo valore dalla sorgente; restituisce il record da scrivere, se c'è."""

    def on_tick(self, now: datetime) -> TagValue | None:
        """Chiamata periodicamente dal servizio; per le politiche temporali."""
        return None


class OnChangePolicy(LogPolicy):
    """Registra a ogni variazione; per i numerici solo se |Δ| supera la deadband.

    Un cambio di qualità viene sempre registrato.
    """

    def __init__(self, rule: TagLogRule) -> None:
        super().__init__(rule)
        self._last: TagValue | None = None

    def on_value(self, value: TagValue) -> TagValue | None:
        if self._should_log(value):
            self._last = value
            return value
        return None

    def _should_log(self, value: TagValue) -> bool:
        last = self._last
        if last is None or last.quality is not value.quality:
            return True
        old, new = last.value, value.value
        is_number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        if self.rule.deadband > 0 and is_number(old) and is_number(new):
            return abs(new - old) > self.rule.deadband
        return new != old


class PeriodicPolicy(LogPolicy):
    """Campiona l'ultimo valore noto ogni `interval_s`; il record porta l'istante di campionamento."""

    def __init__(self, rule: TagLogRule) -> None:
        super().__init__(rule)
        assert rule.interval_s is not None
        self._interval = timedelta(seconds=rule.interval_s)
        self._latest: TagValue | None = None
        self._next_due: datetime | None = None

    def on_value(self, value: TagValue) -> None:
        self._latest = value
        return None

    def on_tick(self, now: datetime) -> TagValue | None:
        if self._latest is None:
            return None
        if self._next_due is None:
            self._next_due = now  # primo campione appena disponibile un valore
        if now < self._next_due:
            return None
        self._next_due += self._interval
        if self._next_due <= now:  # in ritardo (es. sistema sospeso): niente raffica di recuperi
            self._next_due = now + self._interval
        return replace(self._latest, timestamp=now)


POLICY_TYPES: dict[LogMode, type[LogPolicy]] = {
    LogMode.ON_CHANGE: OnChangePolicy,
    LogMode.PERIODIC: PeriodicPolicy,
}


def make_policy(rule: TagLogRule) -> LogPolicy:
    return POLICY_TYPES[rule.mode](rule)
