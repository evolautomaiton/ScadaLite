"""Formule dei tag derivati: espressioni sicure (niente `eval`) sui valori di altri tag.

Un tag derivato appartiene a una connessione con driver `derived` e al posto dell'indirizzo ha
una formula, ad esempio:

    Tank_Raw * 0.1 + 2                    scalatura (guadagno e offset)
    (Temp_F - 32) / 1.8                   conversione di unità
    scale(Level_Raw, 0, 27648, 0, 100)    scala lineare da grezzo a ingegneristico
    max(T1, T2, T3)                       calcolo su più tag
    Motor_Running and not Alarm_Active    condizione booleana
    "Marcia" if Motor_Running else "Ferma"

I nomi sono i tag (o le costanti `pi`, `e`); un tag con un nome non valido come identificatore
(es. con punti o trattini) si indica con `tag("Nome.strano")`. Operatori: + - * / // % **,
confronti, and / or / not, `a if condizione else b`, operatori sui bit & | ^ ~ << >>
(`^` è lo XOR: la potenza è `**`).

La formula di scrittura (`write_formula`) rende il tag scrivibile: `Destinazione = espressione`,
dove `value` è il valore scritto dall'operatore, es. `Tank_Raw = (value - 2) / 0.1`.
"""

from __future__ import annotations

import ast
import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from .errors import ConfigError

DERIVED_DRIVER = "derived"
WRITE_VALUE = "value"           # nome del valore scritto nella formula di scrittura
MAX_LENGTH = 2000
_MAX_INT_EXPONENT = 64
_MAX_SHIFT = 64


class FormulaError(ConfigError):
    """Formula non valida (sintassi, funzione o nome non ammesso)."""


class FormulaEvalError(Exception):
    """Errore durante il calcolo (divisione per zero, argomento fuori dominio...)."""


# ---- funzioni ammesse -----------------------------------------------------------------
def _scale(x: float, in_lo: float, in_hi: float, out_lo: float, out_hi: float) -> float:
    if in_hi == in_lo:
        raise FormulaEvalError("scale: intervallo di ingresso nullo")
    return out_lo + (x - in_lo) * (out_hi - out_lo) / (in_hi - in_lo)


def _clamp(x: float, lo: float, hi: float) -> float:
    return min(max(x, lo), hi)


def _bit(x: int, n: int) -> bool:
    if not 0 <= int(n) < 64:
        raise FormulaEvalError("bit: posizione fuori dall'intervallo 0-63")
    return bool((int(x) >> int(n)) & 1)


def _round(x: float, digits: int = 0) -> float:
    return round(x, int(digits)) if digits else float(round(x))


def _if(condition: Any, a: Any, b: Any) -> Any:
    return a if condition else b


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": _round,
    "floor": math.floor,
    "ceil": math.ceil,
    "trunc": math.trunc,
    "sqrt": math.sqrt,
    "exp": math.exp,
    "log": math.log,
    "log10": math.log10,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "atan2": math.atan2,
    "degrees": math.degrees,
    "radians": math.radians,
    "hypot": math.hypot,
    "int": int,
    "float": float,
    "bool": bool,
    "str": str,
    "scale": _scale,
    "clamp": _clamp,
    "bit": _bit,
    "if_": _if,
}
CONSTANTS: dict[str, float] = {"pi": math.pi, "e": math.e}

FUNCTION_HELP = (
    "abs, min, max, round(x, cifre), floor, ceil, trunc, sqrt, exp, log, log10, sin, cos, tan, asin, acos, atan,"
    " atan2, degrees, radians, hypot, int, float, bool, str, scale(x, in_min, in_max, out_min, out_max),"
    " clamp(x, min, max), bit(x, n), if_(condizione, a, b); costanti pi, e"
)

_BIN_OPS: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: _power(a, b),
    ast.BitAnd: lambda a, b: int(a) & int(b),
    ast.BitOr: lambda a, b: int(a) | int(b),
    ast.BitXor: lambda a, b: int(a) ^ int(b),
    ast.LShift: lambda a, b: int(a) << _shift(b),
    ast.RShift: lambda a, b: int(a) >> _shift(b),
}
_UNARY_OPS: dict[type, Callable[[Any], Any]] = {
    ast.USub: lambda a: -a,
    ast.UAdd: lambda a: +a,
    ast.Not: lambda a: not a,
    ast.Invert: lambda a: ~int(a),
}
_COMPARE_OPS: dict[type, Callable[[Any, Any], bool]] = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
}


def _power(a: Any, b: Any) -> Any:
    # Un intero elevato a un esponente enorme bloccherebbe il processo: oltre la soglia si usa il float.
    if isinstance(a, int) and isinstance(b, int) and abs(b) > _MAX_INT_EXPONENT:
        return float(a) ** b
    return a ** b


def _shift(b: Any) -> int:
    n = int(b)
    if not 0 <= n <= _MAX_SHIFT:
        raise FormulaEvalError(f"scorrimento di {n} bit fuori dall'intervallo 0-{_MAX_SHIFT}")
    return n


