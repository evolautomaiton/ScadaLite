"""Esecuzione delle macro nel thread GUI, senza bloccarlo: attese e impulsi passano da QTimer.

- `run(id)` avvia una macro; se è già in corso la nuova richiesta viene ignorata (niente
  sequenze sovrapposte sugli stessi comandi). Con i parametri di una pop-up (`params`) la stessa
  macro può girare insieme per oggetti diversi (motore 1 e motore 2): conta la coppia
  macro + parametri, e nei passi i segnaposto {nome} sono sostituiti.
- Eventi: la condizione `trigger` di una macro la avvia quando passa da falsa a vera (fronte di
  salita); all'avvio dell'HMI una condizione già vera non la fa partire. Attivi solo in esercizio.
- Pagine: `page_shown(id)` esegue on_close della pagina lasciata e on_open della nuova.
- Un errore (tag non scrivibile, valore non valido, attesa scaduta) ferma la macro e lo segnala
  con `failed`; i passi già eseguiti restano eseguiti.
- Dopo una scrittura la macro usa il valore scritto finché il PLC non ne pubblica uno più recente:
  così "inverti" due volte di seguito o un confronto subito dopo una scrittura funzionano.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import QObject, QTimer, Signal

from scada_core.models import TagValue, TagValueError, coerce_value
from scada_core.registry import TagRegistry

from .macros import MAX_DEPTH, MacroSpec, compare, condition_tags, describe_condition, describe_step, normalize_condition
from .params import is_param_ref, params_key, substitute
from .project import HmiProject
from .tag_bus import TagBus

POLL_MS = 100           # controllo delle condizioni di "attendi condizione"
STEP_BUDGET = 10_000    # passi consecutivi senza attese prima di fermare una macro (sicurezza)


class MacroError(Exception):
    pass


class _Stop(Exception):
    pass


def evaluate(condition: Any, read: Callable[[str], Any]) -> bool | None:
    """Esito di una condizione; None se un tag coinvolto non ha un valore valido."""
    group = normalize_condition(condition)
    if not group["items"]:
        return None
    results = []
    for item in group["items"]:
        try:
            left = read(item["tag"])
            right = read(item["ref"]) if item.get("ref") else item.get("value")
        except MacroError:
            return None
        results.append(compare(left, item["op"], right))
    return all(results) if group["match"] == "all" else any(results)


def run_key(macro_id: str, params: dict[str, Any] | None = None) -> str:
    """Chiave di un'esecuzione: la macro, più i parametri se avviata da una pop-up."""
    key = params_key(params)
    return f"{macro_id}|{key}" if key else macro_id


