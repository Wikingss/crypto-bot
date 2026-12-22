"""The hard limit on what language models may cost.

A call is booked before it is made: at its worst possible price, in one transaction with the check
against the limits. Afterwards the true price replaces the booking. When the true price never becomes
known (power cut, lost answer), the worst price stays. So the books may show more than was spent, but
never less.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from string import ascii_lowercase

from desk.clock import Clock
from desk.config import AiSettings
from desk.store.db import Database, insert, iso

RESERVED = "reserved"
_MILLION = 1_000_000
#: Sums of floats are not exact.
_DUST = 1e-9

#: Without an upper end: rows from the future were booked by a clock that was wrong for a while.
_SPENT = "SELECT TOTAL(COALESCE(cost_usd, reserved_usd)) AS usd FROM ai_calls WHERE ts >= ?"


class BudgetExceeded(RuntimeError):
    """The call could cost more than is left."""


@dataclass(frozen=True, slots=True)
class Price:
    """US dollars per million tokens."""

    input: float
    output: float
    cache_read: float

    @property
    def cache_write(self) -> float:
        return self.input * 1.25


#: From platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-22. The older models are here
#: because they may step in, see `STAND_INS`.
PRICES = {
    "claude-opus-5-6": Price(4, 20, 0.20),
    "claude-opus-5-5": Price(4, 20, 0.20),
    "claude-opus-5": Price(5, 25, 0.50),
    "claude-opus-4-8": Price(5, 25, 0.50),
    "claude-sonnet-5-6": Price(2, 10, 0.10),
    "claude-sonnet-5-5": Price(2, 10, 0.10),
    "claude-sonnet-5": Price(2, 10, 0.20),
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01),
}
#: Haiku has a higher price for the whole request once its prompt is longer than this.
_LONG_PROMPT = 100_000
_LONG_PROMPT_PRICES = {"claude-haiku-5-5": Price(0.50, 2.50, 0.05)}

#: Models the service may ask in the same call after the first one refused. Both attempts are paid.
STAND_INS = {
    "claude-opus-5-6": ("claude-opus-5-5", "claude-opus-5", "claude-opus-4-8"),
    "claude-opus-5-5": ("claude-opus-5", "claude-opus-4-8"),
    "claude-opus-5": ("claude-opus-4-8",),
    "claude-sonnet-5-6": ("claude-sonnet-5-5", "claude-sonnet-5"),
    "claude-sonnet-5-5": ("claude-sonnet-5",),
}


@dataclass(frozen=True, slots=True)
class Usage:
    """Tokens of one attempt. `input` does not include the cached ones."""

    model: str
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


def _usd(attempt: Usage) -> float | None:
    prompt = attempt.input + attempt.cache_read + attempt.cache_write
    prices = PRICES | _LONG_PROMPT_PRICES if prompt > _LONG_PROMPT else PRICES
    price = prices.get(attempt.model)
    if price is None:
        return None
    total = (
        attempt.input * price.input
        + attempt.output * price.output
        + attempt.cache_read * price.cache_read
        + attempt.cache_write * price.cache_write
    )
    return total / _MILLION


def usd(attempts: Sequence[Usage]) -> float | None:
    """What the attempts of one call cost together; None when a model has no price."""
    costs = [_usd(a) for a in attempts]
    return None if None in costs else sum(c for c in costs if c is not None)


def worst_case(model: str, prompt: int, output: int) -> float | None:
    """The price when the model uses all it may, refuses, and its dearest stand-in does the same."""
    first = _usd(Usage(model, prompt, output))
    if first is None:
        return None
    others = [_usd(Usage(m, prompt, output)) or 0.0 for m in STAND_INS.get(model, ())]
    return first + max(others, default=0.0)


def estimate_tokens(text: str) -> int:
    """More tokens than the text really has: 2.5 plain letters each, any other byte one of its own.

    Figures and signs need this much. Four characters per token, the usual rule, is true for prose only.
    """
    plain = sum(text.count(c) for c in f"{ascii_lowercase} ")
    return math.ceil(plain / 2.5) + len(text.encode()) - plain


class Budget:
    def __init__(self, db: Database, settings: AiSettings, clock: Clock) -> None:
        self._db, self._settings, self._clock = db, settings, clock

    def reserve(self, role: str, model: str, worst_usd: float, request_hash: str) -> int:
        """Book the worst price and return the number of the call."""
        now = self._clock.now()
        with self._db.write() as con:
            for name, limit, start in self._limits(now):
                left = limit - float(con.execute(_SPENT, (iso(start),)).fetchone()["usd"])
                if not 0 <= worst_usd <= left + _DUST:  # written so that NaN is refused too
                    raise BudgetExceeded(
                        f"{name} limit wydatkow na AI: zostalo {max(left, 0):.3f} z {limit:.3f} USD,"
                        f" a wywolanie moze kosztowac {worst_usd:.3f} USD"
                    )
            row = {"ts": iso(now), "role": role, "model": model, "status": RESERVED}
            return insert(con, "ai_calls", row | {"reserved_usd": worst_usd, "request_hash": request_hash})

    def settle(self, call_id: int, usage: Sequence[Usage] | None, status: str, error: str = "") -> float:
        """Close the call and return the amount that counts from now on.

        `usage` has one entry for every attempt that must be paid, so an empty one means "free". None
        means that nobody knows, and then the reservation stays booked, as with an unknown model.
        """
        attempts = usage or ()
        with self._db.write() as con:
            row = con.execute(
                "UPDATE ai_calls SET status = ?, error = ?, cost_usd = ?, model = COALESCE(?, model),"
                " input_tokens = ?, output_tokens = ?, cache_read_tokens = ?, cache_write_tokens = ?"
                " WHERE id = ? AND status = ? RETURNING COALESCE(cost_usd, reserved_usd) AS usd",
                (
                    status,
                    error,
                    None if usage is None else usd(attempts),
                    attempts[-1].model if attempts else None,
                    sum(a.input for a in attempts),
                    sum(a.output for a in attempts),
                    sum(a.cache_read for a in attempts),
                    sum(a.cache_write for a in attempts),
                    call_id,
                    RESERVED,
                ),
            ).fetchone()
            if row is None:
                raise ValueError(f"wywolanie {call_id} nie istnieje albo jest juz rozliczone")
            return float(row["usd"])

    def spent_today(self) -> float:
        return self._spent(self._limits(self._clock.now())[0][2])

    def spent_month(self) -> float:
        return self._spent(self._limits(self._clock.now())[1][2])

    def used_up(self) -> str:
        """Which limit leaves nothing for any call, or an empty text."""
        for name, limit, start in self._limits(self._clock.now()):
            if (spent := self._spent(start)) >= limit - _DUST:
                return f"{name} limit wydatkow na AI jest wyczerpany ({spent:.2f} z {limit:.2f} USD)"
        return ""

    def _limits(self, now: datetime) -> list[tuple[str, float, datetime]]:
        """Days and months begin at midnight UTC."""
        day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        return [
            ("dzienny", self._settings.daily_usd, day),
            ("miesieczny", self._settings.monthly_usd, day.replace(day=1)),
        ]

    def _spent(self, start: datetime) -> float:
        row = self._db.one(_SPENT, (iso(start),))
        return 0.0 if row is None else float(row["usd"])
