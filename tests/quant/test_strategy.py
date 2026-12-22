"""Strategy contract: identity, fingerprint and the shape of a plan."""

from dataclasses import dataclass
from typing import ClassVar

import numpy as np
import pytest

from desk.quant.bars import Bars
from desk.quant.strategy import Plan, Strategy, code_fingerprint


@dataclass(frozen=True)
class Toy(Strategy):
    family: ClassVar[str] = "toy"
    version: ClassVar[int] = 1
    minutes: ClassVar[int] = 15
    fast: int = 5

    @property
    def history_days(self) -> int:
        return 5

    def decide(self, bars: Bars) -> Plan:
        return Plan.idle(len(bars))


def test_identity_depends_on_family_and_parameters():
    assert Toy(fast=5).id == Toy(fast=5).id
    assert Toy(fast=5).id != Toy(fast=6).id
    assert Toy().id.startswith("toy-")


def test_fingerprint_changes_with_the_version_and_the_code():
    class Newer(Toy):
        version: ClassVar[int] = 2

    assert Toy().fingerprint != Newer().fingerprint
    assert len(code_fingerprint()) == 16
    assert code_fingerprint() == code_fingerprint()


def test_a_wish_without_a_stop_is_a_programming_error():
    plan = Plan.idle(3)
    side = plan.side.copy()
    side[1] = 1
    with pytest.raises(ValueError, match="stop"):
        Plan(side, plan.stop, plan.target, plan.hold_until, plan.exit_long, plan.exit_short)


def test_all_columns_must_have_the_same_length():
    a, b = Plan.idle(3), Plan.idle(4)
    with pytest.raises(ValueError, match="dlug"):
        Plan(a.side, b.stop, a.target, a.hold_until, a.exit_long, a.exit_short)


def test_idle_plan_wants_nothing():
    plan = Plan.idle(4)
    assert not plan.side.any()
    assert not plan.exit_long.any()
    assert plan.side.dtype == np.int64