class MacroRun:
    """Una macro in esecuzione: pila di (passi, indice) per i rami dei "se" e le macro chiamate."""

    def __init__(
        self, engine: "MacroEngine", macro: MacroSpec, source: str, params: dict[str, Any] | None = None, origin: Any = None
    ) -> None:
        self.engine = engine
        self.macro = macro
        self.source = source
        self.params = dict(params or {})
        self.origin = origin                  # pop-up da cui è partita (per «chiudi pop-up»)
        self.key = run_key(macro.id, self.params)
        self.stack: list[list[Any]] = [[macro.steps, 0, macro.id]]
        self.written: dict[str, tuple[Any, datetime]] = {}
        self.deadline: float | None = None             # scadenza dell'attesa condizione in corso
        self.after_wait: tuple[str, Any] | None = None   # scrittura di fine impulso
        self.timer = QTimer(engine)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.advance)
        self.done = False

    # ---- valori ----
    def read(self, name: str) -> Any:
        """Valore del tag (quello scritto dalla macro se più recente); MacroError se non noto."""
        value = self.engine.bus.last_value(name)
        written = self.written.get(name)
        if written is not None and (value is None or value.timestamp <= written[1]):
            return written[0]
        if value is None or not value.is_good or value.value is None:
            raise MacroError(f"il tag {name} non ha un valore valido")
        return value.value

    def test(self, condition: Any) -> bool:
        """Condizione di un "se" o di un'attesa: con un valore non noto non è vera."""
        return evaluate(condition, self.read) is True

    def write(self, name: str, raw: Any) -> None:
        registry = self.engine.registry
        if is_param_ref(name):
            raise MacroError(f"parametro {name} non passato alla macro (va avviata da una pop-up che lo riceve)")
        if not name or name not in registry:
            raise MacroError(f"tag {name!r} non presente nella tabella tag")
        tag = registry.get(name)
        if not tag.writable:
            raise MacroError(f"il tag {name} non è scrivibile")
        try:
            value = coerce_value(tag.data_type, raw)
        except TagValueError as exc:
            raise MacroError(f"{name}: {exc}") from None
        self.engine.bus.write(name, value)
        self.written[name] = (value, datetime.now(timezone.utc))
        logger.debug("Macro {}: {} = {!r}", self.macro.id, name, value)

    # ---- esecuzione ----
    def advance(self) -> None:
        if self.done:
            return
        try:
            if self.after_wait is not None:
                name, value = self.after_wait
                self.after_wait = None
                self.write(name, value)
            budget = STEP_BUDGET
            while self.stack:
                frame = self.stack[-1]
                steps, index = frame[0], frame[1]
                if index >= len(steps):
                    self.stack.pop()
                    continue
                frame[1] += 1
                budget -= 1
                if budget <= 0:
                    raise MacroError("troppi passi senza attese: macro fermata")
                delay = self.execute(substitute(steps[index], self.params) if self.params else steps[index])
                if delay is not None:
                    self.timer.start(max(0, int(delay)))
                    return
            self.finish(True, "")
        except _Stop:
            self.finish(True, "")
        except MacroError as exc:
            self.finish(False, str(exc))

    def execute(self, step: dict[str, Any]) -> int | None:
        """Esegue un passo; restituisce i ms da attendere prima del successivo (None = subito)."""
        kind = step["do"]
        try:
            if kind == "set":
                self.write(step.get("tag", ""), self.read(step["ref"]) if step.get("ref") else step.get("value"))
            elif kind == "toggle":
                self.write(step.get("tag", ""), not bool(compare(self.read(step.get("tag", "")), "=", True)))
            elif kind == "add":
                current = float(self.read(step.get("tag", "")))
                total = current + float(str(step.get("value", 1)).replace(",", "."))
                self.write(step.get("tag", ""), int(total) if total.is_integer() else total)
            elif kind == "pulse":
                self.write(step.get("tag", ""), True)
                self.after_wait = (step.get("tag", ""), False)
                return int(step.get("ms", 500) or 0)
            elif kind == "wait":
                return int(step.get("ms", 1000) or 0)
            elif kind == "wait_until":
                if self.test(step.get("when")):
                    self.deadline = None
                    return None
                timeout = int(step.get("timeout_ms", 0) or 0)
                if self.deadline is None:
                    self.deadline = time.monotonic() + timeout / 1000 if timeout else float("inf")
                if time.monotonic() >= self.deadline:
                    self.deadline = None
                    raise MacroError(f"condizione non raggiunta entro {timeout} ms")
                self.stack[-1][1] -= 1        # si ripete lo stesso passo al prossimo controllo
                return POLL_MS
            elif kind == "if":
                branch = step.get("then") if self.test(step.get("when")) else step.get("else")
                if branch:
                    self.stack.append([branch, 0, self.stack[-1][2]])
            elif kind == "page":
                if not self.engine.navigate(str(step.get("page") or "")):
                    raise MacroError(f"pagina {step.get('page')!r} inesistente")
            elif kind == "popup":
                if not self.engine.open_popup(str(step.get("page") or ""), dict(step.get("params") or {}), self.macro.name):
                    raise MacroError(f"finestra pop-up {step.get('page')!r} inesistente")
            elif kind == "close_popup":
                self.engine.close_popup(self.origin)
            elif kind in ("recipe_save", "recipe_load"):
                action = "save" if kind == "recipe_save" else "load"
                outcome = self.engine.recipe_action(action, str(step.get("recipe") or ""), str(step.get("name") or ""))
                if outcome is None:      # l'operatore ha annullato la scelta: la macro finisce qui
                    raise _Stop()
                if outcome:
                    raise MacroError(outcome)
            elif kind == "message":
                self.engine.message.emit(str(step.get("text") or ""), False)
            elif kind == "macro":
                target = self.engine.project.macro(step.get("macro"))
                if target is None:
                    raise MacroError(f"macro {step.get('macro')!r} inesistente")
                chain = [frame[2] for frame in self.stack]
                if target.id in chain or len(chain) >= MAX_DEPTH:
                    raise MacroError(f"la macro {target.id} richiama se stessa")
                self.stack.append([target.steps, 0, target.id])
            elif kind == "stop":
                raise _Stop()
        except (TypeError, ValueError) as exc:
            raise MacroError(f"passo «{describe_step(step)}»: {exc}") from None
        except MacroError as exc:
            if str(exc).startswith("passo"):
                raise
            raise MacroError(f"passo «{describe_step(step)}»: {exc}") from None
        return None

    def cancel(self) -> None:
        self.timer.stop()
        self.done = True
        if self.after_wait is not None:   # impulso interrotto: il tag non resta a TRUE
            name, value = self.after_wait
            self.after_wait = None
            try:
                self.write(name, value)
            except MacroError as exc:
                logger.warning("Macro {}: fine impulso non scritta: {}", self.macro.id, exc)

    def finish(self, ok: bool, error: str) -> None:
        self.timer.stop()
        self.done = True
        self.engine._finished(self, ok, error)


