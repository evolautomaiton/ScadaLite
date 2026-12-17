"""Telecamere: immagini da istantanee JPEG o flussi MJPEG via HTTP(S), definite in `cameras.yaml`.

    cameras:
      - name: ingresso
        description: Telecamera cancello
        url: http://192.168.0.50/cgi-bin/snapshot.cgi
        mode: snapshot            # snapshot (foto ricaricata ogni interval_s) | mjpeg (flusso continuo)
        interval_s: 1
        username: admin
        password: ${CAM_PASSWORD:-}
      - name: demo
        url: sim                  # immagine simulata, per prove senza telecamera

Il file è indicato da `cameras_file` in plant.yaml (default: `cameras.yaml` accanto a plant.yaml)
ed è scritto dall'HMI (Modifica > Telecamere…). Indirizzi e password restano qui: il progetto HMI
nomina solo la telecamera, e il browser dell'accesso remoto riceve le immagini dal server.

Ogni processo (HMI, accesso remoto) ha un `CameraHub`; ogni telecamera ha un solo `CameraFeed`
(un thread) che tiene l'ultima immagine ricevuta. Il thread parte alla prima richiesta e si ferma
da solo quando nessuno chiede più immagini per IDLE_STOP_S secondi (pagina chiusa, browser uscito).
Nessuna dipendenza da Qt: lo usano sia l'HMI sia il server remoto.
"""

from __future__ import annotations

import math
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Callable

import yaml

from .config import ConfigFile, expand_env, load_structured_file, replace_file
from .errors import ConfigError

MODES = ("snapshot", "mjpeg")
SIM_URL = "sim"
IDLE_STOP_S = 15.0            # thread fermato se nessuno chiede immagini per…
MAX_FRAME_BYTES = 8 * 1024 * 1024
MIN_INTERVAL_S = 0.1
MAX_INTERVAL_S = 3600.0
RETRY_MAX_S = 10.0            # attesa massima fra due tentativi dopo un errore
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
JPEG_START, JPEG_END = b"\xff\xd8", b"\xff\xd9"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass
class CameraSpec:
    name: str
    url: str = ""
    description: str = ""
    mode: str = "snapshot"
    interval_s: float = 1.0
    username: str = ""
    password: str = ""
    timeout_s: float = 5.0
    verify_tls: bool = True

    @classmethod
    def from_dict(cls, data: Any, where: str) -> "CameraSpec":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: attesa una mappa")
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ConfigError(f"{where}: chiavi sconosciute {sorted(unknown)}")
        values = {k: ("" if v is None else v) for k, v in data.items()}
        try:
            spec = cls(
                name=str(values.get("name", "")).strip(),
                url=str(values.get("url", "")).strip(),
                description=str(values.get("description", "")),
                mode=str(values.get("mode") or "snapshot").lower(),
                interval_s=float(values.get("interval_s") or 1.0),
                username=str(values.get("username", "")),
                password=str(values.get("password", "")),
                timeout_s=float(values.get("timeout_s") or 5.0),
                verify_tls=_bool(values.get("verify_tls", True)),
            )
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{where}: valore non valido ({exc})") from exc
        return spec

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name}
        if self.description:
            data["description"] = self.description
        data["url"] = self.url
        data["mode"] = self.mode
        data["interval_s"] = _number(self.interval_s)
        for key in ("username", "password"):
            if getattr(self, key):
                data[key] = getattr(self, key)
        if self.timeout_s != 5.0:
            data["timeout_s"] = _number(self.timeout_s)
        if not self.verify_tls:
            data["verify_tls"] = False
        return data

    @property
    def simulated(self) -> bool:
        return self.url.strip().lower() == SIM_URL

    def problems(self) -> list[str]:
        out = []
        if not self.name or not _NAME_RE.match(self.name):
            out.append(f"nome telecamera {self.name!r} non valido (lettere, cifre, _ . -)")
        label = self.name or "telecamera"
        url = self.url.strip()
        if not url:
            out.append(f"{label}: manca l'indirizzo")
        elif not (self.simulated or url.lower().startswith(("http://", "https://", "${"))):
            out.append(f"{label}: indirizzo {url!r} non valido (http://…, https://… oppure sim)")
        if self.mode not in MODES:
            out.append(f"{label}: modo {self.mode!r} non valido ({', '.join(MODES)})")
        if not (MIN_INTERVAL_S <= self.interval_s <= MAX_INTERVAL_S):
            out.append(f"{label}: intervallo fra {MIN_INTERVAL_S:g} e {MAX_INTERVAL_S:g} secondi")
        if not (0.5 <= self.timeout_s <= 120):
            out.append(f"{label}: timeout fra 0,5 e 120 secondi")
        return out