# ---- formula compilata ----------------------------------------------------------------------
@dataclass(frozen=True)
class Formula:
    """Formula analizzata: `names` sono i tag (o le variabili, es. `value`) da cui dipende."""

    text: str
    tree: ast.Expression
    names: frozenset[str]

    def evaluate(self, values: Mapping[str, Any]) -> Any:
        try:
            return _Evaluator(values).visit(self.tree.body)
        except FormulaEvalError:
            raise
        except ZeroDivisionError:
            raise FormulaEvalError("divisione per zero") from None
        except (ValueError, TypeError, OverflowError, ArithmeticError) as exc:
            raise FormulaEvalError(str(exc) or type(exc).__name__) from None


def parse_formula(text: str, *, variables: Iterable[str] = ()) -> Formula:
    """Analizza e controlla una formula. Solleva `FormulaError` con un messaggio leggibile.

    `variables` sono nomi ammessi oltre ai tag (es. `value` nella formula di scrittura): non
    finiscono tra le dipendenze come tag, ma restano in `names`.
    """
    source = str(text or "").strip()
    if not source:
        raise FormulaError("formula vuota")
    if len(source) > MAX_LENGTH:
        raise FormulaError(f"formula troppo lunga (massimo {MAX_LENGTH} caratteri)")
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as exc:
        where = f" (colonna {exc.offset})" if exc.offset else ""
        raise FormulaError(f"formula non valida{where}: {exc.msg}") from None
    names: set[str] = set()
    _check(tree.body, names, set(variables))
    return Formula(source, tree, frozenset(names))


def _check(node: ast.AST, names: set[str], variables: set[str]) -> None:
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, (int, float, str, bool)) or node.value is None:
            raise FormulaError(f"costante non ammessa: {node.value!r}")
        return
    if isinstance(node, ast.Name):
        if node.id in FUNCTIONS:
            raise FormulaError(f"{node.id} è una funzione: va chiamata con le parentesi, es. {node.id}(…)")
        if node.id not in CONSTANTS:
            names.add(node.id)
        return
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BIN_OPS:
            raise FormulaError("operatore non ammesso")
        _check(node.left, names, variables)
        _check(node.right, names, variables)
        return
    if isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY_OPS:
            raise FormulaError("operatore non ammesso")
        _check(node.operand, names, variables)
        return
    if isinstance(node, ast.BoolOp):
        for value in node.values:
            _check(value, names, variables)
        return
    if isinstance(node, ast.Compare):
        if any(type(op) not in _COMPARE_OPS for op in node.ops):
            raise FormulaError("confronto non ammesso (usare == != < <= > >=)")
        _check(node.left, names, variables)
        for comparator in node.comparators:
            _check(comparator, names, variables)
        return
    if isinstance(node, ast.IfExp):
        for part in (node.test, node.body, node.orelse):
            _check(part, names, variables)
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise FormulaError("chiamata non ammessa")
        if node.keywords:
            raise FormulaError(f"{node.func.id}: argomenti con nome non ammessi")
        if node.func.id == "tag":
            if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                raise FormulaError('tag(...) vuole il nome del tag tra virgolette, es. tag("Linea1.Velocità")')
            names.add(node.args[0].value)
            return
        if node.func.id not in FUNCTIONS:
            raise FormulaError(f"funzione sconosciuta: {node.func.id} (disponibili: {', '.join(FUNCTIONS)})")
        for arg in node.args:
            _check(arg, names, variables)
        return
    if isinstance(node, ast.Attribute):
        raise FormulaError(f'per un tag con il punto nel nome usare tag("…"), es. tag("{ast.unparse(node)}")')
    raise FormulaError(f"elemento non ammesso nella formula: {type(node).__name__}")


