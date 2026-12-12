"""Ricette: insiemi di tag i cui valori si salvano con un nome e si reimpostano in seguito.

Nel progetto (chiave "recipes") ogni ricetta elenca i tag che ne fanno parte:
    {"id": "formato", "name": "Formato prodotto", "description": "...", "tags": ["Speed_Setpoint", "Recipe_Number"]}

I valori salvati stanno in file JSON, uno per nome, nella cartella `ricette/<id>/` accanto al
progetto (es. config/ricette/formato/Vasetto 250 g.json):
    {"recipe": "formato", "name": "Vasetto 250 g", "saved_at": "2026-12-12T10:00:00+01:00",
     "values": {"Speed_Setpoint": 1500.0, "Recipe_Number": 3}}
I file si possono copiare tra impianti o modificare a mano; al caricamento ogni valore viene
controllato sul tipo del tag, e i tag mancanti nel file o non scrivibili vengono segnalati.

Salvataggio e caricamento in esercizio: «Pulsante ricetta» sulle pagine, oppure i passi macro
"recipe_save" / "recipe_load" (con un nome fisso, o vuoto per chiederlo all'operatore).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from scada_core.errors import ConfigError, TagValueError
from scada_core.models import TagValue, coerce_value

FOLDER = "ricette"
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class RecipeError(Exception):
    pass


@dataclass
class RecipeSpec:
    id: str
    name: str
    tags: list[str] = field(default_factory=list)
    description: str = ""

    @classmethod
    def from_dict(cls, data: Any, where: str) -> "RecipeSpec":
        if not isinstance(data, dict) or not data.get("id"):
            raise ConfigError(f"{where}: ricetta senza id")
        tags = [str(t).strip() for t in data.get("tags") or [] if str(t).strip()]
        return cls(
            id=str(data["id"]),
            name=str(data.get("name") or data["id"]),
            tags=list(dict.fromkeys(tags)),
            description=str(data.get("description") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "name": self.name}
        if self.description:
            data["description"] = self.description
        data["tags"] = list(self.tags)
        return data

    def problems(self, registry: Any) -> list[str]:
        where = f"ricetta {self.name}"
        if not self.tags:
            return [f"{where}: nessun tag selezionato"]
        problems = []
        for name in self.tags:
            if name not in registry:
                problems.append(f"{where}: tag {name!r} non presente nella tabella tag")
            elif not registry.get(name).writable:
                problems.append(f"{where}: il tag {name!r} non è scrivibile (si salva ma non si può reimpostare)")
        return problems

    def rename_tags(self, renames: dict[str, str]) -> int:
        changed = sum(1 for t in self.tags if t in renames)
        self.tags = list(dict.fromkeys(renames.get(t, t) for t in self.tags))
        return changed


def new_recipe_id(name: str, taken: Iterable[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "ricetta"
    taken = set(taken)
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}_{n}", n + 1
    return candidate


def clean_name(name: str) -> str:
    """Nome valido come file su Windows e Linux; RecipeError se vuoto o non ammesso."""
    text = _INVALID.sub("_", str(name or "")).strip().rstrip(".")
    if not text:
        raise RecipeError("il nome è vuoto")
    if len(text) > 100:
        raise RecipeError("il nome è troppo lungo (al massimo 100 caratteri)")
    if text.upper().split(".")[0] in _RESERVED:
        raise RecipeError(f"{text!r} è un nome riservato di Windows")
    return text


# ---- valori -----------------------------------------------------------------------------------
@dataclass
class RecipeData:
    recipe: str
    name: str
    values: dict[str, Any]
    saved_at: str = ""
    path: Path | None = None

    @property
    def saved_text(self) -> str:
        try:
            return datetime.fromisoformat(self.saved_at).astimezone().strftime("%d/%m/%Y %H:%M")
        except ValueError:
            return ""


def collect_values(recipe: RecipeSpec, last_value: Callable[[str], TagValue | None]) -> tuple[dict[str, Any], list[str]]:
    """Valori attuali dei tag della ricetta; i tag senza un valore valido sono in `missing`."""
    values, missing = {}, []
    for name in recipe.tags:
        value = last_value(name)
        if value is None or not value.is_good or value.value is None:
            missing.append(name)
        else:
            values[name] = _plain(value.value)
    return values, missing


def _plain(value: Any) -> Any:
    if isinstance(value, (bool, int, float, str)):
        return value
    if hasattr(value, "item"):      # numpy
        return value.item()
    return str(value)


def prepare_writes(recipe: RecipeSpec, data: RecipeData, registry: Any) -> tuple[list[tuple[str, Any]], list[str]]:
    """Scritture da fare (tag, valore convertito al tipo del tag) e problemi da mostrare.

    Si scrivono solo i tag della ricetta presenti nel file; quelli del file che non fanno più
    parte della ricetta si ignorano."""
    writes, problems = [], []
    for name in recipe.tags:
        if name not in data.values:
            problems.append(f"{name}: non presente nel file, lasciato com'è")
            continue
        if name not in registry:
            problems.append(f"{name}: non presente nella tabella tag")
            continue
        tag = registry.get(name)
        if not tag.writable:
            problems.append(f"{name}: non scrivibile")
            continue
        try:
            writes.append((name, coerce_value(tag.data_type, data.values[name])))
        except (TagValueError, TypeError, ValueError) as exc:
            problems.append(f"{name}: valore {data.values[name]!r} non valido ({exc})")
    return writes, problems


# ---- file -------------------------------------------------------------------------------------
class RecipeStore:
    """File delle ricette: `root/<id ricetta>/<nome>.json`."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    @classmethod
    def for_project(cls, project_path: Path | None) -> "RecipeStore":
        base = Path(project_path).resolve().parent if project_path else Path.cwd()
        return cls(base / FOLDER)

    def folder(self, recipe: RecipeSpec | str) -> Path:
        return self.root / (recipe.id if isinstance(recipe, RecipeSpec) else str(recipe))

    def path(self, recipe: RecipeSpec | str, name: str) -> Path:
        return self.folder(recipe) / f"{clean_name(name)}.json"

    def exists(self, recipe: RecipeSpec | str, name: str) -> bool:
        return self.path(recipe, name).exists()

    def list(self, recipe: RecipeSpec | str) -> list[RecipeData]:
        """Ricette salvate, dalla più recente; i file illeggibili vengono saltati."""
        folder = self.folder(recipe)
        if not folder.is_dir():
            return []
        result = []
        for path in folder.glob("*.json"):
            try:
                result.append(self._read(path))
            except RecipeError:
                continue
        return sorted(result, key=lambda d: (d.saved_at, d.name), reverse=True)

    def load(self, recipe: RecipeSpec | str, name: str) -> RecipeData:
        path = self.path(recipe, name)
        if path.exists():
            return self._read(path)
        for data in self.list(recipe):     # file rinominato a mano: si cerca il nome scritto dentro
            if data.name == name:
                return data
        raise RecipeError(f"ricetta «{name}» non trovata ({path})")

    def save(self, recipe: RecipeSpec, name: str, values: dict[str, Any]) -> RecipeData:
        path = self.path(recipe, name)
        data = RecipeData(recipe.id, clean_name(name), dict(values), datetime.now().astimezone().isoformat(timespec="seconds"), path)
        payload = {"recipe": recipe.id, "recipe_name": recipe.name, "name": data.name, "saved_at": data.saved_at,
                   "values": data.values}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            raise RecipeError(f"salvataggio di «{data.name}» non riuscito: {exc.strerror or exc}") from exc
        return data

    def delete(self, recipe: RecipeSpec | str, name: str) -> None:
        try:
            self.path(recipe, name).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise RecipeError(f"eliminazione di «{name}» non riuscita: {exc.strerror or exc}") from exc

    @staticmethod
    def _read(path: Path) -> RecipeData:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RecipeError(f"{path.name}: file non leggibile ({exc})") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("values"), dict):
            raise RecipeError(f"{path.name}: manca l'elenco dei valori")
        return RecipeData(
            recipe=str(payload.get("recipe") or path.parent.name),
            name=str(payload.get("name") or path.stem),
            values=dict(payload["values"]),
            saved_at=str(payload.get("saved_at") or ""),
            path=path,
        )