def _bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "no", "0", "off", "")
    return bool(value)


def _number(value: float) -> float | int:
    return int(value) if float(value).is_integer() else value


def check_cameras(specs: list[CameraSpec]) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    for spec in specs:
        problems += spec.problems()
        if spec.name in seen:
            problems.append(f"telecamera duplicata {spec.name!r}")
        seen.add(spec.name)
    return problems


def cameras_path(config: ConfigFile) -> Path:
    path = config.resolve(config.data.get("cameras_file") or "cameras.yaml")
    assert path is not None
    return path


def load_cameras(config: ConfigFile, *, raw: bool = False) -> list[CameraSpec]:
    """Telecamere configurate (nessun file = nessuna telecamera). `raw=True` lascia le ${VAR}."""
    path = cameras_path(config)
    if not path.exists():
        return []
    data = load_structured_file(path)
    if not raw:
        data = expand_env(data)
    items = data.get("cameras") if isinstance(data, dict) else None
    if items is None:
        return []
    if not isinstance(items, list):
        raise ConfigError(f"{path}: atteso 'cameras:' con un elenco di telecamere")
    specs = [CameraSpec.from_dict(item, f"{path}: telecamera #{i + 1}") for i, item in enumerate(items)]
    problems = check_cameras(specs)
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    return specs


HEADER = """\
# Telecamere (istantanee JPEG o flussi MJPEG via HTTP/HTTPS). Scritto dall'HMI
# (Modifica > Telecamere…), modificabile anche a mano. url: sim = immagine simulata.
# Le password si possono indicare come ${VARIABILE} d'ambiente, così non restano in chiaro.
"""


def save_cameras(path: Path, specs: list[CameraSpec]) -> Path:
    problems = check_cameras(specs)
    if problems:
        raise ConfigError("; ".join(problems))
    text = HEADER + yaml.safe_dump({"cameras": [s.to_dict() for s in specs]}, sort_keys=False, allow_unicode=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    replace_file(tmp, path)
    return path


# ---- lettura delle immagini -----------------------------------------------------------------------
class CameraError(Exception):
    """Immagine non ricevuta: il messaggio va all'operatore."""


def image_type(data: bytes) -> str:
    """Content-Type dell'immagine, "" se i byte non sono un'immagine riconosciuta."""
    if data.startswith(JPEG_START):
        return "image/jpeg"
    if data.startswith(PNG_MAGIC):
        return "image/png"
    if data.lstrip()[:5] in (b"<?xml", b"<svg ") or data.lstrip().startswith(b"<svg"):
        return "image/svg+xml"
    return ""


def _opener(spec: CameraSpec) -> urllib.request.OpenerDirector:
    handlers: list[Any] = []
    if spec.username:
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, spec.url, spec.username, spec.password)
        handlers += [urllib.request.HTTPBasicAuthHandler(manager), urllib.request.HTTPDigestAuthHandler(manager)]
    if spec.url.lower().startswith("https://") and not spec.verify_tls:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers)


