"""Pagine protette da password: hash delle password e stato di sblocco (senza Qt).

Nel progetto si salva solo l'hash (PBKDF2-SHA256 con sale casuale), mai la password. Lo stesso
codice serve all'HMI locale e all'accesso remoto, ognuno con il proprio `UnlockTracker`
(sblocchi locali e sblocchi di ciascun utente remoto sono indipendenti).

Durata dello sblocco: la pagina resta sbloccata finché è aperta; dopo che la si lascia resta
sbloccata per `lock_minutes` minuti (0 = la password si chiede a ogni apertura).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from dataclasses import dataclass, field
from typing import Callable

SCHEME = "pbkdf2-sha256"
ITERATIONS = 200_000
MIN_LENGTH = 4
MAX_FAILURES = 5          # tentativi sbagliati di fila prima del blocco temporaneo
LOCKOUT_S = 60.0
DEFAULT_LOCK_MINUTES = 5


def hash_password(password: str, *, iterations: int = ITERATIONS) -> str:
    if len(password) < MIN_LENGTH:
        raise ValueError(f"la password deve avere almeno {MIN_LENGTH} caratteri")
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return "$".join((SCHEME, str(iterations), base64.b64encode(salt).decode(), base64.b64encode(digest).decode()))


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not isinstance(password, str):
        return False
    try:
        scheme, iterations, salt, digest = stored.split("$")
        if scheme != SCHEME:
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def is_password_hash(value: object) -> bool:
    return isinstance(value, str) and value.startswith(SCHEME + "$") and value.count("$") == 3


@dataclass
class UnlockTracker:
    """Quali pagine sono sbloccate; protezione dai tentativi ripetuti."""

    clock: Callable[[], float] = time.monotonic
    _open: set[str] = field(default_factory=set)               # pagine aperte ora (sbloccate)
    _until: dict[str, float] = field(default_factory=dict)     # pagine lasciate: sbloccate fino a
    _failures: int = 0
    _blocked_until: float = 0.0

    def is_unlocked(self, page_id: str) -> bool:
        return page_id in self._open or self._until.get(page_id, 0.0) > self.clock()

    def unlock(self, page_id: str) -> None:
        self._open.add(page_id)
        self._until.pop(page_id, None)

    def left(self, page_id: str, lock_minutes: int) -> None:
        """La pagina non è più visualizzata: resta sbloccata per `lock_minutes` minuti."""
        if page_id not in self._open:
            return
        self._open.discard(page_id)
        if lock_minutes > 0:
            self._until[page_id] = self.clock() + lock_minutes * 60

    def lock_all(self) -> None:
        self._open.clear()
        self._until.clear()

    def blocked_for(self) -> float:
        """Secondi di attesa dopo troppi tentativi sbagliati (0 = si può provare)."""
        return max(0.0, self._blocked_until - self.clock())

    def attempt(self, page_id: str, password: str, stored: str | None) -> str:
        """Prova a sbloccare: "" se riuscito, altrimenti il messaggio da mostrare."""
        wait = self.blocked_for()
        if wait > 0:
            return f"troppi tentativi errati: riprovare tra {wait:.0f} s"
        if verify_password(password, stored):
            self._failures = 0
            self.unlock(page_id)
            return ""
        self._failures += 1
        if self._failures >= MAX_FAILURES:
            self._failures = 0
            self._blocked_until = self.clock() + LOCKOUT_S
            return f"password errata; troppi tentativi: riprovare tra {LOCKOUT_S:.0f} s"
        return "password errata"