class _Evaluator:
    def __init__(self, values: Mapping[str, Any]) -> None:
        self.values = values

    def _name(self, name: str) -> Any:
        if name in self.values:
            return self.values[name]
        if name in CONSTANTS:
            return CONSTANTS[name]
        raise FormulaEvalError(f"valore di {name} non disponibile")

    def visit(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return self._name(node.id)
        if isinstance(node, ast.BinOp):
            return _BIN_OPS[type(node.op)](self.visit(node.left), self.visit(node.right))
        if isinstance(node, ast.UnaryOp):
            return _UNARY_OPS[type(node.op)](self.visit(node.operand))
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                result: Any = True
                for value in node.values:
                    result = self.visit(value)
                    if not result:
                        return result
                return result
            result = False
            for value in node.values:
                result = self.visit(value)
                if result:
                    return result
            return result
        if isinstance(node, ast.Compare):
            left = self.visit(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = self.visit(comparator)
                if not _COMPARE_OPS[type(op)](left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self.visit(node.body) if self.visit(node.test) else self.visit(node.orelse)
        if isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name)
            if node.func.id == "tag":
                return self._name(node.args[0].value)  # type: ignore[attr-defined]
            return FUNCTIONS[node.func.id](*(self.visit(arg) for arg in node.args))
        raise FormulaEvalError(f"elemento non ammesso: {type(node).__name__}")


# ---- formula di scrittura -------------------------------------------------------------------
_ASSIGN_RE = re.compile(r"^\s*(?:tag\(\s*([\"'])(?P<quoted>.+?)\1\s*\)|(?P<plain>[^\s=]+))\s*=(?!=)\s*(?P<expr>.+)$", re.S)


@dataclass(frozen=True)
class WriteFormula:
    """`Destinazione = espressione`: il valore scritto (`value`) è convertito e scritto nel tag destinazione."""

    target: str
    formula: Formula

    @property
    def text(self) -> str:
        return f"{self.target} = {self.formula.text}"

    @property
    def tag_names(self) -> frozenset[str]:
        """Tag letti dalla formula (oltre a `value`)."""
        return self.formula.names - {WRITE_VALUE}


def parse_write_formula(text: str) -> WriteFormula:
    match = _ASSIGN_RE.match(str(text or ""))
    if not match:
        raise FormulaError("formula di scrittura non valida: atteso «Tag_destinazione = espressione con value»,"
                           " es. Tank_Raw = (value - 2) / 0.1")
    target = (match.group("quoted") or match.group("plain") or "").strip()
    formula = parse_formula(match.group("expr"), variables=(WRITE_VALUE,))
    if WRITE_VALUE not in formula.names:
        raise FormulaError("la formula di scrittura deve usare value (il valore scritto dall'operatore)")
    return WriteFormula(target, formula)


# ---- validazione per l'editor e il registro -------------------------------------------------------
def validate_formula(text: str) -> str:
    """Validatore dell'indirizzo per il driver `derived`: messaggio d'errore o ""."""
    try:
        parse_formula(text)
    except FormulaError as exc:
        return str(exc)
    return ""


def check_derived_tags(tags: Iterable[Any], derived_connections: Iterable[str], default_connection: str = "") -> dict[str, list[str]]:
    """Problemi dei tag derivati che richiedono l'intera tabella: tag inesistenti, cicli,
    formula di scrittura. Restituisce {nome del tag: [problemi]}.

    `tags` sono `TagDefinition`; `derived_connections` i nomi delle connessioni `derived`.
    """
    tags = list(tags)
    derived_conns = set(derived_connections)
    by_name = {t.name: t for t in tags}
    problems: dict[str, list[str]] = {}
    deps: dict[str, frozenset[str]] = {}

    def add(name: str, message: str) -> None:
        problems.setdefault(name, []).append(message)

    for tag in tags:
        is_derived = (tag.connection or default_connection) in derived_conns
        write_text = getattr(tag, "write_formula", "")
        if not is_derived:
            if write_text:
                add(tag.name, "la formula di scrittura vale solo per i tag di una connessione «Tag calcolati»")
            continue
        try:
            formula = parse_formula(tag.node_id)
        except FormulaError:
            continue  # già segnalato dal validatore dell'indirizzo
        missing = sorted(n for n in formula.names if n not in by_name)
        if missing:
            add(tag.name, f"la formula usa tag inesistenti: {', '.join(missing)}")
        if tag.name in formula.names:
            add(tag.name, "la formula non può usare il tag stesso")
        deps[tag.name] = formula.names
        if write_text:
            try:
                write = parse_write_formula(write_text)
            except FormulaError as exc:
                add(tag.name, str(exc))
            else:
                target = by_name.get(write.target)
                if target is None:
                    add(tag.name, f"formula di scrittura: tag destinazione {write.target!r} inesistente")
                elif target.name == tag.name:
                    add(tag.name, "formula di scrittura: la destinazione non può essere il tag stesso")
                elif not target.writable:
                    add(tag.name, f"formula di scrittura: il tag destinazione {target.name} non è scrivibile")
                missing = sorted(n for n in write.tag_names if n not in by_name)
                if missing:
                    add(tag.name, f"formula di scrittura: tag inesistenti {', '.join(missing)}")
                if not tag.writable:
                    add(tag.name, "c'è una formula di scrittura: spuntare «scrivibile» (o cancellarla)")
        elif tag.writable:
            add(tag.name, "un tag calcolato scrivibile richiede la formula di scrittura")
    for name in find_cycles(deps):
        add(name, "riferimento circolare tra tag calcolati")
    return problems


def find_cycles(deps: Mapping[str, Iterable[str]]) -> list[str]:
    """Tag calcolati che fanno parte di un ciclo di dipendenze (solo tra tag di `deps`)."""
    state: dict[str, int] = {}     # 1 = in visita, 2 = concluso
    cyclic: set[str] = set()
    stack: list[str] = []

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for dep in deps.get(node, ()):
            if dep not in deps:
                continue
            if state.get(dep) == 1:
                cyclic.update(stack[stack.index(dep):])
            elif dep not in state:
                visit(dep)
        stack.pop()
        state[node] = 2

    for node in deps:
        if node not in state:
            visit(node)
    return sorted(cyclic)
