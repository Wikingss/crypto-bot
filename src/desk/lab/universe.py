"""The closed list of what the lab tests. A trial is one configuration on one group of markets.

Similar markets are judged together: a rule that works on the euro but on no other currency is luck
more often than insight. Within a group every market counts the same. The list was committed before
any result was seen, and its length enters every correction for luck.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from itertools import product
from typing import Any

from desk.markets import MARKETS, Group, Market
from desk.quant.strategies import build
from desk.quant.strategy import Strategy, code_fingerprint

GROUPS = (Group.GOLD, Group.INDICES, Group.FX)
#: Silver moves with gold, so it is no independent evidence; it only checks what gold has shown.
CHECK_GROUP = Group.SILVER


@dataclass(frozen=True)
class Unit:
    symbol: str
    strategy: Strategy


@dataclass(frozen=True)
class Trial:
    family: str
    params: Mapping[str, Any] = field(hash=False)
    """Only what was varied; settings that belong to the market itself are not listed."""
    group: Group
    units: tuple[Unit, ...]

    @cached_property
    def id(self) -> str:
        text = json.dumps(dict(self.params), sort_keys=True)
        return f"{self.family}-{hashlib.sha256(text.encode()).hexdigest()[:4]}-{self.group.value.lower()}"

    @property
    def cell(self) -> str:
        """Family and group. The configurations in one cell are variants of the same idea."""
        return f"{self.family}-{self.group.value.lower()}"

    def unchanged(self, fingerprint: str, markets: Iterable[str]) -> bool:
        """Are this still the code and the markets with which the lab got its results?"""
        return fingerprint == code_fingerprint() and set(markets) == {u.symbol for u in self.units}


def _grid(**choices: Iterable[Any]) -> list[dict[str, Any]]:
    return [dict(zip(choices, values, strict=True)) for values in product(*choices.values())]


_GRIDS: dict[str, list[dict[str, Any]]] = {
    "noise": _grid(anchor=("LDN", "NY"), band=(1.0, 1.5)),
    "breakout": _grid(session=("LDN", "NY"), squeeze=(1.0, 0.5)),
    "pullback": _grid(strength=(0.2, 0.3), reward=(0.0, 2.0)),
    "fade": _grid(z=(2.0, 2.5), hours=("ASIA", "ALL")),
    "hours": _grid(lookback=(60, 120), t_min=(2.0, 3.0)),
    "late": _grid(threshold=(0.0, 0.3)),
    "fix": _grid(phase=("before", "after")),
    "trend": _grid(allow=("BOTH", "LONG", "DRIFT")),
}

#: Settings that are a fact about the market and not a choice.
_OWN: dict[str, Callable[[Market], dict[str, Any]]] = {
    "late": lambda m: {"close": -(-m.close // 30) * 30},  # signal bars end on the half hour
    "fix": lambda m: {"usd": m.usd},
}


def _own(family: str, market: Market) -> dict[str, Any]:
    return _OWN[family](market) if family in _OWN else {}


def _applies(family: str, params: Mapping[str, Any], market: Market) -> bool:
    if family == "fix":
        return market.usd != 0
    if family == "trend" and params["allow"] == "LONG":
        # a currency pair has no direction in which it should rise
        return market.group is not Group.FX
    return True


@lru_cache(maxsize=1)
def trials() -> tuple[Trial, ...]:
    return tuple(_trials(GROUPS))


def checks() -> tuple[Trial, ...]:
    """The same configurations on the market kept aside. They are not trials: nothing is chosen from them."""
    return tuple(_trials((CHECK_GROUP,)))


def _trials(groups: Iterable[Group]) -> Iterable[Trial]:
    for (family, grid), group in product(_GRIDS.items(), groups):
        for params in grid:
            units = tuple(
                Unit(m.name, build(family, {**params, **_own(family, m)}))
                for m in MARKETS.values()
                if m.group is group and _applies(family, params, m)
            )
            if units:
                yield Trial(family, params, group, units)
