"""Modello del progetto HMI (pagine e widget), caricato/salvato in JSON o YAML.

Formato:
{
  "name": "...", "version": 1,
  "canvas": {"width": 1024, "height": 640, "background": "#1e2329", "grid": 10},
  "pages": [
    {"id": "main", "title": "Panoramica", "width": 1280, "height": 800, "widgets": [
      {"id": "led1", "type": "led", "tag": "Motor_Running",
       "x": 20, "y": 20, "width": 160, "height": 40, "label": "Marcia",
       "props": {"on_color": "#2ecc40", "off_color": "#e74c3c"}}
    ]}
  ]
}
`props` contiene le proprietà specifiche del tipo di widget (range, colori, decimali...).
`width`/`height` di una pagina sono facoltativi: se mancano vale la dimensione di `canvas`.

Adattamento allo schermo in esercizio: `canvas.scale` (predefinito del progetto) e `scale` della
pagina (facoltativo): "none" dimensione reale con barre di scorrimento, "fit" adatta mantenendo
le proporzioni, "stretch" riempie la finestra.

Visibilità condizionata di un widget (tag Bool facoltativi):
  "hide_tag": "Pompa_Esclusa", "hide_when": true       nascosto quando il tag vale hide_when
  "disable_tag": "Manuale", "disable_when": false      disattivato (non cliccabile) quando vale disable_when
`hide_when`/`disable_when` valgono true se omessi.

Macro (sequenze di comandi sui tag, vedi `macros.py`): elenco "macros" del progetto; una pagina
le avvia con "on_open" / "on_close", l'oggetto macro_button a comando, una condizione come evento.

Ricette (vedi `recipes.py`): elenco "recipes" del progetto, ognuna con i suoi tag; i valori si
salvano con un nome e si reimpostano dal «Pulsante ricetta» o dai passi macro recipe_save / recipe_load.

Finestra pop-up: pagina con "popup": true. Non compare fra le schede in esercizio: si apre sopra
le altre (passo macro "popup", pulsante pagina o tocco), resta sopra l'HMI e si chiude con la
X, con Esc o con il passo macro "close_popup". Nei tag e nei testi dei suoi oggetti i segnaposto
{nome} sono i parametri passati dalla macro (vedi `params.py`): un'unica pop-up «Motore» serve
tutti i motori.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from scada_core.config import load_structured_file, replace_file
from scada_core.errors import ConfigError
from scada_core.registry import TagRegistry

from .macros import MacroSpec
from .page_lock import DEFAULT_LOCK_MINUTES, is_password_hash
from .recipes import RecipeSpec
from .params import is_param_ref, param_names, substitute

FORMAT_VERSION = 1


@dataclass
class WidgetSpec:
    id: str
    type: str
    x: int
    y: int
    width: int
    height: int
    tag: str | None = None
    label: str = ""
    props: dict[str, Any] = field(default_factory=dict)
    hide_tag: str | None = None          # nascosto quando il tag vale hide_when
    hide_when: bool = True
    disable_tag: str | None = None       # disattivato quando il tag vale disable_when
    disable_when: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any], where: str) -> "WidgetSpec":
        try:
            return cls(
                id=str(data["id"]),
                type=str(data["type"]).lower(),
                x=int(data.get("x", 0)),
                y=int(data.get("y", 0)),
                width=int(data.get("width", 120)),
                height=int(data.get("height", 40)),
                tag=data.get("tag") or None,
                label=str(data.get("label", "")),
                props=dict(data.get("props") or {}),
                hide_tag=data.get("hide_tag") or None,
                hide_when=_flag(data.get("hide_when", True)),
                disable_tag=data.get("disable_tag") or None,
                disable_when=_flag(data.get("disable_when", True)),
            )
        except KeyError as exc:
            raise ConfigError(f"{where}: campo obbligatorio mancante {exc}") from None
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{where}: valore non valido ({exc})") from None

    def tag_refs(self) -> list[str]:
        """Tutti i tag usati: `tag`, serie dei trend, indicatori aggiuntivi dei gauge, condizioni."""
        refs = [self.tag] if self.tag else []
        for key in LIST_TAG_PROPS:
            for item in self.props.get(key) or ():
                name = item.get("tag") if isinstance(item, dict) else item
                if name and str(name) not in refs:
                    refs.append(str(name))
        for name in self.condition_tags() + self.animation_tags():
            if name not in refs:
                refs.append(name)
        return refs

    def animations(self) -> list[dict[str, Any]]:
        """Animazioni delle forme grafiche (props.anim), ognuna con il suo tag."""
        anim = self.props.get("anim")
        return [a for a in anim.values() if isinstance(a, dict)] if isinstance(anim, dict) else []

    def animation_tags(self) -> list[str]:
        names: list[str] = []
        for entry in self.animations():
            if entry.get("tag") and str(entry["tag"]) not in names:
                names.append(str(entry["tag"]))
        return names

    def touch(self) -> dict[str, Any]:
        anim = self.props.get("anim")
        touch = anim.get("touch") if isinstance(anim, dict) else None
        return touch if isinstance(touch, dict) else {}

    def condition_tags(self) -> list[str]:
        """Tag che nascondono o disattivano il widget."""
        return [t for t in (self.hide_tag, self.disable_tag) if t]

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "type": self.type}
        if self.tag:
            data["tag"] = self.tag
        data.update(x=self.x, y=self.y, width=self.width, height=self.height)
        if self.label:
            data["label"] = self.label
        if self.props:
            data["props"] = self.props
        if self.hide_tag:
            data["hide_tag"] = self.hide_tag
            data["hide_when"] = self.hide_when
        if self.disable_tag:
            data["disable_tag"] = self.disable_tag
            data["disable_when"] = self.disable_when
        return data


LIST_TAG_PROPS = ("series", "pointers")   # props a elenco i cui elementi riferiscono un tag


def _rename_in_list(items: Any, renames: dict[str, str]) -> int:
    """Rinomina i tag di un elenco ("Tag" o {"tag": ...}); restituisce quanti ne ha cambiati."""
    if not isinstance(items, list):
        return 0
    changed = 0
    for index, item in enumerate(items):
        name = item.get("tag") if isinstance(item, dict) else item
        if name in renames:
            if isinstance(item, dict):
                item["tag"] = renames[name]
            else:
                items[index] = renames[name]
            changed += 1
    return changed


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(value)


SCALE_MODES = ("none", "fit", "stretch")
SCALE_LABELS = {
    "none": "Nessuno (dimensione reale, barre di scorrimento)",
    "fit": "Adatta (mantiene le proporzioni)",
    "stretch": "Estendi (riempie la finestra)",
}


def _scale_mode(value: Any, default: str | None) -> str | None:
    if value in (None, ""):
        return default
    mode = str(value).strip().lower()
    return mode if mode in SCALE_MODES else default


PAGE_FITS = ("cover", "contain", "stretch", "center", "tile")


@dataclass
class PageSpec:
    id: str
    title: str
    widgets: list[WidgetSpec] = field(default_factory=list)
    background: str | None = None            # colore; None = quello del canvas
    background_image: str | None = None      # percorso relativo alla cartella del progetto
    background_fit: str = "cover"
    width: int | None = None                 # pixel; None = dimensione del canvas del progetto
    height: int | None = None
    scale: str | None = None                 # none | fit | stretch; None = quello del progetto
    on_open: str | None = None               # macro eseguita all'apertura della pagina
    on_close: str | None = None              # macro eseguita lasciando la pagina
    popup: bool = False                      # finestra pop-up (in primo piano, con parametri)
    password: str | None = None              # hash della password d'apertura (page_lock); None = libera
    lock_minutes: int = DEFAULT_LOCK_MINUTES # dopo averla lasciata resta sbloccata per… (0 = chiedi sempre)

    @property
    def protected(self) -> bool:
        return bool(self.password)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "title": self.title}
        if self.popup:
            data["popup"] = True
        if self.width:
            data["width"] = self.width
        if self.height:
            data["height"] = self.height
        if self.scale:
            data["scale"] = self.scale
        if self.background:
            data["background"] = self.background
        if self.background_image:
            data["background_image"] = self.background_image
            data["background_fit"] = self.background_fit
        if self.on_open:
            data["on_open"] = self.on_open
        if self.on_close:
            data["on_close"] = self.on_close
        if self.password:
            data["password"] = self.password
            data["lock_minutes"] = self.lock_minutes
        data["widgets"] = [w.to_dict() for w in self.widgets]
        return data


def _password_hash(value: Any, where: str) -> str | None:
    """Solo hash creati dall'HMI: una password scritta in chiaro nel file non è accettata."""
    if value in (None, ""):
        return None
    if not is_password_hash(value):
        raise ConfigError(f"{where}: password non valida (va impostata dall'HMI, non scritta nel file)")
    return str(value)


