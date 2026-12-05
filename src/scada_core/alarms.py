"""Valutazione degli allarmi definiti nella tabella tag (logica pura, nessun I/O).

Per ogni tag con allarme:
- Bool: un allarme attivo quando il valore è uguale ad `alarm_on`;
- numerici: un allarme di minimo (valore < alarm_low) e uno di massimo (valore > alarm_high),
  che rientrano solo quando il valore torna oltre la soglia di almeno `alarm_deadband`
  (isteresi, evita allarmi intermittenti attorno alla soglia).

Ciclo di vita classico: un allarme resta in elenco finché è attivo *oppure* non è stato
riconosciuto; sparisce quando è rientrato e riconosciuto. I valori di qualità non GOOD non
cambiano lo stato (la comunicazione persa si vede già sul widget e nello stato connessione).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from .models import TagDefinition, TagValue, utc_now

KIND_LABELS = {"on": "allarme", "low": "minimo", "high": "massimo"}


@dataclass
class Alarm:
    tag: str
    kind: str                       # on | low | high
    text: str
    limit: Any                      # valore di attivazione (bool) o soglia
    unit: str = ""
    active: bool = False
    acked: bool = True
    raised_at: datetime | None = None
    cleared_at: datetime | None = None
    value: Any = None               # valore all'ultima variazione di stato

    @property
    def key(self) -> str:
        return f"{self.tag}:{self.kind}"

    @property
    def visible(self) -> bool:
        return self.active or not self.acked

    @property
    def condition(self) -> str:
        if self.kind == "on":
            return f"= {'true' if self.limit else 'false'}"
        unit = f" {self.unit}" if self.unit else ""
        return f"{'<' if self.kind == 'low' else '>'} {self.limit:g}{unit}"


@dataclass(frozen=True)
class AlarmEvent:
    key: str
    tag: str
    kind: str
    event: str                      # raise | clear | ack
    timestamp: datetime
    text: str
    value: Any = None


class AlarmEngine:
    def __init__(self, tags: Iterable[TagDefinition]) -> None:
        self._alarms: dict[str, Alarm] = {}
        self._by_tag: dict[str, list[Alarm]] = {}
        self._specs: dict[str, TagDefinition] = {}
        for tag in tags:
            spec = tag.alarm
            if not spec.enabled:
                continue
            text = spec.text or tag.description or tag.name
            alarms = []
            if spec.on is not None and tag.data_type.is_bool:
                alarms.append(Alarm(tag.name, "on", text, spec.on))
            if spec.low is not None and tag.data_type.is_numeric:
                alarms.append(Alarm(tag.name, "low", text, spec.low, tag.unit))
            if spec.high is not None and tag.data_type.is_numeric:
                alarms.append(Alarm(tag.name, "high", text, spec.high, tag.unit))
            if alarms:
                self._specs[tag.name] = tag
                self._by_tag[tag.name] = alarms
                self._alarms.update({a.key: a for a in alarms})

    # ---- interrogazioni ---------------------------------------------------------
    def tag_names(self) -> list[str]:
        return list(self._by_tag)

    def get(self, key: str) -> Alarm | None:
        return self._alarms.get(key)

    def all(self) -> list[Alarm]:
        return list(self._alarms.values())

    def visible(self) -> list[Alarm]:
        """Allarmi da mostrare: attivi o non riconosciuti, i più recenti per primi."""
        shown = [a for a in self._alarms.values() if a.visible]
        return sorted(shown, key=lambda a: a.raised_at or datetime.min.replace(tzinfo=utc_now().tzinfo), reverse=True)

    @property
    def active_count(self) -> int:
        return sum(a.active for a in self._alarms.values())

    @property
    def unacked_count(self) -> int:
        return sum(not a.acked for a in self._alarms.values())

    # ---- aggiornamento ----------------------------------------------------------
    def update(self, value: TagValue) -> list[AlarmEvent]:
        alarms = self._by_tag.get(value.name)
        if not alarms or not value.is_good or value.value is None:
            return []
        deadband = self._specs[value.name].alarm.deadband
        events = []
        for alarm in alarms:
            active = self._evaluate(alarm, value.value, deadband)
            if active is None or active == alarm.active:
                continue
            alarm.active = active
            alarm.value = value.value
            if active:
                alarm.acked = False
                alarm.raised_at, alarm.cleared_at = value.timestamp, None
            else:
                alarm.cleared_at = value.timestamp
            events.append(AlarmEvent(alarm.key, alarm.tag, alarm.kind, "raise" if active else "clear", value.timestamp, alarm.text, value.value))
        return events

    @staticmethod
    def _evaluate(alarm: Alarm, raw: Any, deadband: float) -> bool | None:
        if alarm.kind == "on":
            return bool(raw) == bool(alarm.limit)
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return None
        if alarm.kind == "high":
            return number > alarm.limit - (deadband if alarm.active else 0)
        return number < alarm.limit + (deadband if alarm.active else 0)

    def acknowledge(self, key: str | None = None, *, now: datetime | None = None) -> list[AlarmEvent]:
        """Riconosce un allarme (o tutti con `key=None`)."""
        now = now or utc_now()
        targets = [self._alarms[key]] if key is not None and key in self._alarms else (self._alarms.values() if key is None else [])
        events = []
        for alarm in targets:
            if not alarm.acked:
                alarm.acked = True
                events.append(AlarmEvent(alarm.key, alarm.tag, alarm.kind, "ack", now, alarm.text, alarm.value))
        return events
