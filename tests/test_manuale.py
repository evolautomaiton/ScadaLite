"""Manuale utente: ogni oggetto HMI e ogni driver è documentato, segnaposto e immagini esistono."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MANUALE = ROOT / "docs" / "manuale"
# oggetti descritti insieme a un altro (stesse proprietà o sezione comune)
DESCRITTI_ALTROVE = {"knob": "Manopola", "ellipse": "Ellisse", "polygon": "Poligono", "line": "Linea"}


def _testo() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((MANUALE / "capitoli").glob("*.md")))


def _genera():
    spec = importlib.util.spec_from_file_location("genera_manuale", MANUALE / "genera_manuale.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["genera_manuale"] = module
    spec.loader.exec_module(module)
    return module


def test_ogni_oggetto_e_driver_documentato() -> None:
    from hmi.widgets.base import WIDGET_TYPES
    import hmi.widgets  # noqa: F401
    from scada_core.connections import DRIVERS

    testo = _testo()
    for type_name in WIDGET_TYPES:
        assert f"{{{{proprieta:{type_name}}}}}" in testo or DESCRITTI_ALTROVE.get(type_name, "§").lower() in testo.lower(), type_name
    for driver in DRIVERS:
        assert f"{{{{impostazioni:{driver}}}}}" in testo, driver


def test_immagini_esistono_o_sono_generate() -> None:
    generate = (MANUALE / "illustrazioni.py").read_text(encoding="utf-8")
    for name in re.findall(r"\]\(img/([^)\s]+)\)", _testo()):
        assert (MANUALE / "img" / name).is_file() or f'"{name}"' in generate, name


def test_html_senza_segnaposto(tmp_path: Path) -> None:
    pytest.importorskip("markdown")
    page = _genera().build_html(MANUALE / "img", tmp_path).read_text(encoding="utf-8")
    assert "{{" not in page and ":::" not in page
    assert page.count("<h1") >= 6 and 'class="indice"' in page
    assert "Figura 1." in page
