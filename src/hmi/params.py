"""Parametri delle finestre pop-up: segnaposto {nome} nei tag e nei testi degli oggetti.

Una pagina pop-up usa i segnaposto al posto dei tag (es. il pulsante di marcia ha tag `{start}`,
il titolo «Motore {nome}»); la macro che la apre passa i valori:
    {"do": "popup", "page": "motore", "params": {"start": "M1_Start", "nome": "1"}}
Il segnaposto può anche essere parte di un nome: `{m}_Start` con m = "M1" diventa `M1_Start`.
Si sostituiscono solo i nomi passati: le altre graffe restano come sono. `{value}` e `{unit}`
sono riservati (valore e unità del tag nei testi degli oggetti) e non sono parametri.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Iterable

RESERVED = frozenset({"value", "unit"})
PARAM_RE = re.compile(r"\{(?!(?:value|unit)\})([A-Za-z_][A-Za-z0-9_]*)\}")


def is_param_ref(text: Any) -> bool:
    """Il testo contiene un segnaposto (es. un tag `{start}` di una pagina pop-up)."""
    return isinstance(text, str) and PARAM_RE.search(text) is not None


def param_names(obj: Any) -> list[str]:
    """Nomi dei segnaposto in un oggetto (stringhe, liste, dizionari annidati), in ordine."""
    names: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, str):
            for name in PARAM_RE.findall(value):
                if name not in names:
                    names.append(name)
        elif isinstance(value, dict):
            for item in value.values():
                visit(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item)

    visit(obj)
    return names


def substitute_text(text: str, params: dict[str, Any]) -> str:
    return PARAM_RE.sub(lambda m: str(params[m.group(1)]) if m.group(1) in params else m.group(0), text)


def substitute(obj: Any, params: dict[str, Any] | None) -> Any:
    """Copia di `obj` con i segnaposto sostituiti in tutte le stringhe (chiavi escluse)."""
    if not params:
        return copy.deepcopy(obj)
    if isinstance(obj, str):
        return substitute_text(obj, params)
    if isinstance(obj, dict):
        return {key: substitute(value, params) for key, value in obj.items()}
    if isinstance(obj, list):
        return [substitute(item, params) for item in obj]
    if isinstance(obj, tuple):
        return tuple(substitute(item, params) for item in obj)
    return copy.deepcopy(obj)


def clean_params(raw: Any) -> dict[str, str]:
    """Parametri di un passo «popup»: nomi validi e valori come testo."""
    if not isinstance(raw, dict):
        return {}
    return {
        str(k).strip(): "" if v is None else str(v)
        for k, v in raw.items()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(k).strip()) and str(k).strip() not in RESERVED
    }


def params_key(params: dict[str, Any] | None) -> str:
    """Chiave stabile di un insieme di parametri (stessa finestra se i parametri coincidono)."""
    return "&".join(f"{k}={params[k]}" for k in sorted(params)) if params else ""
