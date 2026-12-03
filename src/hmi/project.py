"""Modello del progetto HMI (pagine e widget), caricato/salvato in JSON o YAML.

Formato:
{
  "name": "...", "version": 1,
  "canvas": {"width": 1024, "height": 640, "background": "#1e2329", "grid": 10},
  "pages": [
    {"id": "main", "title": "Panoramica", "widgets": [
      {"id": "led1", "type": "led", "tag": "Motor_Running",
       "x": 20, "y": 20, "width": 160, "height": 40, "label": "Marcia",
       "props": {"on_color": "#2ecc40", "off_color": "#e74c3c"}}
    ]}
  ]
}
`props` contiene le proprietà specifiche del tipo di widget (range, colori, decimali...).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from scada_core.config import load_structured_file
from scada_core.errors import ConfigError
from scada_core.registry import TagRegistry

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
            )
        except KeyError as exc:
            raise ConfigError(f"{where}: campo obbligatorio mancante {exc}") from None
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{where}: valore non valido ({exc})") from None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "type": self.type}
        if self.tag:
            data["tag"] = self.tag
        data.update(x=self.x, y=self.y, width=self.width, height=self.height)
        if self.label:
            data["label"] = self.label
        if self.props:
            data["props"] = self.props
        return data


@dataclass
class PageSpec:
    id: str
    title: str
    widgets: list[WidgetSpec] = field(default_factory=list)


@dataclass
class CanvasSpec:
    width: int = 1024
    height: int = 640
    background: str = "#1e2329"
    grid: int = 10


@dataclass
class HmiProject:
    name: str
    pages: list[PageSpec]
    canvas: CanvasSpec = field(default_factory=CanvasSpec)
    path: Path | None = None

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
        )
        pages: list[PageSpec] = []
        widget_ids: set[str] = set()
        for p_index, page_data in enumerate(data.get("pages") or []):
            page_id = str(page_data.get("id", f"page{p_index + 1}"))
            widgets = []
            for w_index, widget_data in enumerate(page_data.get("widgets") or []):
                spec = WidgetSpec.from_dict(widget_data, f"{source}: pagina {page_id!r}, widget #{w_index + 1}")
                if spec.id in widget_ids:
                    raise ConfigError(f"{source}: id widget duplicato {spec.id!r}")
                widget_ids.add(spec.id)
                widgets.append(spec)
            pages.append(PageSpec(page_id, str(page_data.get("title", page_id)), widgets))
        if not pages:
            raise ConfigError(f"{source}: il progetto non contiene pagine")
        return cls(name=str(data.get("name", "HMI")), pages=pages, canvas=canvas)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": FORMAT_VERSION,
            "canvas": {
                "width": self.canvas.width,
                "height": self.canvas.height,
                "background": self.canvas.background,
                "grid": self.canvas.grid,
            },
            "pages": [
                {"id": p.id, "title": p.title, "widgets": [w.to_dict() for w in p.widgets]} for p in self.pages
            ],
        }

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
        tmp.replace(target)  # scrittura atomica: niente progetto troncato se il salvataggio si interrompe
        self.path = target
        return target

    # ---- interrogazioni ----------------------------------------------------
    def all_widgets(self) -> Iterable[WidgetSpec]:
        for page in self.pages:
            yield from page.widgets

    def tag_names(self) -> set[str]:
        return {w.tag for w in self.all_widgets() if w.tag}

    def validate(self, registry: TagRegistry, known_types: Iterable[str]) -> list[str]:
        """Problemi non bloccanti (il widget viene comunque mostrato, disabilitato)."""
        known = set(known_types)
        problems = []
        for widget in self.all_widgets():
            if widget.type not in known:
                problems.append(f"widget {widget.id}: tipo {widget.type!r} sconosciuto (disponibili: {sorted(known)})")
            if widget.tag and widget.tag not in registry:
                problems.append(f"widget {widget.id}: tag {widget.tag!r} non presente nella tabella tag")
        return problems
