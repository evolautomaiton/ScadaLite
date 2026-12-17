"""Parte Qt del servizio remoto (thread principale): valori, comandi, macro, pop-up, allarmi.

Il browser non sceglie mai quale tag scrivere: manda «pagina, pop-up, oggetto, azione» e il server
ricava il tag dalla definizione dell'oggetto nel progetto (con i parametri della pop-up che il
server stesso ha aperto). Così da remoto si comandano solo gli oggetti del progetto, e solo se:
- l'utente ha il ruolo «operatore»;
- l'oggetto non è nascosto o disattivato dai suoi tag di visibilità;
- il tag è scrivibile e il valore è valido (limiti dell'inserimento numerico compresi).
Un pulsante a pressione mantenuta da remoto torna a FALSE al rilascio, alla disconnessione o dopo
MOMENTARY_MAX_S secondi; gli impulsi li temporizza il server, non il browser.
Eventi e macro di apertura/chiusura delle pagine restano dell'HMI locale: da remoto partono solo
le macro avviate esplicitamente (pulsanti macro e tocchi).
Ricette: il «Pulsante ricetta» chiede al server l'elenco dei salvataggi e i loro valori, poi salva
o carica per nome; ogni valore caricato passa per gli stessi controlli di una scrittura remota.
Nelle macro avviate da remoto i passi ricetta funzionano solo con un nome fisso.
"""

from __future__ import annotations

import math
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import QObject, QTimer

from hmi.macro_engine import MacroEngine
from hmi.page_lock import UnlockTracker
from hmi.params import params_key, substitute, substitute_text
from hmi.project import HmiProject, PageSpec, WidgetSpec
from hmi.recipes import RecipeError, RecipeStore, clean_name, collect_values, prepare_writes
from hmi.tag_bus import TagBus
from scada_core.alarms import AlarmEngine
from scada_core.models import TagValue, TagValueError, coerce_value, int_range
from scada_core.registry import TagRegistry

from .security import AuditLog, Session

FLUSH_MS = 250                 # invio dei valori cambiati ai browser
MOMENTARY_MAX_S = 10.0         # pressione mantenuta da remoto: rilascio forzato dopo…
PROJECT_CHECK_MS = 5000
WRITE_TYPES = ("button", "numeric_input", "text_input", "slider", "knob")


class CommandError(Exception):
    """Comando rifiutato: il messaggio va all'utente remoto."""


# ---- progetto per il browser ------------------------------------------------------------------
def _normalized_props(widget: WidgetSpec) -> dict[str, Any]:
    from hmi.widgets.gauge import normalize_pointers, parse_zones
    from hmi.widgets.multistate import normalize_states
    from hmi.widgets.shapes import normalize_points
    from hmi.widgets.trend import normalize_series

    props = dict(widget.props)
    if widget.type == "multistate":
        props["states"] = normalize_states(props.get("states"))
    elif widget.type == "gauge":
        props["pointers"] = normalize_pointers(props.get("pointers"))
        try:
            props["zones"] = [list(z) for z in parse_zones(props.get("zones"))]
        except ValueError:
            props["zones"] = []
    elif widget.type == "trend":
        props["series"] = normalize_series(props.get("series"))
    elif widget.type in ("polygon", "line"):
        props["points"] = normalize_points(props.get("points"))
    return props


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return str(value)


def project_payload(project: HmiProject, registry: TagRegistry) -> dict[str, Any]:
    """Progetto per il browser: pagine e oggetti (proprietà normalizzate), nomi e conferme delle
    macro (non i loro passi), descrizione dei tag usati. Niente percorsi del server."""
    pages = [page_payload(project, page, widgets=not page.protected) for page in project.pages]
    names = project.tag_names() | {t.name for t in registry.alarm_tags()}
    tags = {}
    for name in sorted(names):
        if name not in registry:
            continue
        tag = registry.get(name)
        bounds = int_range(tag.data_type)
        tags[name] = {"type": tag.data_type.value, "writable": tag.writable, "unit": str(tag.extra.get("unit", "") or ""),
                      "description": tag.description, "integer": tag.data_type.is_integer,
                      "min": bounds[0] if bounds else None, "max": bounds[1] if bounds else None}
    return {
        "name": project.name,
        "pages": pages,
        "macros": {m.id: {"name": m.name, "confirm": m.confirm} for m in project.macros},
        "recipes": {r.id: {"name": r.name, "tags": list(r.tags)} for r in project.recipes},
        # tutti i tag (per lo storico del «Pulsante log / storico»): nome, descrizione, unità
        "tag_list": [[t.name, t.description, str(t.extra.get("unit", "") or "")] for t in registry],
        "tags": tags,
    }


