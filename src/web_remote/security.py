"""Sicurezza dell'accesso remoto: utenti, password, TOTP, sessioni, blocco dei tentativi, audit.

- Password: scrypt (N=2^15, r=8, p=1) con sale casuale; confronto a tempo costante. Minimo 12
  caratteri, diversa dal nome utente.
- Secondo fattore obbligatorio: TOTP (RFC 6238, 6 cifre, 30 s, ±1 intervallo); un codice già
  usato non vale una seconda volta (anti-replay).
- Utenti in un file YAML con permessi 0600 (solo il proprietario), scritto in modo atomico.
- Blocco: dopo `attempts` accessi falliti per utente o per indirizzo IP, stop per `minutes`.
- Sessioni: token casuale da 256 bit (nel server se ne tiene solo l'hash SHA-256), scadenza per
  inattività e assoluta, token anti-CSRF per ogni sessione; cambio password = tutte le sessioni
  dell'utente chiuse.
- Audit: accessi, uscite, comandi e blocchi in un file JSON-lines (utente, IP, ora, esito).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from scada_core.config import replace_file
from scada_core.errors import ConfigError

ROLES = ("visualizzatore", "operatore")
ROLE_LABELS = {"visualizzatore": "solo visualizzazione", "operatore": "visualizzazione e comandi"}
MIN_PASSWORD = 12
ISSUER = "scada-lite"

_SCRYPT = {"n": 2**15, "r": 8, "p": 1}
_SCRYPT_MAXMEM = 64 * 1024 * 1024
TOTP_STEP = 30
TOTP_DIGITS = 6


# ---- password ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, maxmem=_SCRYPT_MAXMEM, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${digest}".format(
        **_SCRYPT, salt=base64.b64encode(salt).decode(), digest=base64.b64encode(digest).decode()
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                dklen=len(expected), maxmem=_SCRYPT_MAXMEM)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# hash fittizio: con un utente inesistente si fa lo stesso lavoro (niente indizi dai tempi)
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def password_problem(password: str, username: str = "") -> str:
    """Motivo per cui la password non è accettabile; "" se va bene."""
    if len(password) < MIN_PASSWORD:
        return f"la password deve avere almeno {MIN_PASSWORD} caratteri"
    if username and username.lower() in password.lower():
        return "la password non può contenere il nome utente"
    if len(set(password)) < 5:
        return "la password è troppo ripetitiva"
    return ""


# ---- TOTP (RFC 6238) --------------------------------------------------------------------
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_code(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**TOTP_DIGITS).zfill(TOTP_DIGITS)


def totp_match(secret: str, code: str, now: float | None = None, window: int = 1) -> int | None:
    """Intervallo (step) a cui corrisponde il codice, None se non valido."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != TOTP_DIGITS:
        return None
    current = int((time.time() if now is None else now) // TOTP_STEP)
    for step in range(current - window, current + window + 1):
        if hmac.compare_digest(totp_code(secret, step), code):
            return step
    return None


def totp_uri(username: str, secret: str, issuer: str = ISSUER) -> str:
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP}"


# ---- utenti -----------------------------------------------------------------------------
@dataclass
class RemoteUser:
    name: str
    role: str
    password_hash: str
    totp_secret: str
    enabled: bool = True
    created: str = ""

    @property
    def can_write(self) -> bool:
        return self.role == "operatore"

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "password": self.password_hash, "totp": self.totp_secret,
                "enabled": self.enabled, "created": self.created}


def _valid_name(name: str) -> bool:
    return bool(name) and len(name) <= 64 and all(ch.isalnum() or ch in "._-@" for ch in name)