class MacroEngine(QObject):
    started = Signal(str, str)          # id macro, origine (pulsante, evento, pagina…)
    finished = Signal(str, bool, str)   # id, riuscita, errore
    message = Signal(str, bool)         # testo, è un errore

    def __init__(
        self,
        bus: TagBus,
        registry: TagRegistry,
        project: HmiProject,
        navigate: Callable[[str], bool],
        parent: QObject | None = None,
        *,
        open_popup: Callable[[str, dict[str, Any], str], bool] | None = None,
        close_popup: Callable[[Any], None] | None = None,
        recipe_action: Callable[[str, str, str], str | None] | None = None,
    ) -> None:
        """`open_popup(pagina, parametri, origine)` apre una finestra pop-up; `close_popup(pop-up)`
        chiude quella da cui è partita la macro (None = tutte); `recipe_action(azione, ricetta, nome)`
        salva ("save") o carica ("load") una ricetta e restituisce "" se riuscita, il messaggio
        d'errore, oppure None se l'operatore ha annullato."""
        super().__init__(parent)
        self.bus = bus
        self.registry = registry
        self.project = project
        self.navigate = navigate
        self.open_popup = open_popup or (lambda _page, _params, _source: False)
        self.close_popup = close_popup or (lambda _origin: None)
        self.recipe_action = recipe_action or (lambda _action, _recipe, _name: "ricette non disponibili")
        self.active = True                 # eventi e pagine: solo in esercizio
        self.runs: dict[str, MacroRun] = {}
        self._trigger_state: dict[str, bool | None] = {}
        self._trigger_tags: set[str] = set()
        self._page: str | None = None
        bus.tag_updated.connect(self._on_tag)
        self.set_project(project)

    # ---- configurazione ----
    def set_project(self, project: HmiProject) -> None:
        self.stop_all()
        self.project = project
        self._page = None
        self._trigger_state = {m.id: None for m in project.macros if m.trigger}
        self._trigger_tags = {name for m in project.macros if m.trigger for name in condition_tags(m.trigger)}
        for macro_id in self._trigger_state:   # stato iniziale: una condizione già vera non avvia
            self._trigger_state[macro_id] = self._evaluate_trigger(project.macro(macro_id))

    def set_registry(self, registry: TagRegistry) -> None:
        self.registry = registry

    def refresh_triggers(self) -> None:
        """Dopo una modifica delle macro: nuovi eventi, senza fermare quelle in corso."""
        old = self._trigger_state
        self._trigger_state = {m.id: old.get(m.id, None) for m in self.project.macros if m.trigger}
        self._trigger_tags = {name for m in self.project.macros if m.trigger for name in condition_tags(m.trigger)}
        for macro_id, state in self._trigger_state.items():
            if state is None:
                self._trigger_state[macro_id] = self._evaluate_trigger(self.project.macro(macro_id))

    # ---- esecuzione ----
    def is_running(self, macro_id: str, params: dict[str, Any] | None = None) -> bool:
        return run_key(macro_id, params) in self.runs

    def run(self, macro_id: str | None, source: str = "", params: dict[str, Any] | None = None, origin: Any = None) -> bool:
        macro = self.project.macro(macro_id)
        if macro is None:
            self.message.emit(f"Macro {macro_id!r} inesistente", True)
            return False
        return self.run_spec(macro, source, params, origin)

    def run_spec(self, macro: MacroSpec, source: str = "", params: dict[str, Any] | None = None, origin: Any = None) -> bool:
        """Esegue `macro` anche se non è (ancora) nel progetto, es. «Esegui ora» dall'editor."""
        key = run_key(macro.id, params)
        if key in self.runs:
            logger.info("Macro {} già in esecuzione: avvio da {} ignorato", key, source or "comando")
            return False
        run = MacroRun(self, macro, source, params, origin)
        self.runs[key] = run
        logger.info("Macro {} avviata ({})", key, source or "comando")
        self.started.emit(macro.id, source)
        run.advance()
        return True

    def stop(self, key: str) -> None:
        """Ferma un'esecuzione (chiave di `runs`: id della macro, con i parametri se ne ha)."""
        run = self.runs.pop(key, None)
        if run is not None:
            run.cancel()
            logger.info("Macro {} interrotta", key)

    def stop_all(self) -> None:
        for macro_id in list(self.runs):
            self.stop(macro_id)

    def _finished(self, run: MacroRun, ok: bool, error: str) -> None:
        if self.runs.get(run.key) is run:
            del self.runs[run.key]
        if ok:
            logger.info("Macro {} completata", run.macro.id)
        else:
            logger.warning("Macro {} fermata: {}", run.macro.id, error)
            self.message.emit(f"Macro «{run.macro.name}» fermata: {error}", True)
        self.finished.emit(run.macro.id, ok, error)

    # ---- eventi ----
    def _read(self, name: str) -> Any:
        value = self.bus.last_value(name)
        if value is None or not value.is_good or value.value is None:
            raise MacroError(f"il tag {name} non ha un valore valido")
        return value.value

    def _evaluate_trigger(self, macro: MacroSpec | None) -> bool | None:
        """None finché i tag non hanno un valore valido: il primo valore non conta come fronte."""
        if macro is None or not macro.trigger:
            return None
        return evaluate(macro.trigger, self._read)

    def _on_tag(self, value: TagValue) -> None:
        if value.name not in self._trigger_tags:
            return
        for macro in self.project.macros:
            if not macro.trigger or value.name not in condition_tags(macro.trigger):
                continue
            state = self._evaluate_trigger(macro)
            before = self._trigger_state.get(macro.id)
            self._trigger_state[macro.id] = state
            if state is True and before is False and self.active:
                self.run(macro.id, f"evento: {describe_condition(macro.trigger)}")

    # ---- pagine ----
    def page_shown(self, page_id: str | None) -> None:
        if page_id == self._page:
            return
        previous, self._page = self._page, page_id
        if not self.active:   # in modifica si cambia pagina senza avviare macro
            return
        old = self.project.page(previous) if previous else None
        new = self.project.page(page_id) if page_id else None
        if old is not None and old.on_close:
            self.run(old.on_close, f"chiusura pagina {old.title}")
        if new is not None and new.on_open:
            self.run(new.on_open, f"apertura pagina {new.title}")