def page_payload(project: HmiProject, page: PageSpec, *, widgets: bool = True) -> dict[str, Any]:
    """Una pagina per il browser. Di una pagina protetta, finché non è sbloccata, si mandano
    solo titolo e dimensioni: oggetti e immagine di sfondo arrivano dopo la password."""
    width, height = project.page_size(page)
    items = []
    for widget in page.widgets if widgets else ():
        data = widget.to_dict()
        data["props"] = _normalized_props(widget)
        items.append(data)
    return {
        "id": page.id, "title": page.title, "width": width, "height": height, "popup": page.popup,
        "background": page.background or project.canvas.background,
        "background_image": (page.background_image or "") if widgets else "",
        "background_fit": page.background_fit, "scale": project.page_scale(page), "widgets": items,
        "protected": page.protected, "locked": page.protected and not widgets,
    }


def project_files(project: HmiProject) -> set[str]:
    """Immagini usate dal progetto (percorsi come scritti nel progetto): le sole servite."""
    files = {p.background_image for p in project.pages if p.background_image}
    for widget in project.all_widgets():
        if widget.type == "image" and widget.props.get("file"):
            files.add(str(widget.props["file"]))
        for state in widget.props.get("states") or () if widget.type == "multistate" else ():
            if isinstance(state, dict) and state.get("image"):
                files.add(str(state["image"]))
    return {f for f in files if f}


def tag_value_json(value: TagValue) -> list[Any]:
    return [_json_value(value.value), value.is_good, value.timestamp.timestamp() if value.timestamp else None]