class UserStore:
    """Utenti remoti nel file YAML (permessi 0600). Riletto se cambia sul disco."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._users: dict[str, RemoteUser] = {}
        self._mtime: float | None = None
        self._lock = threading.Lock()
        self.reload()

    def reload(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._users, self._mtime = {}, None
                return
            data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            users = {}
            for name, entry in (data.get("users") or {}).items():
                entry = entry or {}
                role = str(entry.get("role", "visualizzatore"))
                if role not in ROLES or not entry.get("password") or not entry.get("totp"):
                    raise ConfigError(f"{self.path}: utente {name!r} incompleto (ruolo, password e totp obbligatori)")
                users[str(name)] = RemoteUser(str(name), role, str(entry["password"]), str(entry["totp"]),
                                              bool(entry.get("enabled", True)), str(entry.get("created", "")))
            self._users, self._mtime = users, self.path.stat().st_mtime

    def _refresh(self) -> None:
        try:
            mtime = self.path.stat().st_mtime if self.path.exists() else None
        except OSError:
            return
        if mtime != self._mtime:
            self.reload()

    def get(self, name: str) -> RemoteUser | None:
        self._refresh()
        return self._users.get(name)

    def all(self) -> list[RemoteUser]:
        self._refresh()
        return sorted(self._users.values(), key=lambda u: u.name.lower())

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            text = ("# Utenti dell'accesso remoto di scada-lite: password (scrypt) e segreti TOTP.\n"
                    "# NON copiare né condividere questo file; si gestisce con: python -m web_remote utenti …\n")
            text += yaml.safe_dump({"users": {u.name: u.to_dict() for u in self._users.values()}}, sort_keys=True, allow_unicode=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(tmp, 0o600)
            replace_file(tmp, self.path)
            self._mtime = self.path.stat().st_mtime

    def add(self, name: str, password: str, role: str) -> RemoteUser:
        if not _valid_name(name):
            raise ValueError("nome utente non valido (lettere, cifre e . _ - @, al massimo 64 caratteri)")
        if role not in ROLES:
            raise ValueError(f"ruolo {role!r} non valido: {', '.join(ROLES)}")
        if self.get(name) is not None:
            raise ValueError(f"l'utente {name} esiste già")
        problem = password_problem(password, name)
        if problem:
            raise ValueError(problem)
        user = RemoteUser(name, role, hash_password(password), new_totp_secret(),
                          created=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self._users[name] = user
        self.save()
        return user

    def _require(self, name: str) -> RemoteUser:
        user = self.get(name)
        if user is None:
            raise ValueError(f"utente {name} inesistente")
        return user

    def set_password(self, name: str, password: str) -> None:
        user = self._require(name)
        problem = password_problem(password, name)
        if problem:
            raise ValueError(problem)
        user.password_hash = hash_password(password)
        self.save()

    def reset_totp(self, name: str) -> RemoteUser:
        user = self._require(name)
        user.totp_secret = new_totp_secret()
        self.save()
        return user

    def set_role(self, name: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"ruolo {role!r} non valido: {', '.join(ROLES)}")
        self._require(name).role = role
        self.save()

    def set_enabled(self, name: str, enabled: bool) -> None:
        self._require(name).enabled = enabled
        self.save()

    def remove(self, name: str) -> None:
        self._require(name)
        del self._users[name]
        self.save()


# ---- blocco dei tentativi ------------------------------------------------------------------
class LoginThrottle:
    """Accessi falliti per utente e per IP: oltre `attempts` in `minutes`, bloccato per `minutes`."""

    def __init__(self, attempts: int = 5, minutes: float = 15.0) -> None:
        self.attempts = max(1, int(attempts))
        self.window = float(minutes) * 60
        self._failures: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}

    def _keys(self, user: str, ip: str) -> list[str]:
        return [f"user:{user.lower()}", f"ip:{ip}"]

    def locked_for(self, user: str, ip: str, now: float | None = None) -> float:
        """Secondi di blocco rimanenti (0 = libero)."""
        now = time.monotonic() if now is None else now
        remaining = 0.0
        for key in self._keys(user, ip):
            until = self._locked.get(key, 0.0)
            if until > now:
                remaining = max(remaining, until - now)
            elif key in self._locked:
                del self._locked[key]
        return remaining

    def failure(self, user: str, ip: str, now: float | None = None) -> bool:
        """Registra un fallimento; True se ha fatto scattare il blocco."""
        now = time.monotonic() if now is None else now
        locked = False
        for key in self._keys(user, ip):
            recent = [t for t in self._failures.get(key, []) if now - t < self.window] + [now]
            self._failures[key] = recent
            if len(recent) >= self.attempts:
                self._locked[key] = now + self.window
                self._failures[key] = []
                locked = True
        return locked

    def success(self, user: str, ip: str) -> None:
        self._failures.pop(f"user:{user.lower()}", None)


# ---- sessioni ---------------------------------------------------------------------------------
@dataclass
class Session:
    user: str
    role: str
    ip: str
    csrf: str
    created: float
    last_seen: float
    token_hash: str = ""
    totp_step: int | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def can_write(self) -> bool:
        return self.role == "operatore"


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SessionStore:
    def __init__(self, idle_minutes: float = 30.0, max_hours: float = 12.0) -> None:
        self.idle = float(idle_minutes) * 60
        self.max_age = float(max_hours) * 3600
        self._sessions: dict[str, Session] = {}
        self._used_steps: dict[str, int] = {}   # anti-replay TOTP: ultimo intervallo usato per utente

    def create(self, user: RemoteUser, ip: str, totp_step: int | None = None) -> tuple[str, Session]:
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        session = Session(user.name, user.role, ip, secrets.token_urlsafe(24), now, now, _token_hash(token), totp_step)
        self._sessions[session.token_hash] = session
        return token, session

    def get(self, token: str | None, *, touch: bool = True, now: float | None = None) -> Session | None:
        if not token:
            return None
        key = _token_hash(token)
        session = self._sessions.get(key)
        if session is None:
            return None
        now = time.monotonic() if now is None else now
        if now - session.last_seen > self.idle or now - session.created > self.max_age:
            del self._sessions[key]
            return None
        if touch:
            session.last_seen = now
        return session

    def revoke(self, token: str | None) -> Session | None:
        return self._sessions.pop(_token_hash(token), None) if token else None

    def revoke_hash(self, token_hash: str) -> Session | None:
        """Chiude una sessione di cui si conosce solo l'impronta (es. la più vecchia di un utente)."""
        return self._sessions.pop(token_hash, None)

    def revoke_user(self, name: str) -> int:
        keys = [k for k, s in self._sessions.items() if s.user == name]
        for key in keys:
            del self._sessions[key]
        return len(keys)

    def active(self) -> list[Session]:
        now = time.monotonic()
        return [s for s in self._sessions.values() if now - s.last_seen <= self.idle and now - s.created <= self.max_age]

    def use_totp_step(self, user: str, step: int) -> bool:
        """False se il codice di quell'intervallo è già stato usato (riuso di un codice intercettato)."""
        if self._used_steps.get(user, -1) >= step:
            return False
        self._used_steps[user] = step
        return True


# ---- audit ------------------------------------------------------------------------------------
class AuditLog:
    """Registro degli eventi di sicurezza e dei comandi (una riga JSON per evento)."""

    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, *, user: str = "", ip: str = "", ok: bool = True, **details: Any) -> dict[str, Any]:
        entry = {"time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "event": event,
                 "user": user, "ip": ip, "ok": ok, **details}
        if self.path is not None:
            with self._lock, self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return entry
