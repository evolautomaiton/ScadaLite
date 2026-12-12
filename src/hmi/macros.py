"""Macro: sequenze di comandi sui tag, con condizioni, avviate da pulsante, evento o pagina.

Nel progetto (chiave "macros"):
{
  "id": "avvio_pompa", "name": "Avvio pompa",
  "confirm": "Avviare la pompa?",                     facoltativo, chiesto prima di un avvio da pulsante
  "trigger": {"match": "all", "items": [...]},        facoltativo: evento, parte quando la condizione diventa vera
  "steps": [
    {"do": "set", "tag": "Pump_Mode", "value": 1},               scrive un valore
    {"do": "set", "tag": "Speed_Setpoint", "ref": "Speed_Last"}, copia il valore di un altro tag
    {"do": "toggle", "tag": "Lamp"},                             inverte un Bool
    {"do": "add", "tag": "Counter", "value": 1},                 somma (negativo per sottrarre)
    {"do": "pulse", "tag": "Motor_Start", "ms": 500},            TRUE, attesa, FALSE
    {"do": "wait", "ms": 2000},                                  pausa
    {"do": "wait_until", "when": {...}, "timeout_ms": 10000},    attende la condizione (0 = senza limite)
    {"do": "if", "when": {...}, "then": [...], "else": [...]},   esegue un ramo o l'altro
    {"do": "page", "page": "serbatoio"},                         apre una pagina
    {"do": "message", "text": "Pompa avviata"},                  messaggio nella barra di stato
    {"do": "macro", "macro": "altra_macro"},                     esegue un'altra macro e poi prosegue
    {"do": "popup", "page": "motore", "params": {"start": "M1_Start", "nome": "1"}},
                                                                 apre una finestra pop-up con i parametri
    {"do": "close_popup"},                                       chiude la pop-up da cui è partita la macro
    {"do": "recipe_save", "recipe": "formato", "name": "Turno A"},  salva i valori dei tag della ricetta
    {"do": "recipe_load", "recipe": "formato", "name": "Turno A"},  li reimposta (nome vuoto = lo sceglie l'operatore)
    {"do": "stop"}                                               termina la macro
  ]
}
Condizione: {"match": "all" | "any", "items": [{"tag": "Level", "op": ">", "value": 80},
                                              {"tag": "Level", "op": "<", "ref": "Level_Max"}]}
op: = != < <= > >=. "all" = tutte vere (E), "any" = almeno una (O).
Le pagine avviano macro con "on_open" / "on_close" (id della macro).
Una macro avviata da una finestra pop-up riceve i parametri della finestra: nei passi i
segnaposto {nome} vengono sostituiti (es. impulso su `{start}`), anche nelle macro che richiama.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

from scada_core.errors import ConfigError

from .params import clean_params, is_param_ref

OPS = ("=", "!=", "<", "<=", ">", ">=")
OP_LABELS = {"=": "=", "!=": "≠", "<": "<", "<=": "≤", ">": ">", ">=": "≥"}
MATCHES = ("all", "any")
MATCH_LABELS = {"all": "tutte vere (E)", "any": "almeno una vera (O)"}
STEP_TYPES = ("set", "toggle", "add", "pulse", "wait", "wait_until", "if", "page", "popup", "close_popup",
              "recipe_save", "recipe_load", "message", "macro", "stop")
STEP_LABELS = {
    "set": "Scrivi valore",
    "toggle": "Inverti (Bool)",
    "add": "Somma al valore",
    "pulse": "Impulso",
    "wait": "Attendi",
    "wait_until": "Attendi condizione",
    "if": "Se… allora… altrimenti",
    "page": "Apri pagina",
    "popup": "Apri finestra pop-up",
    "close_popup": "Chiudi finestra pop-up",
    "recipe_save": "Salva ricetta",
    "recipe_load": "Carica ricetta",
    "message": "Messaggio",
    "macro": "Esegui macro",
    "stop": "Termina macro",
}
WRITE_STEPS = ("set", "toggle", "add", "pulse")
MAX_DEPTH = 16          # macro che chiamano macro


# ---- condizioni -------------------------------------------------------------------
def normalize_condition(raw: Any) -> dict[str, Any]:
    """Gruppo di confronti; accetta anche un confronto singolo ({"tag", "op", "value"})."""
    if not isinstance(raw, dict):
        return {"match": "all", "items": []}
    if "items" not in raw and "tag" in raw:
        raw = {"match": "all", "items": [raw]}
    match = str(raw.get("match", "all")).lower()
    items = []
    for item in raw.get("items") or ():
        if not isinstance(item, dict) or not item.get("tag"):
            continue
        op = str(item.get("op", "=")).replace("==", "=").replace("<>", "!=").replace("≠", "!=").replace("≤", "<=").replace("≥", ">=")
        entry: dict[str, Any] = {"tag": str(item["tag"]), "op": op if op in OPS else "="}
        if item.get("ref"):
            entry["ref"] = str(item["ref"])
        else:
            entry["value"] = item.get("value", True)
        items.append(entry)
    return {"match": match if match in MATCHES else "all", "items": items}


def condition_tags(condition: Any) -> list[str]:
    names: list[str] = []
    for item in normalize_condition(condition)["items"]:
        for name in (item["tag"], item.get("ref")):
            if name and name not in names:
                names.append(name)
    return names


def format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return repr(value) if isinstance(value, str) else str(value)


def describe_condition(condition: Any) -> str:
    group = normalize_condition(condition)
    if not group["items"]:
        return "(nessuna condizione)"
    parts = [
        f"{i['tag']} {OP_LABELS[i['op']]} {i['ref'] if i.get('ref') else format_value(i.get('value'))}" for i in group["items"]
    ]
    return (" E " if group["match"] == "all" else " O ").join(parts)


def compare(left: Any, op: str, right: Any) -> bool:
    """Confronto tra valori di tag: numerico se possibile (TRUE = 1), altrimenti tra testi (solo = e ≠)."""
    a, b = _comparable(left), _comparable(right)
    if isinstance(a, float) and isinstance(b, float):
        return {"=": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    if op in ("=", "!="):
        return (str(left).strip().lower() == str(right).strip().lower()) == (op == "=")
    return False


_TRUE = {"true", "vero", "on", "si", "sì", "yes"}
_FALSE = {"false", "falso", "off", "no"}


def _comparable(value: Any) -> Any:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE:
            return 1.0
        if text in _FALSE:
            return 0.0
        try:
            return float(text.replace(",", "."))
        except ValueError:
            return value
    return value


# ---- passi ------------------------------------------------------------------------
def normalize_steps(raw: Any) -> list[dict[str, Any]]:
    steps = []
    for item in raw or ():
        if not isinstance(item, dict):
            continue
        kind = str(item.get("do", "")).lower()
        if kind not in STEP_TYPES:
            continue
        step = dict(item)
        step["do"] = kind
        if kind in ("if", "wait_until"):
            step["when"] = normalize_condition(item.get("when"))
        if kind == "if":
            step["then"] = normalize_steps(item.get("then"))
            step["else"] = normalize_steps(item.get("else"))
        if kind == "popup":
            step["params"] = clean_params(item.get("params"))
        steps.append(step)
    return steps


def walk_steps(steps: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Tutti i passi, anche dentro i rami dei "se"."""
    for step in steps:
        yield step
        if step.get("do") == "if":
            yield from walk_steps(step.get("then") or ())
            yield from walk_steps(step.get("else") or ())