# ---- client remoto --------------------------------------------------------------------------------
class RemoteClient(QObject):
    """Stato di un browser collegato: pop-up aperte, macro, pulsanti premuti. Vive nel thread Qt."""

    def __init__(self, backend: "Backend", session: Session, send: Callable[[dict[str, Any]], None]) -> None:
        super().__init__(backend)
        self.backend = backend
        self.session = session
        self.send = send
        self.popups: dict[str, tuple[str, dict[str, str]]] = {}
        self.held: dict[str, QTimer] = {}
        self.unlocks = UnlockTracker()    # pagine protette sbloccate da questo utente
        self.engine = MacroEngine(backend.bus, backend.registry, backend.project, self._navigate, self,
                                  open_popup=self._open_popup, close_popup=self._close_popup,
                                  recipe_action=self._macro_recipe)
        self.engine.active = False        # niente eventi né macro di pagina da remoto
        self.engine.message.connect(lambda text, error: self.send({"type": "message", "text": text, "error": error}))
        self.engine.started.connect(lambda _id, _src: self._send_runs())
        self.engine.finished.connect(lambda _id, _ok, _err: self._send_runs())

    # ---- richiamate dal motore delle macro ----
    def _navigate(self, page_id: str) -> bool:
        page = self.backend.project.page(page_id)
        if page is None:
            return False
        if page.popup:
            return self._open_popup(page.id, {}, "")
        self.send({"type": "navigate", "page": page.id})
        return True

    def _open_popup(self, page_id: str, params: dict[str, Any], source: str = "") -> bool:
        page = self.backend.project.page(page_id)
        if page is None:
            return False
        params = {str(k): str(v) for k, v in (params or {}).items()}
        key = params_key(params)
        popup_id = next((pid for pid, (pg, pr) in self.popups.items() if pg == page.id and params_key(pr) == key), None)
        if popup_id is None:
            popup_id = secrets.token_urlsafe(8)
            self.popups[popup_id] = (page.id, params)
            self.backend.audit_event(self.session, "popup", page=page.id, params=params)
        self.send({"type": "popup_open", "id": popup_id, "page": page.id, "params": params,
                   "title": substitute_text(page.title, params)})
        return True

    def _close_popup(self, origin: Any) -> None:
        ids = [origin] if isinstance(origin, str) and origin in self.popups else list(self.popups)
        for popup_id in ids:
            closed = self.popups.pop(popup_id, None)
            if closed and not any(pg == closed[0] for pg, _pr in self.popups.values()):
                self._left(closed[0])
            self.send({"type": "popup_close", "id": popup_id})

    def _macro_recipe(self, action: str, recipe_id: str, name: str) -> str:
        if not name:
            return "da remoto il passo ricetta richiede un nome fisso"
        try:
            text = self.backend.run_recipe(self.session, action, recipe_id, name, reason="macro")
        except CommandError as exc:
            return str(exc)
        self.send({"type": "message", "text": text, "error": False})
        return ""

    def _send_runs(self) -> None:
        self.send({"type": "runs", "keys": sorted(self.engine.runs)})

    # ---- comandi dal browser ----
    def context(self, msg: dict[str, Any]) -> tuple[PageSpec, dict[str, str], str | None]:
        """Pagina, parametri e pop-up del comando; la pop-up deve essere stata aperta dal server."""
        popup_id = msg.get("popup")
        if popup_id:
            if popup_id not in self.popups:
                raise CommandError("finestra pop-up non più aperta")
            page_id, params = self.popups[popup_id]
            page = self.backend.project.page(page_id)
        else:
            page, params = self.backend.project.page(str(msg.get("page") or "")), {}
            if page is not None and page.popup:
                raise CommandError("una pop-up si apre solo dal progetto")
        if page is None:
            raise CommandError("pagina inesistente")
        if page.protected and not self.unlocks.is_unlocked(page.id):
            raise CommandError("pagina protetta: inserire la password")
        return page, params, popup_id

    def _unlock(self, msg: dict[str, Any]) -> dict[str, Any]:
        page = self.backend.project.page(str(msg.get("page") or ""))
        if page is None:
            raise CommandError("pagina inesistente")
        if page.protected and not self.unlocks.is_unlocked(page.id):   # già sbloccata: niente password
            if not msg.get("password"):     # verifica silenziosa del browser: non è un tentativo
                raise CommandError("password richiesta")
            message = self.unlocks.attempt(page.id, str(msg.get("password") or ""), page.password)
            self.backend.audit_event(self.session, "page_unlock", page=page.id, ok=not message,
                                     **({"reason": message} if message else {}))
            if message:
                raise CommandError(message)
        return {"ok": True, "page": page_payload(self.backend.project, page)}

    def _left(self, page_id: str) -> None:
        page = self.backend.project.page(page_id)
        if page is not None and page.protected:
            self.unlocks.left(page.id, page.lock_minutes)

    def widget(self, page: PageSpec, params: dict[str, str], widget_id: Any) -> WidgetSpec:
        spec = next((w for w in page.widgets if w.id == widget_id), None)
        if spec is None:
            raise CommandError("oggetto inesistente")
        if params:
            spec = WidgetSpec.from_dict(substitute(spec.to_dict(), params), f"pop-up {page.id}")
        if spec.hide_tag and self.backend.condition(spec.hide_tag, spec.hide_when) is True:
            raise CommandError("oggetto nascosto")
        # disattivazione con tag senza valore valido: per sicurezza vale come disattivato
        if spec.disable_tag and self.backend.condition(spec.disable_tag, spec.disable_when) is not False:
            raise CommandError("oggetto disattivato")
        return spec

    def handle(self, msg: dict[str, Any]) -> dict[str, Any]:
        action = str(msg.get("action") or "")
        if action == "popup_closed":
            closed = self.popups.pop(str(msg.get("popup") or ""), None)
            if closed and not any(pg == closed[0] for pg, _pr in self.popups.values()):
                self._left(closed[0])
            return {"ok": True}
        if action == "unlock":
            return self._unlock(msg)
        if action == "page_left":
            self._left(str(msg.get("page") or ""))
            return {"ok": True}
        if action == "lock_all":
            self.unlocks.lock_all()
            return {"ok": True}
        page, params, popup_id = self.context(msg)
        spec = self.widget(page, params, msg.get("widget"))
        if action == "navigate":     # pulsante pagina o tocco con pagina
            target = spec.props.get("page") if spec.type == "page_button" else spec.touch().get("page")
            if not target or not self._navigate(str(target)):
                raise CommandError("pagina di destinazione inesistente")
            return {"ok": True}
        if not self.session.can_write:
            raise CommandError("il tuo utente può solo visualizzare")
        if action == "macro":
            macro_id = spec.props.get("macro") if spec.type == "macro_button" else spec.touch().get("macro")
            macro = self.backend.project.macro(str(macro_id or ""))
            if macro is None:
                raise CommandError("macro inesistente")
            started = self.engine.run(macro.id, f"remoto {self.session.user} ({spec.id})", params, popup_id)
            self.backend.audit_event(self.session, "macro", macro=macro.id, widget=spec.id, page=page.id, params=params, ok=started)
            if not started:
                raise CommandError(f"la macro «{macro.name}» è già in esecuzione")
            return {"ok": True}
        if spec.type == "recipe_button":
            return self._recipe(spec, page, action, msg)
        if spec.type not in WRITE_TYPES or not spec.tag:
            raise CommandError("l'oggetto non comanda un tag")
        mode = str(spec.props.get("mode", "momentary")).lower() if spec.type == "button" else ""
        if action == "press" and mode == "momentary":
            self._write(spec, page, True)
            self._hold(spec.tag)
        elif action == "release" and mode == "momentary":
            self._release(spec.tag, spec, page)
        elif action == "click" and spec.type == "button" and mode == "toggle":
            current = self.backend.value(spec.tag)
            self._write(spec, page, not bool(current.value) if current is not None and current.is_good else True)
        elif action == "click" and spec.type == "button" and mode == "pulse":
            self._write(spec, page, True)
            name = spec.tag
            QTimer.singleShot(max(50, int(spec.props.get("pulse_ms", 500) or 500)), self,
                              lambda: self.backend.write(name, False, self.session, page=page.id, widget=spec.id, reason="fine impulso"))
        elif action == "click" and spec.type == "button" and mode == "set":
            self._write(spec, page, spec.props.get("value", True))
        elif action == "set" and spec.type == "numeric_input":
            self._write(spec, page, self._numeric(spec, msg.get("value")))
        elif action == "set" and spec.type == "text_input":
            self._write(spec, page, self._text(spec, msg.get("value")))
        elif action == "set" and spec.type in ("slider", "knob"):
            self._write(spec, page, self._potentiometer(spec, msg.get("value")))
        else:
            raise CommandError("azione non valida per l'oggetto")
        return {"ok": True}

    def _recipe(self, spec: WidgetSpec, page: PageSpec, action: str, msg: dict[str, Any]) -> dict[str, Any]:
        """Pulsante ricetta: elenco dei salvataggi, valori di uno, salvataggio, caricamento.
        L'azione (salva o carica) è quella dell'oggetto: il browser non può cambiarla."""
        recipe = self.backend.project.recipe(str(spec.props.get("recipe") or ""))
        if recipe is None:
            raise CommandError("ricetta inesistente")
        mode = "save" if str(spec.props.get("action", "load")).lower() == "save" else "load"
        store = self.backend.recipe_store
        name = str(msg.get("name") or "")
        if action == "recipe_list":
            saved = [{"name": d.name, "saved": d.saved_text} for d in store.list(recipe)]
            return {"ok": True, "saved": saved}
        if action == "recipe_read":
            try:
                data = store.load(recipe, name)
            except RecipeError as exc:
                raise CommandError(str(exc)) from None
            return {"ok": True, "name": data.name, "saved": data.saved_text,
                    "values": {k: _json_value(v) for k, v in data.values.items()}}
        if action != f"recipe_{mode}":
            raise CommandError("azione non valida per l'oggetto")
        text = self.backend.run_recipe(self.session, mode, recipe.id, name, page=page.id, widget=spec.id,
                                       overwrite=bool(msg.get("overwrite")))
        return {"ok": True, "text": text}

    def _numeric(self, spec: WidgetSpec, raw: Any) -> Any:
        tag = self.backend.registry.get(spec.tag) if spec.tag in self.backend.registry else None
        if tag is None:
            raise CommandError("tag inesistente")
        try:
            number = float(str(raw).strip().replace(",", "."))
        except (TypeError, ValueError):
            raise CommandError(f"{raw!r} non è un numero") from None
        if not math.isfinite(number):
            raise CommandError("valore non valido")
        bounds = int_range(tag.data_type) or (-1e9, 1e9)
        lo = float(spec.props["min"]) if spec.props.get("min") not in (None, "") else float(bounds[0])
        hi = float(spec.props["max"]) if spec.props.get("max") not in (None, "") else float(bounds[1])
        if not lo <= number <= hi:
            raise CommandError(f"valore fuori range [{lo:g}, {hi:g}]")
        return number

    def _text(self, spec: WidgetSpec, raw: Any) -> str:
        """Inserimento testo: stessi controlli dell'HMI (lunghezza massima, niente caratteri di controllo)."""
        from hmi.widgets.text_input import check_text

        if not isinstance(raw, str):
            raise CommandError("valore non valido: atteso un testo")
        try:
            max_length = max(0, int(spec.props.get("max_length", 0) or 0))
        except (TypeError, ValueError):
            max_length = 0
        try:
            return check_text(raw, max_length)
        except TagValueError as exc:
            raise CommandError(str(exc)) from None

    def _potentiometer(self, spec: WidgetSpec, raw: Any) -> Any:
        """Slider e manopola: entro min/max dell'oggetto (default 0..100), arrotondato al passo."""
        from hmi.widgets.slider import slider_limits, snap

        try:
            number = float(str(raw).strip().replace(",", "."))
        except (TypeError, ValueError):
            raise CommandError(f"{raw!r} non è un numero") from None
        if not math.isfinite(number):
            raise CommandError("valore non valido")
        lo, hi, _step = slider_limits(spec.props)
        if not lo <= number <= hi:
            raise CommandError(f"valore fuori range [{lo:g}, {hi:g}]")
        return snap(number, spec.props)

    def _write(self, spec: WidgetSpec, page: PageSpec, value: Any) -> None:
        self.backend.write(str(spec.tag), value, self.session, page=page.id, widget=spec.id)

    def _hold(self, name: str) -> None:
        timer = self.held.get(name)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda n=name: self._release(n, None, None, reason="rilascio forzato (tempo massimo)"))
            self.held[name] = timer
        timer.start(int(MOMENTARY_MAX_S * 1000))

    def _release(self, name: str, spec: WidgetSpec | None, page: PageSpec | None, reason: str = "rilascio") -> None:
        timer = self.held.pop(name, None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        self.backend.write(name, False, self.session, page=page.id if page else "", widget=spec.id if spec else "", reason=reason)

    def close(self) -> None:
        """Browser disconnesso: pulsanti premuti rilasciati, macro di questo client fermate."""
        for name in list(self.held):
            self._release(name, None, None, reason="rilascio alla disconnessione")
        self.engine.stop_all()
        self.engine.deleteLater()


# ---- backend ------------------------------------------------------------------------------------
def project_cameras(project: HmiProject) -> tuple[set[str], bool]:
    """Telecamere nominate dagli oggetti del progetto, e se qualcuna è un {parametro} di pop-up
    (in quel caso il nome si conosce solo all'apertura: si ammettono tutte quelle configurate)."""
    names: set[str] = set()
    any_param = False
    for widget in project.all_widgets():
        if widget.type == "camera" and widget.props.get("camera"):
            name = str(widget.props["camera"]).strip()
            if "{" in name:
                any_param = True
            else:
                names.add(name)
    return names, any_param


class Backend(QObject):
    """Progetto, valori e allarmi condivisi da tutti i client; invia i valori cambiati ogni FLUSH_MS."""

    def __init__(self, bus: TagBus, registry: TagRegistry, project_path: Path, audit: AuditLog,
                 broadcast: Callable[[dict[str, Any]], None] | None = None, parent: QObject | None = None,
                 subscribe: Callable[[set[str]], None] | None = None) -> None:
        """`subscribe(nomi)` iscrive alla sorgente i tag di un progetto ricaricato."""
        super().__init__(parent)
        self.subscribe = subscribe
        self.recipes_allowed = True   # dalla licenza (impostato da run)
        self.bus = bus
        self.registry = registry
        self.project_path = Path(project_path)
        self.project = HmiProject.load(self.project_path)
        self._mtime = self.project_path.stat().st_mtime
        self.audit = audit
        self.broadcast = broadcast or (lambda _msg: None)
        self.payload = project_payload(self.project, registry)
        self.files = project_files(self.project)
        self.cameras = project_cameras(self.project)
        self.alarms = AlarmEngine(registry.alarm_tags())
        self.clients: list[RemoteClient] = []
        self._pending: dict[str, TagValue] = {}
        self._alarms_changed = False
        self._last_writer: dict[str, tuple[RemoteClient | None, float]] = {}
        bus.tag_updated.connect(self._on_value)
        bus.write_failed.connect(self._on_write_failed)
        self._flush_timer = QTimer(self)
        self._flush_timer.timeout.connect(self.flush)
        self._flush_timer.start(FLUSH_MS)
        self._project_timer = QTimer(self)
        self._project_timer.timeout.connect(self.check_project)
        self._project_timer.start(PROJECT_CHECK_MS)

    def camera_allowed(self, name: str) -> bool:
        names, any_param = self.cameras
        return name in names or any_param

    def tag_names(self) -> set[str]:
        return self.project.tag_names() | {t.name for t in self.registry.alarm_tags()}

    # ---- valori ----
    def value(self, name: str | None) -> TagValue | None:
        return self.bus.last_value(name) if name else None

    def condition(self, name: str | None, when: bool) -> bool | None:
        """Esito di una condizione di visibilità; None se il tag non ha un valore valido."""
        value = self.value(name)
        if value is None or not value.is_good or value.value is None:
            return None
        return bool(value.value) == bool(when)

    def snapshot(self) -> dict[str, list[Any]]:
        return {name: tag_value_json(v) for name in self.tag_names() if (v := self.bus.last_value(name)) is not None}

    def alarm_list(self) -> list[dict[str, Any]]:
        return [{"key": a.key, "tag": a.tag, "kind": a.kind, "text": a.text, "condition": a.condition, "active": a.active,
                 "acked": a.acked, "raised_at": a.raised_at.isoformat() if a.raised_at else None, "value": _json_value(a.value)}
                for a in self.alarms.visible()]

    def history(self, names: list[str], seconds: float) -> dict[str, list[list[float]]]:
        """Valori ricevuti dall'avvio del servizio negli ultimi `seconds` (solo tag del progetto)."""
        allowed = self.tag_names()
        since = time.time() - max(1.0, min(float(seconds), 7 * 86400))
        result: dict[str, list[list[float]]] = {}
        for name in names[:16]:
            if name not in allowed:
                continue
            points = []
            for v in self.bus.recent(name):
                ts = v.timestamp.timestamp() if v.timestamp else None
                if ts is None or ts < since or not v.is_good:
                    continue
                number = float(v.value) if isinstance(v.value, (int, float)) else None
                if number is not None and math.isfinite(number):
                    points.append([ts, number])
            result[name] = points[-5000:]
        return result

    def _on_value(self, value: TagValue) -> None:
        self._pending[value.name] = value
        if self.alarms.update(value):
            self._alarms_changed = True

    def flush(self) -> None:
        if self._pending:
            pending, self._pending = self._pending, {}
            self.broadcast({"type": "values", "values": {n: tag_value_json(v) for n, v in pending.items()}})
        if self._alarms_changed:
            self._alarms_changed = False
            self.broadcast({"type": "alarms", "alarms": self.alarm_list()})

    # ---- scritture ----
    def write(self, name: str, raw: Any, session: Session, *, page: str = "", widget: str = "", reason: str = "") -> None:
        if name not in self.registry:
            raise CommandError(f"tag {name!r} non presente nella tabella tag")
        tag = self.registry.get(name)
        if not tag.writable:
            raise CommandError(f"il tag {name} non è scrivibile")
        try:
            value = coerce_value(tag.data_type, raw)
        except TagValueError as exc:
            raise CommandError(f"{name}: {exc}") from None
        client = next((c for c in self.clients if c.session is session), None)
        self._last_writer[name] = (client, time.monotonic())
        self.audit_event(session, "write", tag=name, value=value, page=page, widget=widget, reason=reason)
        logger.info("Remoto {}@{}: {} = {!r}{}", session.user, session.ip, name, value, f" ({reason})" if reason else "")
        self.bus.write(name, value)

    # ---- ricette ----
    @property
    def recipe_store(self) -> RecipeStore:
        return RecipeStore.for_project(self.project_path)

    def run_recipe(self, session: Session, action: str, recipe_id: str, name: str, *, page: str = "",
                   widget: str = "", reason: str = "", overwrite: bool = True) -> str:
        """Salva o carica una ricetta per conto di un utente remoto; restituisce il messaggio da
        mostrare. CommandError se non si può fare (il salvataggio non sovrascrive senza `overwrite`)."""
        if not session.can_write:
            raise CommandError("il tuo utente può solo visualizzare")
        if not self.recipes_allowed:
            raise CommandError("ricette non incluse nella licenza")
        recipe = self.project.recipe(recipe_id)
        if recipe is None:
            raise CommandError(f"ricetta {recipe_id!r} inesistente")
        store = self.recipe_store
        try:
            name = clean_name(name)
            if action == "save":
                values, missing = collect_values(recipe, self.value)
                if not values:
                    raise CommandError(f"ricetta «{recipe.name}»: nessun tag ha un valore valido da salvare")
                if not overwrite and store.exists(recipe, name):
                    raise CommandError(f"«{name}» esiste già")
                data = store.save(recipe, name, values)
            elif action == "load":
                data = store.load(recipe, name)
            else:
                raise CommandError(f"azione {action!r} sconosciuta")
        except RecipeError as exc:
            raise CommandError(str(exc)) from None
        if action == "save":
            self.audit_event(session, "recipe_save", recipe=recipe.id, name=data.name, page=page, widget=widget,
                             values=len(values))
            logger.info("Remoto {}@{}: ricetta {} salvata come «{}» ({} valori)", session.user, session.ip,
                        recipe.id, data.name, len(values))
            text = f"Ricetta «{data.name}» salvata ({len(values)} valori)"
            return text + (f" — senza valore valido: {', '.join(missing)}" if missing else "")
        writes, problems = prepare_writes(recipe, data, self.registry)
        why = f"ricetta {recipe.id} «{data.name}»" + (f" ({reason})" if reason else "")
        written = 0
        for tag, value in writes:
            try:
                self.write(tag, value, session, page=page, widget=widget, reason=why)
                written += 1
            except CommandError as exc:
                problems.append(str(exc))
        self.audit_event(session, "recipe_load", ok=written > 0, recipe=recipe.id, name=data.name, page=page,
                         widget=widget, written=written, problems=len(problems))
        if not written:
            raise CommandError(f"ricetta «{data.name}»: nessun valore scritto" + ("\n" + "\n".join(problems) if problems else ""))
        text = f"Ricetta «{data.name}» caricata: {written} valori scritti"
        return text + (f"; non scritti: {'; '.join(problems)}" if problems else "")

    def _on_write_failed(self, name: str, message: str) -> None:
        client, when = self._last_writer.get(name, (None, 0.0))
        if client is not None and time.monotonic() - when < 15 and client in self.clients:
            client.send({"type": "message", "text": f"Scrittura di {name} non riuscita: {message}", "error": True})
            self.audit_event(client.session, "write_failed", tag=name, error=message, ok=False)

    def audit_event(self, session: Session, event: str, ok: bool = True, **details: Any) -> None:
        self.audit.write(event, user=session.user, ip=session.ip, ok=ok, **{k: _json_value(v) if not isinstance(v, dict) else v for k, v in details.items()})

    # ---- client ----
    def attach(self, session: Session, send: Callable[[dict[str, Any]], None]) -> RemoteClient:
        client = RemoteClient(self, session, send)
        self.clients.append(client)
        return client

    def detach(self, client: RemoteClient) -> None:
        if client in self.clients:
            self.clients.remove(client)
        client.close()
        client.deleteLater()

    def init_message(self, client: RemoteClient) -> dict[str, Any]:
        return {"type": "init", "user": client.session.user, "role": client.session.role, "project": self.payload,
                "values": self.snapshot(), "alarms": self.alarm_list()}

    def check_project(self) -> bool:
        """Progetto cambiato sul disco (salvato dall'HMI): si ricarica e i browser si aggiornano."""
        try:
            mtime = self.project_path.stat().st_mtime
            if mtime == self._mtime:
                return False
            self._mtime = mtime
            project = HmiProject.load(self.project_path)
        except Exception as exc:
            logger.warning("Progetto HMI non ricaricato: {}", exc)
            return False
        self.project = project
        self.payload = project_payload(project, self.registry)
        self.files = project_files(project)
        self.cameras = project_cameras(project)
        if self.subscribe is not None:
            self.subscribe(self.tag_names())
        for client in self.clients:
            client.engine.set_project(project)
            client.engine.active = False
            client._close_popup(None)
            client.send(self.init_message(client))
        logger.info("Progetto HMI ricaricato per l'accesso remoto ({} client)", len(self.clients))
        return True