def _lock_minutes(value: Any, where: str) -> int:
    if value in (None, ""):
        return DEFAULT_LOCK_MINUTES
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: lock_minutes {value!r} non valido") from None
    return max(0, min(minutes, 24 * 60))


MIN_PAGE_SIZE = 100
MAX_PAGE_SIZE = 10000


def _page_size(value: Any, where: str) -> int | None:
    if value in (None, ""):
        return None
    try:
        size = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: dimensione {value!r} non valida") from None
    if not MIN_PAGE_SIZE <= size <= MAX_PAGE_SIZE:
        raise ConfigError(f"{where}: dimensione {size} fuori dall'intervallo {MIN_PAGE_SIZE}-{MAX_PAGE_SIZE}")
    return size


@dataclass
class CanvasSpec:
    width: int = 1024
    height: int = 640
    background: str = "#1e2329"
    grid: int = 10
    scale: str = "fit"                       # adattamento allo schermo predefinito delle pagine


def param_source(widget: "WidgetSpec") -> dict[str, Any]:
    """Dati dell'oggetto in cui cercare i parametri delle pop-up: il formato di «Data e ora» ha
    segnaposto propri ({date}, {time}…) che non sono parametri."""
    data = widget.to_dict()
    if widget.type == "clock" and isinstance(data.get("props"), dict):
        data["props"] = {k: v for k, v in data["props"].items() if k != "text"}
    return data