def _open(spec: CameraSpec):  # type: ignore[no-untyped-def]
    request = urllib.request.Request(spec.url, headers={"User-Agent": "scada-lite"})
    try:
        return _opener(spec).open(request, timeout=spec.timeout_s)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise CameraError("accesso negato: controllare utente e password") from exc
        raise CameraError(f"la telecamera risponde con l'errore HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise CameraError("certificato HTTPS non verificabile (disattivare «Verifica certificato» se la telecamera usa un certificato proprio)") from exc
        raise CameraError(f"telecamera non raggiungibile ({reason})") from exc
    except (TimeoutError, OSError) as exc:
        raise CameraError(f"telecamera non raggiungibile ({exc})") from exc


def fetch_snapshot(spec: CameraSpec) -> tuple[bytes, str]:
    """Una immagine (byte, Content-Type); CameraError se non arriva o non è un'immagine."""
    if spec.simulated:
        return sim_frame(spec.name), "image/svg+xml"
    with _open(spec) as response:
        data = response.read(MAX_FRAME_BYTES + 1)
    if len(data) > MAX_FRAME_BYTES:
        raise CameraError("immagine troppo grande")
    kind = image_type(data)
    if not kind:
        raise CameraError("la risposta non è un'immagine JPEG o PNG: controllare l'indirizzo (e il modo istantanea/MJPEG)")
    return data, kind


def fetch_one(spec: CameraSpec) -> tuple[bytes, str]:
    """Una immagine nel modo della telecamera (prova dall'editor): per l'MJPEG la prima del flusso."""
    if spec.mode != "mjpeg" or spec.simulated:
        return fetch_snapshot(spec)
    with _open(spec) as response:
        try:
            for jpeg in iter_mjpeg(response):
                return jpeg, "image/jpeg"
        except OSError as exc:
            raise CameraError(f"nessuna immagine dal flusso MJPEG ({exc})") from exc
    raise CameraError("nessuna immagine JPEG nel flusso: controllare l'indirizzo (e il modo istantanea/MJPEG)")


def iter_mjpeg(stream: Any, chunk: int = 16384):  # type: ignore[no-untyped-def]
    """Immagini JPEG di un flusso MJPEG (multipart/x-mixed-replace), riconosciute dai marcatori
    di inizio e fine: non serve interpretare le intestazioni delle parti."""
    buffer = b""
    while True:
        data = stream.read1(chunk) if hasattr(stream, "read1") else stream.read(chunk)
        if not data:
            return
        buffer += data
        while True:
            start = buffer.find(JPEG_START)
            if start < 0:
                buffer = buffer[-1:]
                break
            end = buffer.find(JPEG_END, start + 2)
            if end < 0:
                buffer = buffer[start:]
                if len(buffer) > MAX_FRAME_BYTES:
                    raise CameraError("immagine del flusso MJPEG troppo grande")
                break
            yield buffer[start:end + 2]
            buffer = buffer[end + 2:]


def sim_frame(name: str, now: float | None = None) -> bytes:
    """Immagine simulata (SVG): barre di colore e un indicatore che si muove (l'ora la aggiunge chi la mostra)."""
    now = time.time() if now is None else now
    colors = ("#c0c0c0", "#c0c000", "#00c0c0", "#00c000", "#c000c0", "#c00000", "#0000c0")
    bars = "".join(f'<rect x="{i * 640 / 7:.1f}" y="0" width="{640 / 7 + 1:.1f}" height="300" fill="{c}"/>'
                   for i, c in enumerate(colors))
    x = 320 + 280 * math.sin(now * 2 * math.pi / 8)
    label = name.replace("&", "&amp;").replace("<", "&lt;")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360" viewBox="0 0 640 360">'
        f'{bars}<rect x="0" y="300" width="640" height="60" fill="#14181c"/>'
        f'<circle cx="{x:.1f}" cy="150" r="34" fill="#ffffff" stroke="#14181c" stroke-width="6"/>'
        f'<text x="16" y="338" font-family="sans-serif" font-size="22" fill="#ffffff">SIMULAZIONE · {label}</text>'
        "</svg>"
    ).encode()


# ---- flusso di una telecamera ----------------------------------------------------------------------
@dataclass
class Frame:
    data: bytes
    content_type: str
    stamp: float                     # time.time() di ricezione
    seq: int


@dataclass
class FeedStatus:
    frame: Frame | None = None
    error: str = ""
    error_since: float = 0.0
    running: bool = False


