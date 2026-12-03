"""Backoff esponenziale con jitter per la riconnessione."""

from __future__ import annotations

import random
from dataclasses import dataclass, field


@dataclass
class ExponentialBackoff:
    initial_s: float = 1.0
    max_s: float = 60.0
    factor: float = 2.0
    jitter: float = 0.1  # frazione ±; evita che più client si riconnettano tutti insieme
    attempt: int = field(default=0, init=False)
    _random: random.Random = field(default_factory=random.Random, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.initial_s <= 0 or self.max_s < self.initial_s or self.factor < 1 or not 0 <= self.jitter < 1:
            raise ValueError("parametri di backoff non validi")

    def next_delay(self) -> float:
        base = min(self.max_s, self.initial_s * self.factor**self.attempt)
        self.attempt += 1
        if self.jitter:
            base *= 1 + self._random.uniform(-self.jitter, self.jitter)
        return min(self.max_s, base)

    def reset(self) -> None:
        self.attempt = 0