def step_tags(step: dict[str, Any]) -> list[str]:
    names = [n for n in (step.get("tag"), step.get("ref")) if n]
    if step.get("when"):
        names += condition_tags(step["when"])
    return names


def describe_step(step: dict[str, Any]) -> str:
    kind = step.get("do")
    tag = step.get("tag") or "?"
    if kind == "set":
        return f"{tag} ← {step['ref']}" if step.get("ref") else f"{tag} ← {format_value(step.get('value'))}"
    if kind == "toggle":
        return f"inverti {tag}"
    if kind == "add":
        amount = step.get("value", 1)
        try:
            negative = float(amount) < 0
        except (TypeError, ValueError):
            negative = False
        return f"{tag} {'−' if negative else '+'}= {format_value(abs(float(amount)) if negative else amount)}"
    if kind == "pulse":
        return f"impulso su {tag} ({step.get('ms', 500)} ms)"
    if kind == "wait":
        return f"attendi {step.get('ms', 1000)} ms"
    if kind == "wait_until":
        timeout = int(step.get("timeout_ms", 0) or 0)
        return f"attendi finché {describe_condition(step.get('when'))}" + (f" (max {timeout} ms)" if timeout else "")
    if kind == "if":
        return f"se {describe_condition(step.get('when'))}"
    if kind == "page":
        return f"apri pagina {step.get('page') or '?'}"
    if kind == "popup":
        params = step.get("params") or {}
        args = ", ".join(f"{k}={v}" for k, v in params.items())
        return f"apri pop-up {step.get('page') or '?'}" + (f" ({args})" if args else "")
    if kind == "close_popup":
        return "chiudi pop-up"
    if kind in ("recipe_save", "recipe_load"):
        verb = "salva" if kind == "recipe_save" else "carica"
        name = step.get("name") or ""
        return f"{verb} ricetta {step.get('recipe') or '?'}" + (f" «{name}»" if name else " (nome chiesto all'operatore)")
    if kind == "message":
        return f"messaggio «{step.get('text', '')}»"
    if kind == "macro":
        return f"esegui macro {step.get('macro') or '?'}"
    if kind == "stop":
        return "termina macro"
    return str(kind)


def _rename(condition: dict[str, Any], renames: dict[str, str]) -> int:
    changed = 0
    for item in condition.get("items") or ():
        for key in ("tag", "ref"):
            if item.get(key) in renames:
                item[key] = renames[item[key]]
                changed += 1
    return changed