class CameraFeed:
    """Ultima immagine di una telecamera, letta da un thread finché qualcuno la chiede (`touch`)."""

    def __init__(self, spec: CameraSpec, *, fetch: Callable[[CameraSpec], tuple[bytes, str]] = fetch_snapshot,
                 idle_stop_s: float = IDLE_STOP_S) -> None:
        self.spec = spec
        self._fetch = fetch
        self.idle_stop_s = idle_stop_s
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._frame: Frame | None = None
        self._error = ""
        self._error_since = 0.0
        self._seq = 0
        self._last_touch = 0.0
        self._thread: threading.Thread | None = None
        self._stopped = False

    # ---- lato consumatori ----
    def touch(self) -> None:
        """Qualcuno guarda la telecamera: avvia il thread se fermo."""
        with self._lock:
            self._last_touch = time.monotonic()
            if self._stopped:
                return
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name=f"camera-{self.spec.name}", daemon=True)
                self._thread.start()

    def latest(self) -> Frame | None:
        with self._lock:
            return self._frame

    @property
    def error(self) -> str:
        with self._lock:
            return self._error

    def status(self) -> FeedStatus:
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            return FeedStatus(self._frame, self._error, self._error_since, running)

    def stale_after(self) -> float:
        """Secondi oltre i quali l'ultima immagine è da considerare vecchia (segnale assente)."""
        return max(3 * self.spec.interval_s, self.spec.interval_s + self.spec.timeout_s) + 1.0

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            thread = self._thread
        self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(self.spec.timeout_s + 1)

    # ---- thread ----
    def _idle(self) -> bool:
        with self._lock:
            return self._stopped or time.monotonic() - self._last_touch > self.idle_stop_s

    def _store(self, data: bytes, content_type: str) -> None:
        with self._lock:
            self._seq += 1
            self._frame = Frame(data, content_type, time.time(), self._seq)
            self._error = ""
            self._error_since = 0.0

    def _fail(self, message: str) -> None:
        with self._lock:
            if not self._error:
                self._error_since = time.time()
            self._error = message

    def _run(self) -> None:
        failures = 0
        while not self._idle():
            started = time.monotonic()
            try:
                if self.spec.mode == "mjpeg" and not self.spec.simulated:
                    if self._stream():
                        break
                    raise CameraError("flusso MJPEG interrotto dalla telecamera")
                data, kind = self._fetch(self.spec)
                self._store(data, kind)
                failures = 0
                wait = self.spec.interval_s - (time.monotonic() - started)
            except CameraError as exc:
                self._fail(str(exc))
                failures += 1
                wait = min(RETRY_MAX_S, self.spec.interval_s * 2 ** min(failures, 6))
            except Exception as exc:  # noqa: BLE001 - il thread non deve morire
                self._fail(f"errore: {exc}")
                failures += 1
                wait = RETRY_MAX_S
            if wait > 0:
                self._wake.wait(wait)
                self._wake.clear()

    def _stream(self) -> bool:
        """Flusso MJPEG: tiene un'immagine ogni interval_s (le altre si scartano).
        True = fermato perché nessuno guarda più."""
        with _open(self.spec) as response:
            kept = 0.0
            try:
                for jpeg in iter_mjpeg(response):
                    now = time.monotonic()
                    if now - kept >= self.spec.interval_s:
                        self._store(jpeg, "image/jpeg")
                        kept = now
                    if self._idle():
                        return True
            except OSError as exc:   # timeout di lettura: la telecamera ha smesso di mandare immagini
                raise CameraError(f"nessuna immagine dal flusso MJPEG ({exc})") from exc
        if not kept:
            raise CameraError("nessuna immagine JPEG nel flusso: controllare l'indirizzo (e il modo istantanea/MJPEG)")
        return False


class CameraHub:
    """Telecamere di un processo, per nome."""

    def __init__(self, specs: list[CameraSpec] | None = None, **feed_options: Any) -> None:
        self._feed_options = feed_options
        self._feeds: dict[str, CameraFeed] = {}
        self._lock = threading.Lock()
        self.reload(specs or [])

    @classmethod
    def from_config(cls, config: ConfigFile) -> "CameraHub":
        return cls(load_cameras(config))

    def reload(self, specs: list[CameraSpec]) -> None:
        """Nuove impostazioni: i flussi delle telecamere cambiate o tolte si fermano."""
        with self._lock:
            old = self._feeds
            self._feeds = {}
            for spec in specs:
                feed = old.pop(spec.name, None)
                if feed is not None and feed.spec == spec:
                    self._feeds[spec.name] = feed
                else:
                    if feed is not None:
                        feed.stop()
                    self._feeds[spec.name] = CameraFeed(spec, **self._feed_options)
        for feed in old.values():
            feed.stop()

    @property
    def names(self) -> list[str]:
        with self._lock:
            return list(self._feeds)

    def specs(self) -> list[CameraSpec]:
        with self._lock:
            return [f.spec for f in self._feeds.values()]

    def get(self, name: str) -> CameraFeed | None:
        with self._lock:
            return self._feeds.get(name)

    def stop(self) -> None:
        with self._lock:
            feeds = list(self._feeds.values())
        for feed in feeds:
            feed.stop()


_current_hub: CameraHub | None = None


def set_hub(hub: CameraHub | None) -> None:
    """Hub del processo (impostato all'avvio dell'HMI o del servizio remoto)."""
    global _current_hub
    _current_hub = hub


def current_hub() -> CameraHub | None:
    return _current_hub
