"""Servizio HTTPS dell'accesso remoto (aiohttp) e avvio del processo.

Thread:
- principale: Qt (QCoreApplication) con TagBus, Backend, macro e timer;
- «tag-source»: la sorgente dei tag (SourceBridge), come nell'HMI;
- «remote-web»: aiohttp con il proprio loop asyncio (HTTPS, WebSocket).
Il web chiede al thread Qt con `QtInvoker.run(funzione)`; il thread Qt manda ai browser con
`RemoteServer.broadcast` / `ClientConn.send`, che passano dal loop del web.

Sicurezza (vedi anche security.py):
- solo HTTPS (TLS 1.2+); HSTS, CSP restrittiva senza script inline, niente frame, no-referrer;
- reti ammesse (`remote.allow`), fuori elenco 403 prima di qualunque altra cosa;
- login con password + codice TOTP in un'unica richiesta, risposta sempre generica e ritardata
  in caso di errore; blocco dopo troppi tentativi per utente e per IP;
- cookie di sessione `__Host-` Secure, HttpOnly, SameSite=Strict; token anti-CSRF nell'intestazione
  delle richieste POST e nel primo messaggio del WebSocket; controllo dell'Origin;
- sessioni chiuse per inattività, durata massima, logout, cambio di password/ruolo/TOTP o utente
  disattivato (controllato ogni pochi secondi anche sulle connessioni aperte);
- comandi limitati in frequenza, verificati dal backend (ruolo, oggetto, tag, valore) e registrati.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from aiohttp import WSMsgType, web
from loguru import logger
from PySide6.QtCore import QObject, Signal

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError

from .config import RemoteConfig
from .security import AuditLog, LoginThrottle, RemoteUser, Session, SessionStore, UserStore, _DUMMY_HASH, totp_match, verify_password

COOKIE = "__Host-scada_session"
STATIC = Path(__file__).parent / "static"
REMOTE_LOG_BYTES = 1024 * 1024      # di un file di log si leggono al massimo gli ultimi 1 MB…
REMOTE_LOG_LINES = 3000             # …e se ne inviano al massimo tante righe
REMOTE_RECORDS_MAX = 20000
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
       "font-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")
CAMERA_MIN_INTERVAL_S = 0.5       # telecamere: al browser al massimo 2 immagini al secondo
FAIL_DELAY_S = 1.0                 # ritardo delle risposte di login fallite
MAX_SESSIONS_PER_USER = 5
COMMANDS_PER_SECOND = 20
SESSION_CHECK_S = 5.0
SEND_QUEUE_MAX = 500
IMAGE_TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}


def credential_fingerprint(user: RemoteUser) -> str:
    """Cambia se cambiano password, TOTP, ruolo o stato: le sessioni aperte si chiudono."""
    return hashlib.sha256(f"{user.role}|{user.password_hash}|{user.totp_secret}|{user.enabled}".encode()).hexdigest()


class QtInvoker(QObject):
    """Esegue funzioni nel thread Qt e ne restituisce il risultato a un loop asyncio."""

    _call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._call.connect(self._run)

    def _run(self, item: tuple[Callable[[], Any], asyncio.Future[Any], asyncio.AbstractEventLoop]) -> None:
        func, future, loop = item
        try:
            result = func()
        except BaseException as exc:  # noqa: BLE001 - riportata al chiamante
            loop.call_soon_threadsafe(self._settle, future, None, exc)   # `exc` sparisce a fine blocco
        else:
            loop.call_soon_threadsafe(self._settle, future, result, None)

    @staticmethod
    def _settle(future: asyncio.Future[Any], result: Any, error: BaseException | None) -> None:
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    async def run(self, func: Callable[[], Any]) -> Any:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._call.emit((func, future, loop))
        return await future


class ClientConn:
    """Un WebSocket aperto: coda di invio (dal thread Qt) e limite dei comandi."""

    def __init__(self, server: "RemoteServer", ws: web.WebSocketResponse, session: Session, token: str) -> None:
        self.server = server
        self.ws = ws
        self.session = session
        self.token = token
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.client: Any = None              # RemoteClient (thread Qt)
        self.closing = ""
        self._window: list[float] = []

    def send(self, msg: dict[str, Any]) -> None:
        """Thread-safe: accoda il messaggio nel loop del web."""
        self.server.loop.call_soon_threadsafe(self._enqueue, msg)

    def _enqueue(self, msg: dict[str, Any] | None) -> None:
        if self.queue.qsize() > SEND_QUEUE_MAX:   # browser troppo lento: si chiude
            self.closing = self.closing or "connessione troppo lenta"
            return
        self.queue.put_nowait(msg)

    def allow_command(self) -> bool:
        now = time.monotonic()
        self._window = [t for t in self._window if now - t < 1.0] + [now]
        return len(self._window) <= COMMANDS_PER_SECOND


class RemoteServer:
    def __init__(self, remote: RemoteConfig, users: UserStore, audit: AuditLog, ssl_context: Any,
                 invoker: QtInvoker, history: Any = None, log_dir: Path | None = None, cameras: Any = None) -> None:
        """`log_dir`: cartella dei log consultabile dal «Pulsante log / storico» (solo operatori).
        `cameras`: CameraHub delle telecamere (oggetto «Telecamera»)."""
        self.remote = remote
        self.cameras = cameras
        self.log_dir = Path(log_dir) if log_dir is not None else None
        self.users = users
        self.audit = audit
        self.ssl_context = ssl_context
        self.invoker = invoker
        self.history_provider = history
        self.sessions = SessionStore(remote.idle_minutes, remote.max_session_hours)
        self.throttle = LoginThrottle(remote.lockout_attempts, remote.lockout_minutes)
        self.backend: Any = None
        self.conns: set[ClientConn] = set()
        self.loop = asyncio.new_event_loop()
        self.started_at = time.time()
        self._thread = threading.Thread(target=self._serve, name="remote-web", daemon=True)
        self._runner: web.AppRunner | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._denied_logged: dict[str, float] = {}

    # ---- thread del web ----
    def start(self, backend: Any) -> None:
        self.backend = backend
        self._thread.start()
        self._ready.wait(15)
        if self._error is not None:
            raise self._error

    def _serve(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._startup())
        except BaseException as exc:  # noqa: BLE001 - riportata a start()
            self._error = exc
            self._ready.set()
            return
        self._ready.set()
        self.loop.run_forever()

    async def _startup(self) -> None:
        app = self.make_app()
        self._runner = web.AppRunner(app, access_log=None, handle_signals=False)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.remote.host, self.remote.port, ssl_context=self.ssl_context)
        await site.start()
        logger.success("Accesso remoto in ascolto su https://{}:{}", self.remote.host, self.remote.port)

    def stop(self) -> None:
        if not self._thread.is_alive():
            return

        async def shutdown() -> None:
            for conn in list(self.conns):
                await conn.ws.close(code=1001, message=b"servizio arrestato")
            if self._runner is not None:
                await self._runner.cleanup()

        # Chiamato dal thread Qt: mentre si aspetta il web, gli eventi Qt devono girare, perché la
        # chiusura dei WebSocket stacca i client dal backend nel thread Qt.
        from PySide6.QtCore import QCoreApplication

        future = asyncio.run_coroutine_threadsafe(shutdown(), self.loop)
        deadline = time.monotonic() + 10
        while not future.done() and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
        try:
            future.result(0)
        except Exception as exc:
            logger.warning("Arresto del servizio remoto non pulito: {!r}", exc)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(5)

    def broadcast(self, msg: dict[str, Any]) -> None:
        """Dal thread Qt: a tutti i browser collegati."""
        def deliver() -> None:
            for conn in list(self.conns):
                conn._enqueue(msg)
        self.loop.call_soon_threadsafe(deliver)

    # ---- applicazione ----
    def make_app(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=64 * 1024)
        app.on_response_prepare.append(self._headers)
        app.router.add_get("/", self.index)
        app.router.add_get("/manifest.webmanifest", self.manifest)
        app.router.add_get("/sw.js", self.service_worker)
        app.router.add_static("/static/", STATIC, show_index=False, follow_symlinks=False)
        app.router.add_post("/api/login", self.login)
        app.router.add_post("/api/logout", self.logout)
        app.router.add_get("/api/session", self.session_info)
        app.router.add_get("/api/file", self.project_file)
        app.router.add_get("/api/history", self.history)
        app.router.add_get("/api/camera", self.camera)
        app.router.add_get("/api/logs", self.log_files)
        app.router.add_get("/api/log", self.log_file)
        app.router.add_get("/api/records", self.records)
        app.router.add_get("/ws", self.websocket)
        return app

    def client_ip(self, request: web.Request) -> str:
        ip = request.remote or ""
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded and self.remote.is_trusted_proxy(ip):
            ip = forwarded.split(",")[-1].strip()
        return ip

    @web.middleware
    async def guard(self, request: web.Request, handler: Callable[[web.Request], Any]) -> web.StreamResponse:
        ip = self.client_ip(request)
        if not self.remote.ip_allowed(ip):
            now = time.monotonic()
            if now - self._denied_logged.get(ip, 0) > 60:   # al massimo una riga al minuto per IP
                self._denied_logged[ip] = now
                self.audit.write("ip_denied", ip=ip, ok=False, path=request.path)
                logger.warning("Accesso remoto rifiutato da {} (rete non ammessa)", ip)
            raise web.HTTPForbidden(text="Accesso non consentito da questa rete")
        return await handler(request)

    async def _headers(self, request: web.Request, response: web.StreamResponse) -> None:
        headers = response.headers
        headers["Server"] = "scada-lite"
        headers["Strict-Transport-Security"] = "max-age=31536000"
        headers["X-Content-Type-Options"] = "nosniff"
        headers["X-Frame-Options"] = "DENY"
        headers["Referrer-Policy"] = "no-referrer"
        headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        headers["Cross-Origin-Opener-Policy"] = "same-origin"
        headers["Cross-Origin-Resource-Policy"] = "same-origin"
        headers.setdefault("Content-Security-Policy", CSP)
        if request.path.startswith("/api/") or request.path in ("/", "/sw.js"):
            headers["Cache-Control"] = "no-store"

    def _origin_ok(self, request: web.Request) -> bool:
        origin = request.headers.get("Origin")
        return origin is not None and origin == f"https://{request.host}"

    def _session(self, request: web.Request, *, touch: bool = True) -> tuple[str, Session] | None:
        token = request.cookies.get(COOKIE)
        session = self.sessions.get(token, touch=touch)
        if session is None or token is None:
            return None
        user = self.users.get(session.user)
        if user is None or not user.enabled or credential_fingerprint(user) != session.data.get("cred"):
            self.sessions.revoke(token)
            return None
        return token, session

    def _require(self, request: web.Request, *, csrf: bool = False, touch: bool = True) -> tuple[str, Session]:
        found = self._session(request, touch=touch)
        if found is None:
            raise web.HTTPUnauthorized(text="sessione scaduta")
        if csrf and (not self._origin_ok(request) or request.headers.get("X-CSRF-Token") != found[1].csrf):
            raise web.HTTPForbidden(text="richiesta non valida")
        return found

    # ---- pagine statiche ----
    async def index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC / "index.html")

    async def manifest(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC / "manifest.webmanifest", headers={"Content-Type": "application/manifest+json"})

    async def service_worker(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC / "sw.js", headers={"Content-Type": "text/javascript"})

    # ---- autenticazione ----
    async def login(self, request: web.Request) -> web.StreamResponse:
        ip = self.client_ip(request)
        if not self._origin_ok(request):
            raise web.HTTPForbidden(text="richiesta non valida")
        try:
            data = await request.json()
            name = str(data.get("user") or "").strip()[:64]
            password = str(data.get("password") or "")[:256]
            code = str(data.get("code") or "")[:16]
        except (ValueError, AttributeError):
            raise web.HTTPBadRequest(text="richiesta non valida") from None
        locked = self.throttle.locked_for(name, ip)
        if locked:
            self.audit.write("login_locked", user=name, ip=ip, ok=False)
            return web.json_response({"error": f"Troppi tentativi: riprova tra {int(locked // 60) + 1} minuti"}, status=429)
        user = self.users.get(name)
        loop = asyncio.get_running_loop()
        # scrypt fuori dal loop; con utente inesistente lo stesso lavoro (tempi indistinguibili)
        password_ok = await loop.run_in_executor(None, verify_password, password, user.password_hash if user else _DUMMY_HASH)
        step = totp_match(user.totp_secret, code) if user and password_ok else None
        reason = ("utente inesistente" if user is None else "password errata" if not password_ok
                  else "codice TOTP errato" if step is None else "utente disattivato" if not user.enabled
                  else "codice TOTP già usato" if not self.sessions.use_totp_step(user.name, step) else "")
        if reason:
            just_locked = self.throttle.failure(name, ip)
            self.audit.write("login_failed", user=name, ip=ip, ok=False, reason=reason)
            if just_locked:
                self.audit.write("lockout", user=name, ip=ip, ok=False)
                logger.warning("Accesso remoto: troppi tentativi falliti per {} da {}: bloccato", name, ip)
            await asyncio.sleep(FAIL_DELAY_S)
            return web.json_response({"error": "Credenziali non valide"}, status=401)
        assert user is not None
        self.throttle.success(name, ip)
        mine = sorted((s for s in self.sessions.active() if s.user == user.name), key=lambda s: s.last_seen)
        for old in mine[: max(0, len(mine) - MAX_SESSIONS_PER_USER + 1)]:
            self.sessions.revoke_hash(old.token_hash)
        token, session = self.sessions.create(user, ip, step)
        session.data["cred"] = credential_fingerprint(user)
        self.audit.write("login", user=user.name, ip=ip, role=user.role, agent=request.headers.get("User-Agent", "")[:200])
        logger.info("Accesso remoto: {} ({}) da {}", user.name, user.role, ip)
        response = web.json_response(self._session_json(session))
        response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="Strict", path="/")
        return response

    def _session_json(self, session: Session) -> dict[str, Any]:
        return {"user": session.user, "role": session.role, "csrf": session.csrf, "idle_minutes": self.remote.idle_minutes}

    async def logout(self, request: web.Request) -> web.StreamResponse:
        token, session = self._require(request, csrf=True)
        self.sessions.revoke(token)
        self.audit.write("logout", user=session.user, ip=self.client_ip(request))
        for conn in [c for c in self.conns if c.token == token]:
            conn.closing = "uscita"
            conn._enqueue(None)
        response = web.json_response({"ok": True})
        response.del_cookie(COOKIE, path="/")
        return response

    async def session_info(self, request: web.Request) -> web.StreamResponse:
        found = self._session(request)
        if found is None:
            return web.json_response({"error": "non autenticato"}, status=401)
        return web.json_response(self._session_json(found[1]))

    # ---- dati ----
    async def project_file(self, request: web.Request) -> web.StreamResponse:
        self._require(request)
        name = request.query.get("f", "")
        backend = self.backend
        if name not in backend.files:
            raise web.HTTPNotFound()
        base = backend.project_path.parent.resolve()
        path = (base / name).resolve()
        if not path.is_relative_to(base) or path.suffix.lower() not in IMAGE_TYPES or not path.is_file():
            raise web.HTTPNotFound()
        headers = {"Content-Type": IMAGE_TYPES[path.suffix.lower()], "Cache-Control": "private, max-age=300"}
        if path.suffix.lower() == ".svg":    # un SVG aperto da solo non esegue script
            headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        return web.FileResponse(path, headers=headers)

    async def camera(self, request: web.Request) -> web.StreamResponse:
        """Ultima immagine di una telecamera usata dal progetto. Il browser la richiede di nuovo
        dopo X-Camera-Interval secondi; indirizzo e credenziali della telecamera restano qui."""
        self._require(request, touch=False)   # il ricaricamento automatico non conta come attività
        name = request.query.get("name", "")[:64]
        hub = self.cameras
        feed = hub.get(name) if hub is not None and self.backend.camera_allowed(name) else None
        if feed is None:
            raise web.HTTPNotFound(text="telecamera non configurata")
        feed.touch()
        frame = feed.latest()
        deadline = time.monotonic() + feed.spec.timeout_s + 1
        while frame is None and not feed.error and time.monotonic() < deadline:
            await asyncio.sleep(0.1)    # prima richiesta: il thread della telecamera sta partendo
            frame = feed.latest()
        interval = f"{max(CAMERA_MIN_INTERVAL_S, feed.spec.interval_s):g}"
        if frame is None:
            return web.json_response({"error": feed.error or "nessuna immagine"}, status=503,
                                     headers={"X-Camera-Interval": interval})
        stale = time.time() - frame.stamp > feed.stale_after()
        headers = {"Content-Type": frame.content_type, "X-Camera-Interval": interval,
                   "X-Camera-Stamp": f"{frame.stamp:.3f}", "X-Camera-Stale": "1" if stale else "0"}
        if stale and feed.error:
            headers["X-Camera-Error"] = quote(feed.error[:200])
        if frame.content_type == "image/svg+xml":
            headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        return web.Response(body=frame.data, headers=headers)

    async def history(self, request: web.Request) -> web.StreamResponse:
        self._require(request)
        names = [n for n in request.query.get("tags", "").split(",") if n][:16]
        try:
            seconds = max(10.0, min(float(request.query.get("seconds", "600")), 31 * 86400))
        except ValueError:
            raise web.HTTPBadRequest() from None
        backend = self.backend
        recent = await self.invoker.run(lambda: backend.history(names, seconds))
        provider = self.history_provider
        if provider is not None and time.time() - seconds < self.started_at:
            loop = asyncio.get_running_loop()
            end = datetime.now(timezone.utc)
            start = end - timedelta(seconds=seconds)
            for name in list(recent):
                try:
                    stored = await loop.run_in_executor(None, provider.query, name, start, end, 1000)
                except Exception as exc:
                    logger.debug("Storico remoto di {} non disponibile: {}", name, exc)
                    continue
                first = recent[name][0][0] if recent[name] else float("inf")
                recent[name] = [[t, v] for t, v in stored if t < first] + recent[name]
        return web.json_response({"history": recent})

    # ---- log e storico (Pulsante log / storico) ----
    def _require_operator(self, request: web.Request) -> Session:
        session = self._require(request)[1]
        if not session.can_write:
            raise web.HTTPForbidden(text="i file di log sono riservati agli operatori")
        return session

    async def log_files(self, request: web.Request) -> web.StreamResponse:
        """Elenco dei file di log (solo nomi: niente percorsi del server)."""
        from scada_core.log_paths import list_log_files

        self._require_operator(request)
        if self.log_dir is None:
            return web.json_response({"files": [], "error": "cartella dei log non configurata"})
        loop = asyncio.get_running_loop()
        files = await loop.run_in_executor(None, list_log_files, self.log_dir)
        result = []
        for path in files:
            try:
                stat = path.stat()
            except OSError:
                continue
            result.append({"name": path.name, "size": stat.st_size, "mtime": stat.st_mtime})
        return web.json_response({"files": result})

    async def log_file(self, request: web.Request) -> web.StreamResponse:
        """Ultima parte di un file di log, filtrata per livello e testo (al massimo REMOTE_LOG_LINES righe)."""
        from scada_core.log_paths import filter_lines, list_log_files, read_tail

        session = self._require_operator(request)
        name = request.query.get("f", "")
        level = request.query.get("level", "")[:10]
        text = request.query.get("text", "")[:200]
        if self.log_dir is None:
            raise web.HTTPNotFound()
        loop = asyncio.get_running_loop()

        def read() -> dict[str, Any] | None:
            path = next((p for p in list_log_files(self.log_dir) if p.name == name), None)   # solo nomi elencati
            if path is None:
                return None
            content, truncated = read_tail(path, REMOTE_LOG_BYTES)
            lines = filter_lines(content.splitlines(), level, text)
            cut = len(lines) > REMOTE_LOG_LINES
            return {"name": path.name, "lines": lines[-REMOTE_LOG_LINES:], "truncated": truncated or cut,
                    "size": path.stat().st_size}

        try:
            result = await loop.run_in_executor(None, read)
        except OSError as exc:
            return web.json_response({"error": f"file non leggibile: {exc.strerror or exc}"}, status=500)
        if result is None:
            raise web.HTTPNotFound()
        if request.query.get("poll") != "1":           # gli aggiornamenti automatici non riempiono il registro
            self.audit.write("log_view", user=session.user, ip=self.client_ip(request), file=result["name"])
        return web.json_response(result)

    async def records(self, request: web.Request) -> web.StreamResponse:
        """Record dello storico (tabella tag_log): un tag o tutti, ultime N ore o intervallo."""
        _token, session = self._require(request)
        provider = self.history_provider
        if provider is None:
            return web.json_response({"records": [], "error": "storico non disponibile: database non configurato o disattivato"})
        query = request.query
        tag = query.get("tag", "").strip()
        registry = self.backend.registry
        if tag and tag not in registry:
            return web.json_response({"records": [], "error": f"tag {tag!r} inesistente"})
        try:
            limit = max(1, min(int(query.get("limit", "2000")), REMOTE_RECORDS_MAX))
            if query.get("start") and query.get("end"):
                start = datetime.fromtimestamp(float(query["start"]), timezone.utc)
                end = datetime.fromtimestamp(float(query["end"]), timezone.utc)
            else:
                hours = max(0.01, min(float(query.get("hours", "24")), 24 * 366))
                end = datetime.now(timezone.utc)
                start = end - timedelta(hours=hours)
        except (ValueError, OverflowError, OSError):
            raise web.HTTPBadRequest(text="parametri non validi") from None
        if end <= start:
            return web.json_response({"records": [], "error": "la fine deve essere dopo l'inizio"})
        loop = asyncio.get_running_loop()
        try:
            rows = await loop.run_in_executor(None, provider.records, [tag] if tag else [], start, end, limit)
        except Exception as exc:  # noqa: BLE001 - HistoryError o database
            return web.json_response({"records": [], "error": str(exc)})
        self.audit.write("history_query", user=session.user, ip=self.client_ip(request), tag=tag or "*",
                         start=start.isoformat(timespec="seconds"), end=end.isoformat(timespec="seconds"), rows=len(rows))
        records = [[t, n, v if v is None or math.isfinite(v) else None, x, q] for t, n, v, x, q in rows]
        return web.json_response({"records": records, "limit": limit})

    # ---- WebSocket ----
    async def websocket(self, request: web.Request) -> web.StreamResponse:
        if not self._origin_ok(request):
            raise web.HTTPForbidden(text="origine non valida")
        token, session = self._require(request)
        ip = self.client_ip(request)
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=64 * 1024)
        await ws.prepare(request)
        try:
            hello = await ws.receive_json(timeout=10)
        except (asyncio.TimeoutError, ValueError, TypeError):
            await ws.close(code=4400, message=b"saluto mancante")
            return ws
        if not isinstance(hello, dict) or hello.get("type") != "hello" or hello.get("csrf") != session.csrf:
            await ws.close(code=4403, message=b"token non valido")
            return ws
        conn = ClientConn(self, ws, session, token)
        backend = self.backend
        conn.client = await self.invoker.run(lambda: backend.attach(session, conn.send))
        self.conns.add(conn)
        self.audit.write("connect", user=session.user, ip=ip)
        writer = asyncio.create_task(self._writer(conn))
        watcher = asyncio.create_task(self._watch(conn))
        try:
            conn.send(await self.invoker.run(lambda: backend.init_message(conn.client)))
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    if message.type == WSMsgType.ERROR:
                        break
                    continue
                await self._on_message(conn, message.data)
                if conn.closing:
                    break
        finally:
            self.conns.discard(conn)
            writer.cancel()
            watcher.cancel()
            client = conn.client
            await self.invoker.run(lambda: backend.detach(client))
            self.audit.write("disconnect", user=session.user, ip=ip, reason=conn.closing or "chiusura del browser")
            if not ws.closed:
                await ws.close(code=4401 if conn.closing else 1000, message=(conn.closing or "chiuso").encode()[:120])
        return ws

    async def _writer(self, conn: ClientConn) -> None:
        while True:
            msg = await conn.queue.get()
            if msg is None or conn.closing:
                if conn.closing:
                    try:
                        await conn.ws.send_json({"type": "logout", "reason": conn.closing})
                    except Exception:
                        pass
                await conn.ws.close(code=4401, message=(conn.closing or "chiuso").encode()[:120])
                return
            if msg.get("type") in ("init", "values"):
                # ora del server: il browser disegna i trend rispetto a questa, non al proprio orologio
                msg = {**msg, "now": round(time.time(), 3)}
            await conn.ws.send_str(json.dumps(msg, ensure_ascii=False, default=str))

    async def _watch(self, conn: ClientConn) -> None:
        """Sessione ancora valida? (inattività, durata, utente cambiato o disattivato)"""
        while True:
            await asyncio.sleep(SESSION_CHECK_S)
            session = self.sessions.get(conn.token, touch=False)
            user = self.users.get(conn.session.user)
            reason = ""
            if session is None:
                reason = "sessione scaduta per inattività"
            elif user is None or not user.enabled:
                reason = "utente disattivato"
            elif credential_fingerprint(user) != session.data.get("cred"):
                reason = "credenziali o ruolo cambiati: accedi di nuovo"
            if reason:
                self.sessions.revoke(conn.token)
                conn.closing = reason
                conn._enqueue(None)
                return

    async def _on_message(self, conn: ClientConn, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "activity":
            self.sessions.get(conn.token)            # l'utente sta usando la pagina
            return
        if kind != "command":
            return
        request_id = msg.get("id")
        if not conn.allow_command():
            conn.send({"type": "result", "id": request_id, "ok": False, "error": "troppi comandi in poco tempo"})
            return
        if self.sessions.get(conn.token) is None:
            conn.closing = "sessione scaduta per inattività"
            conn._enqueue(None)
            return
        client = conn.client
        try:
            result = await self.invoker.run(lambda: client.handle(msg))
            conn.send({"type": "result", "id": request_id, **result})
        except Exception as exc:
            from .backend import CommandError

            if isinstance(exc, CommandError):
                text = str(exc)
                self.audit.write("command_refused", user=conn.session.user, ip=conn.session.ip, ok=False,
                                 action=str(msg.get("action"))[:20], widget=str(msg.get("widget"))[:64], reason=text)
            else:
                logger.exception("Comando remoto non eseguito")
                text = "errore interno"
            conn.send({"type": "result", "id": request_id, "ok": False, "error": text})


# ---- avvio del processo ---------------------------------------------------------------------------
def run(config: ConfigFile, remote: RemoteConfig, source: str | None = None) -> int:
    from PySide6.QtCore import QCoreApplication, QTimer

    from hmi.runtime import HmiRuntime
    from hmi.tag_bus import TagBus
    from scada_core.logging_setup import setup_logging

    from .__main__ import ensure_certificate
    from .backend import Backend
    from .control import clear_pid, stop_requested, write_pid
    from .tls import expires, fingerprint, server_context

    setup_logging(config.section("logging"), base_dir=config.base_dir, component="remote")
    if not remote.enabled:
        logger.error("Accesso remoto disattivato: in plant.yaml impostare remote.enabled: true")
        return 2
    users = UserStore(remote.users_file)
    if not users.all():
        logger.error("Nessun utente remoto: crearne uno con  python -m web_remote utenti aggiungi NOME --ruolo operatore")
        return 2
    app = QCoreApplication([])
    bus = TagBus()
    try:
        cert, key = ensure_certificate(remote)
        context = server_context(cert, key)
        project_path = config.resolve(config.section("hmi").get("project"))
        if project_path is None:
            raise ConfigError("nessun progetto HMI (chiave hmi.project)")
        runtime = HmiRuntime(config, bus, source)
    except (ConfigError, OSError) as exc:
        logger.error("Accesso remoto non avviato: {}", exc)
        return 2
    logger.info("{}", runtime.license.summary())
    if not runtime.license.allows("remoto"):
        logger.error("Accesso remoto non incluso nella licenza {}", runtime.license.license.serial)
        return 3
    logger.info("Certificato {} (SHA-256 {}), scade il {:%d/%m/%Y}", cert, fingerprint(cert), expires(cert))
    if not remote.allow:
        logger.warning("Accesso remoto aperto a qualunque rete: limitare con remote.allow")
    try:
        from hmi.__main__ import build_history

        bus.history = build_history(config) if runtime.license.allows("storico") else None
    except Exception as exc:
        logger.info("Storico MariaDB non disponibile per l'accesso remoto: {}", exc)
    audit = AuditLog(remote.audit_file)
    from scada_core.log_paths import log_dir

    from scada_core.cameras import CameraHub, cameras_path, load_cameras

    try:
        cameras = CameraHub(load_cameras(config))
    except ConfigError as exc:
        logger.error("Telecamere non caricate: {}", exc)
        cameras = CameraHub()
    server = RemoteServer(remote, users, audit, context, QtInvoker(), bus.history, log_dir(config), cameras)
    camera_file = cameras_path(config)
    camera_mtime = [camera_file.stat().st_mtime if camera_file.exists() else None]

    def check_cameras() -> None:   # cameras.yaml salvato dall'HMI: si ricarica
        mtime = camera_file.stat().st_mtime if camera_file.exists() else None
        if mtime == camera_mtime[0]:
            return
        camera_mtime[0] = mtime
        try:
            cameras.reload(load_cameras(config))
            logger.info("Telecamere ricaricate per l'accesso remoto")
        except ConfigError as exc:
            logger.warning("Telecamere non ricaricate: {}", exc)
    try:
        backend = Backend(bus, runtime.registry, project_path, audit, broadcast=server.broadcast, subscribe=runtime.subscribe)
    except Exception as exc:
        logger.error("Progetto HMI {} non caricato: {}", project_path, exc)
        return 2
    backend.recipes_allowed = runtime.license.allows("ricette")
    runtime.start(backend.tag_names())
    try:
        server.start(backend)
    except OSError as exc:
        logger.error("Porta {} non disponibile: {}", remote.port, exc)
        runtime.stop()
        return 2
    audit.write("service_start", host=remote.host, port=remote.port)
    write_pid(config, remote.port)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_args: app.quit())
    watchdog = QTimer()            # segnali a Python e richiesta di arresto da «Gestione remota»
    watchdog.timeout.connect(lambda: stop_requested(config) and app.quit())
    watchdog.start(500)
    from scada_core.licensing import TICK_S

    camera_timer = QTimer()
    camera_timer.timeout.connect(check_cameras)
    camera_timer.start(5000)
    license_timer = QTimer()       # licenza a tempo: ore di utilizzo e scadenza
    license_timer.timeout.connect(runtime.tick_license)
    license_timer.start(TICK_S * 1000)
    try:
        code = app.exec()
    finally:
        server.stop()
        cameras.stop()
        runtime.stop()
        audit.write("service_stop")
        clear_pid(config)
    return code