# ---- macro ------------------------------------------------------------------------
@dataclass
class MacroSpec:
    id: str
    name: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    trigger: dict[str, Any] | None = None    # evento: condizione che, diventando vera, avvia la macro
    confirm: str = ""

    @classmethod
    def from_dict(cls, data: Any, where: str) -> "MacroSpec":
        if not isinstance(data, dict) or not data.get("id"):
            raise ConfigError(f"{where}: macro senza id")
        trigger = normalize_condition(data["trigger"]) if data.get("trigger") else None
        return cls(
            id=str(data["id"]),
            name=str(data.get("name") or data["id"]),
            steps=normalize_steps(data.get("steps")),
            trigger=trigger if trigger and trigger["items"] else None,
            confirm=str(data.get("confirm") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "name": self.name}
        if self.confirm:
            data["confirm"] = self.confirm
        if self.trigger and self.trigger.get("items"):
            data["trigger"] = self.trigger
        data["steps"] = self.steps
        return data

    def tag_refs(self) -> list[str]:
        names: list[str] = condition_tags(self.trigger) if self.trigger else []
        for step in walk_steps(self.steps):
            for name in step_tags(step):
                if name not in names:
                    names.append(name)
        return names

    def rename_tags(self, renames: dict[str, str]) -> int:
        changed = _rename(self.trigger, renames) if self.trigger else 0
        for step in walk_steps(self.steps):
            for key in ("tag", "ref"):
                if step.get(key) in renames:
                    step[key] = renames[step[key]]
                    changed += 1
            if step.get("when"):
                changed += _rename(step["when"], renames)
            for key, value in (step.get("params") or {}).items():   # tag passati a una pop-up
                if value in renames:
                    step["params"][key] = renames[value]
                    changed += 1
        return changed

    def called_macros(self) -> list[str]:
        return [s["macro"] for s in walk_steps(self.steps) if s.get("do") == "macro" and s.get("macro")]

    def used_recipes(self) -> list[str]:
        return [s["recipe"] for s in walk_steps(self.steps) if s.get("do") in ("recipe_save", "recipe_load") and s.get("recipe")]

    def popup_calls(self) -> list[tuple[str, dict[str, str]]]:
        """Finestre pop-up aperte dalla macro: (pagina, parametri)."""
        return [(str(s.get("page") or ""), dict(s.get("params") or {})) for s in walk_steps(self.steps) if s.get("do") == "popup"]

    def problems(
        self, registry: Any, page_ids: set[str], macro_ids: set[str], popup_ids: set[str] | None = None,
        recipe_ids: set[str] | None = None,
    ) -> list[str]:
        """Problemi di configurazione (tag inesistenti o non scrivibili, pagine e macro mancanti).

        I tag con segnaposto ({start}) sono parametri di una pop-up: si controllano solo dopo la
        sostituzione (nel progetto, per ogni pop-up che li riceve)."""
        problems: list[str] = []
        where = f"macro {self.id}"
        for name in condition_tags(self.trigger) if self.trigger else ():
            if name not in registry:
                problems.append(f"{where}: evento con tag {name!r} non presente nella tabella tag")
        for step in walk_steps(self.steps):
            kind = step["do"]
            label = f"{where}, passo «{describe_step(step)}»"
            if kind in WRITE_STEPS:
                name = step.get("tag")
                if not name:
                    problems.append(f"{label}: manca il tag")
                elif is_param_ref(name):
                    pass
                elif name not in registry:
                    problems.append(f"{label}: tag {name!r} non presente nella tabella tag")
                elif not registry.get(name).writable:
                    problems.append(f"{label}: il tag {name!r} non è scrivibile")
            for name in step_tags(step):
                if name != step.get("tag") and name not in registry and not is_param_ref(name):
                    problems.append(f"{label}: tag {name!r} non presente nella tabella tag")
            if kind == "page" and step.get("page") not in page_ids:
                problems.append(f"{label}: pagina {step.get('page')!r} inesistente")
            if kind == "popup":
                if step.get("page") not in page_ids:
                    problems.append(f"{label}: pagina {step.get('page')!r} inesistente")
                elif popup_ids is not None and step.get("page") not in popup_ids:
                    problems.append(f"{label}: la pagina {step.get('page')!r} non è una finestra pop-up")
            if kind in ("recipe_save", "recipe_load") and recipe_ids is not None and step.get("recipe") not in recipe_ids:
                problems.append(f"{label}: ricetta {step.get('recipe')!r} inesistente")
            if kind == "macro" and step.get("macro") not in macro_ids:
                problems.append(f"{label}: macro {step.get('macro')!r} inesistente")
            if kind in ("if", "wait_until") and not normalize_condition(step.get("when"))["items"]:
                problems.append(f"{label}: condizione vuota")
        return list(dict.fromkeys(problems))


def new_macro_id(name: str, taken: Iterable[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "macro"
    taken = set(taken)
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}_{n}", n + 1
    return candidate