@dataclass
class HmiProject:
    name: str
    pages: list[PageSpec]
    canvas: CanvasSpec = field(default_factory=CanvasSpec)
    path: Path | None = None
    macros: list[MacroSpec] = field(default_factory=list)
    recipes: list[RecipeSpec] = field(default_factory=list)
    edit_password: str | None = None         # hash della password per la modalità modifica

    # ---- I/O ----------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> "HmiProject":
        path = Path(path).resolve()
        data = load_structured_file(path)
        project = cls.from_dict(data, source=str(path))
        project.path = path
        return project

    @classmethod
    def from_dict(cls, data: Any, source: str = "<progetto>") -> "HmiProject":
        if not isinstance(data, dict):
            raise ConfigError(f"{source}: la radice deve essere un oggetto")
        version = int(data.get("version", FORMAT_VERSION))
        if version > FORMAT_VERSION:
            raise ConfigError(f"{source}: versione formato {version} non supportata (max {FORMAT_VERSION})")
        canvas_data = data.get("canvas") or {}
        canvas = CanvasSpec(
            width=int(canvas_data.get("width", 1024)),
            height=int(canvas_data.get("height", 640)),
            background=str(canvas_data.get("background", "#1e2329")),
            grid=max(1, int(canvas_data.get("grid", 10))),
            scale=_scale_mode(canvas_data.get("scale"), "fit") or "fit",
        )
        pages: list[PageSpec] = []
        widget_ids: set[str] = set()
        for p_index, page_data in enumerate(data.get("pages") or []):
            page_id = str(page_data.get("id", f"page{p_index + 1}"))
            if any(p.id == page_id for p in pages):
                raise ConfigError(f"{source}: id pagina duplicato {page_id!r}")
            widgets = []
            for w_index, widget_data in enumerate(page_data.get("widgets") or []):
                spec = WidgetSpec.from_dict(widget_data, f"{source}: pagina {page_id!r}, widget #{w_index + 1}")
                if spec.id in widget_ids:
                    raise ConfigError(f"{source}: id widget duplicato {spec.id!r}")
                widget_ids.add(spec.id)
                widgets.append(spec)
            fit = str(page_data.get("background_fit", "cover")).lower()
            pages.append(
                PageSpec(
                    page_id,
                    str(page_data.get("title", page_id)),
                    widgets,
                    background=page_data.get("background") or None,
                    background_image=page_data.get("background_image") or None,
                    background_fit=fit if fit in PAGE_FITS else "cover",
                    width=_page_size(page_data.get("width"), f"{source}: pagina {page_id!r}"),
                    height=_page_size(page_data.get("height"), f"{source}: pagina {page_id!r}"),
                    scale=_scale_mode(page_data.get("scale"), None),
                    on_open=page_data.get("on_open") or None,
                    on_close=page_data.get("on_close") or None,
                    popup=_flag(page_data.get("popup", False)),
                    password=_password_hash(page_data.get("password"), f"{source}: pagina {page_id!r}"),
                    lock_minutes=_lock_minutes(page_data.get("lock_minutes"), f"{source}: pagina {page_id!r}"),
                )
            )
        if not pages:
            raise ConfigError(f"{source}: il progetto non contiene pagine")
        macros: list[MacroSpec] = []
        for m_index, macro_data in enumerate(data.get("macros") or []):
            macro = MacroSpec.from_dict(macro_data, f"{source}: macro #{m_index + 1}")
            if any(m.id == macro.id for m in macros):
                raise ConfigError(f"{source}: id macro duplicato {macro.id!r}")
            macros.append(macro)
        recipes: list[RecipeSpec] = []
        for r_index, recipe_data in enumerate(data.get("recipes") or []):
            recipe = RecipeSpec.from_dict(recipe_data, f"{source}: ricetta #{r_index + 1}")
            if any(r.id == recipe.id for r in recipes):
                raise ConfigError(f"{source}: id ricetta duplicato {recipe.id!r}")
            recipes.append(recipe)
        return cls(name=str(data.get("name", "HMI")), pages=pages, canvas=canvas, macros=macros, recipes=recipes,
                   edit_password=_password_hash(data.get("edit_password"), f"{source}: password di modifica"))

    def to_dict(self) -> dict[str, Any]:
        data = {
            "name": self.name,
            "version": FORMAT_VERSION,
            "canvas": {
                "width": self.canvas.width,
                "height": self.canvas.height,
                "background": self.canvas.background,
                "grid": self.canvas.grid,
                "scale": self.canvas.scale,
            },
            "pages": [p.to_dict() for p in self.pages],
        }
        if self.macros:
            data["macros"] = [m.to_dict() for m in self.macros]
        if self.recipes:
            data["recipes"] = [r.to_dict() for r in self.recipes]
        if self.edit_password:
            data["edit_password"] = self.edit_password
        return data

    def save(self, path: str | Path | None = None) -> Path:
        target = Path(path).resolve() if path else self.path
        if target is None:
            raise ConfigError("percorso di salvataggio non specificato")
        if target.suffix.lower() in (".yaml", ".yml"):
            text = yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True)
        else:
            text = json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        replace_file(tmp, target)  # scrittura atomica: niente progetto troncato se il salvataggio si interrompe
        self.path = target
        return target

    # ---- interrogazioni ----------------------------------------------------
    def page_size(self, page: PageSpec) -> tuple[int, int]:
        return page.width or self.canvas.width, page.height or self.canvas.height

    def page_scale(self, page: PageSpec) -> str:
        return page.scale or self.canvas.scale

    def macro(self, macro_id: str | None) -> MacroSpec | None:
        return next((m for m in self.macros if m.id == macro_id), None)

    def recipe(self, recipe_id: str | None) -> RecipeSpec | None:
        return next((r for r in self.recipes if r.id == recipe_id), None)

    def recipe_users(self, recipe_id: str) -> list[str]:
        """Pulsanti e macro che usano la ricetta (per avvisare prima di eliminarla)."""
        users = [f"pulsante {w.id}" for w in self.all_widgets() if w.type == "recipe_button" and w.props.get("recipe") == recipe_id]
        return users + [f"macro {m.name}" for m in self.macros if recipe_id in m.used_recipes()]

    def macro_users(self, macro_id: str) -> list[str]:
        """Chi avvia la macro: pulsanti, pagine, altre macro (per avvisare prima di eliminarla)."""
        users = [f"pulsante {w.id}" for w in self.all_widgets() if w.type == "macro_button" and w.props.get("macro") == macro_id]
        users += [f"oggetto {w.id} (tocco)" for w in self.all_widgets() if w.touch().get("macro") == macro_id]
        for page in self.pages:
            if macro_id in (page.on_open, page.on_close):
                users.append(f"pagina {page.title}")
        users += [f"macro {m.name}" for m in self.macros if m.id != macro_id and macro_id in m.called_macros()]
        return users

    def page(self, page_id: str) -> PageSpec | None:
        return next((p for p in self.pages if p.id == page_id), None)

    def new_page_id(self, title: str) -> str:
        """Id univoco ricavato dal titolo ("Sala pompe" -> "sala_pompe", poi "sala_pompe_2"...)."""
        base = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_") or "pagina"
        taken = {p.id for p in self.pages}
        candidate, n = base, 2
        while candidate in taken:
            candidate, n = f"{base}_{n}", n + 1
        return candidate

    def page_links(self, page_id: str) -> list[WidgetSpec]:
        """Pulsanti di navigazione che portano alla pagina `page_id`."""
        return [w for w in self.all_widgets() if w.type == "page_button" and w.props.get("page") == page_id]

    def all_widgets(self) -> Iterable[WidgetSpec]:
        for page in self.pages:
            yield from page.widgets

    def tag_names(self) -> set[str]:
        """Tag da seguire: quelli degli oggetti e delle macro, e quelli che le macro passano alle pop-up."""
        names = {name for w in self.all_widgets() for name in w.tag_refs()}
        names |= {name for m in self.macros for name in m.tag_refs()}
        names |= {name for r in self.recipes for name in r.tags}      # valori da salvare nelle ricette
        for macro in self.macros:
            for page_id, params in macro.popup_calls():
                names |= set(self.popup_tag_refs(page_id, params))
        return {n for n in names if not is_param_ref(n)}

    # ---- finestre pop-up ----------------------------------------------------
    def popup_ids(self) -> set[str]:
        return {p.id for p in self.pages if p.popup}

    def page_macros(self, page: PageSpec) -> list[MacroSpec]:
        """Macro avviate dalla pagina (pulsanti, tocchi, apertura/chiusura) e quelle che richiamano."""
        ids = [w.props.get("macro") for w in page.widgets if w.type == "macro_button"]
        ids += [w.touch().get("macro") for w in page.widgets]
        ids += [page.on_open, page.on_close]
        result: list[MacroSpec] = []
        pending = [i for i in ids if i]
        while pending:
            macro = self.macro(pending.pop(0))
            if macro is not None and macro not in result:
                result.append(macro)
                pending += macro.called_macros()
        return result

    def page_params(self, page: PageSpec) -> list[str]:
        """Parametri usati dalla pagina: segnaposto nel titolo, negli oggetti e nelle sue macro."""
        sources: list[Any] = [page.title, [param_source(w) for w in page.widgets]]
        sources += [m.to_dict() for m in self.page_macros(page)]
        return param_names(sources)

    def popup_tag_refs(self, page_id: str, params: dict[str, Any]) -> list[str]:
        """Tag effettivi di una pop-up aperta con `params` (oggetti e macro della pagina)."""
        page = self.page(page_id)
        if page is None:
            return []
        names = [n for w in page.widgets for n in w.tag_refs()] + [n for m in self.page_macros(page) for n in m.tag_refs()]
        return list(dict.fromkeys(substitute(names, params)))

    def rename_tags(self, renames: dict[str, str]) -> int:
        """Aggiorna i riferimenti ai tag rinominati (tag del widget, condizioni, serie e indicatori)."""
        changed = 0
        for widget in self.all_widgets():
            for attr in ("tag", "hide_tag", "disable_tag"):
                if getattr(widget, attr) in renames:
                    setattr(widget, attr, renames[getattr(widget, attr)])
                    changed += 1
            for key in LIST_TAG_PROPS:
                changed += _rename_in_list(widget.props.get(key), renames)
            for entry in widget.animations():
                if entry.get("tag") in renames:
                    entry["tag"] = renames[entry["tag"]]
                    changed += 1
        for macro in self.macros:
            changed += macro.rename_tags(renames)
        for recipe in self.recipes:
            changed += recipe.rename_tags(renames)
        return changed

    def widgets_using(self, tag: str) -> list[str]:
        users = [w.id for w in self.all_widgets() if tag in w.tag_refs()]
        users += [f"macro {m.name}" for m in self.macros if tag in m.tag_refs()]
        users += [f"ricetta {r.name}" for r in self.recipes if tag in r.tags]
        return users + [f"macro {m.name} (parametro pop-up)" for m in self.macros
                        if any(tag in params.values() for _page, params in m.popup_calls())]

    def validate(self, registry: TagRegistry, known_types: Iterable[str]) -> list[str]:
        """Problemi non bloccanti (il widget viene comunque mostrato, disabilitato)."""
        known = set(known_types)
        problems = []
        for widget in self.all_widgets():
            if widget.type not in known:
                problems.append(f"widget {widget.id}: tipo {widget.type!r} sconosciuto (disponibili: {sorted(known)})")
            for name in widget.tag_refs():
                if name not in registry and not is_param_ref(name):
                    problems.append(f"widget {widget.id}: tag {name!r} non presente nella tabella tag")
            for name in widget.condition_tags():
                tag = registry.get(name) if name in registry else None
                if tag is not None and not (tag.data_type.is_bool or tag.data_type.is_numeric):
                    problems.append(f"widget {widget.id}: il tag di visibilità {name!r} deve essere Bool (è {tag.data_type.value})")
            if widget.type == "page_button" and self.page(str(widget.props.get("page") or "")) is None:
                problems.append(f"widget {widget.id}: pagina di destinazione {widget.props.get('page')!r} inesistente")
            if widget.type == "macro_button" and self.macro(widget.props.get("macro")) is None:
                problems.append(f"widget {widget.id}: macro {widget.props.get('macro')!r} inesistente")
            if widget.type == "recipe_button" and self.recipe(widget.props.get("recipe")) is None:
                problems.append(f"widget {widget.id}: ricetta {widget.props.get('recipe')!r} inesistente")
            touch = widget.touch()
            if touch.get("macro") and self.macro(touch["macro"]) is None:
                problems.append(f"widget {widget.id}: macro del tocco {touch['macro']!r} inesistente")
            if touch.get("page") and self.page(str(touch["page"])) is None:
                problems.append(f"widget {widget.id}: pagina del tocco {touch['page']!r} inesistente")
        page_ids, macro_ids = {p.id for p in self.pages}, {m.id for m in self.macros}
        for page in self.pages:
            for key, macro_id in (("apertura", page.on_open), ("chiusura", page.on_close)):
                if macro_id and macro_id not in macro_ids:
                    problems.append(f"pagina {page.id}: macro di {key} {macro_id!r} inesistente")
            used = param_names([param_source(w) for w in page.widgets])
            if used and not page.popup:
                problems.append(f"pagina {page.id}: usa i parametri {', '.join('{' + n + '}' for n in used)} ma non è una finestra pop-up")
        for macro in self.macros:
            problems += macro.problems(registry, page_ids, macro_ids, self.popup_ids(), {r.id for r in self.recipes})
            for page_id, params in macro.popup_calls():
                page = self.page(page_id)
                if page is None or not page.popup:
                    continue
                missing = [n for n in self.page_params(page) if n not in params]
                if missing:
                    problems.append(f"macro {macro.id}: pop-up {page_id} senza i parametri {', '.join(missing)}")
                for name in self.popup_tag_refs(page_id, params):
                    if not is_param_ref(name) and name not in registry:
                        problems.append(f"macro {macro.id}: pop-up {page_id}, tag {name!r} non presente nella tabella tag")
        for recipe in self.recipes:
            problems += recipe.problems(registry)
        return list(dict.fromkeys(problems))
