"""Markets the lab has data for, and how brokers spell them."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from desk.domain import Side


class Group(StrEnum):
    GOLD = "GOLD"
    SILVER = "SILVER"
    INDICES = "INDICES"
    FX = "FX"


@dataclass(frozen=True, slots=True)
class Market:
    name: str
    group: Group
    feed: str
    """Source of the lab's history in the bar store."""
    usd: int
    """1 when the price rises with the dollar, -1 when it falls, 0 when the dollar is not one leg of it."""
    close: int
    """Daily settlement or closing auction, in New York minutes since midnight."""
    commission_bp: float
    """Round-trip commission of a typical raw-spread account, in basis points."""
    aliases: tuple[str, ...] = ()


_TICKS, _MINUTES = "histdata", "histdata-m1"
_FX = {
    "EURUSD": -1, "GBPUSD": -1, "AUDUSD": -1, "USDJPY": 1, "USDCAD": 1, "USDCHF": 1, "EURJPY": 0, "GBPJPY": 0,
}  # fmt: skip

MARKETS: dict[str, Market] = {
    m.name: m
    for m in (
        Market("XAUUSD", Group.GOLD, _TICKS, -1, 13 * 60 + 30, 0.0, ("GOLD",)),
        Market("XAGUSD", Group.SILVER, _MINUTES, -1, 13 * 60 + 25, 0.0, ("SILVER",)),
        Market("SPXUSD", Group.INDICES, _MINUTES, 0, 16 * 60, 0.0, ("US500", "SPX500", "SP500", "USA500")),
        Market(
            "NSXUSD",
            Group.INDICES,
            _MINUTES,
            0,
            16 * 60,
            0.0,
            ("US100", "NAS100", "USTEC", "USA100", "NDX100"),
        ),
        Market("GRXEUR", Group.INDICES, _MINUTES, 0, 11 * 60 + 30, 0.0, ("DE40", "GER40", "DAX40")),
        *(Market(name, Group.FX, _MINUTES, usd, 15 * 60, 0.6) for name, usd in _FX.items()),
    )
}

# Account types are marked by a separated tag (XAUUSD.raw), a known word, a single letter (XAUUSDm) or a sign.
# The country or the exchange of a share is no such tag: GOLD.US is a mining company.
_TAG = r"(?:CASH|MICRO|MINI|SPOT|PRO|ECN|RAW|STD)"
_SUFFIX = rf"(?:[._\-+!#]?{_TAG}|[._\-!#](?!US|UK|DE|NY|OQ)[A-Z]{{1,2}}|[CEIKMRSXZ])?[+#]?"
_PATTERNS = {
    name: re.compile(rf"[#.]?(?:{'|'.join((name, *market.aliases))}){_SUFFIX}")
    for name, market in MARKETS.items()
}


def match(symbol: str) -> str | None:
    """The lab's name of a broker symbol, or None. An unknown ending is not guessed."""
    found = [name for name, pattern in _PATTERNS.items() if pattern.fullmatch(symbol.upper())]
    return found[0] if len(found) == 1 else None


_BETS = {Group.GOLD: "metale", Group.SILVER: "metale", Group.INDICES: "indeksy"}


def bet(name: str, side: Side) -> str:
    """What a position in this market hopes for, two things with a comma between them for dollar and yen.

    Positions that share a hope win and lose together.
    """
    market = MARKETS[name]
    if market.group in _BETS:
        return f"{_BETS[market.group]} {_direction(side)}"
    hopes = [f"dolar {_direction(side * market.usd)}"] if market.usd else []
    if name.endswith("JPY"):
        hopes.append(f"jen {_direction(-side)}")
    return ", ".join(hopes)


def _direction(sign: int) -> str:
    return "w gore" if sign > 0 else "w dol"
