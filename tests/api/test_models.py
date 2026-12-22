"""The panel's models repeat names that other modules own. These tests fail when the two drift apart."""

import math
from dataclasses import replace
from enum import Enum
from typing import Any, get_args

import pytest
from pydantic import BaseModel

from desk import board, performance
from desk.ai import runner
from desk.api import models, queries
from desk.domain import ExitReason, Mode, Outcome, Side
from desk.markets import Group
from desk.quant.regime import Regime
from tests.test_gate import CENTS, Silent, desk, examine


def values(alias: Any) -> set[Any]:
    """What the literal behind `type X = Annotated[Literal[...], ...]` allows."""
    inner = get_args(alias.__value__)
    return set(get_args(inner[0]) or inner)


@pytest.mark.parametrize(
    ("alias", "owner"),
    [
        (models.Mode, Mode),
        (models.Side, Side),
        (models.ExitReason, ExitReason),
        (models.Outcome, Outcome),
        (models.Group, Group),
    ],
)
def test_the_panel_knows_every_value_of_the_program(alias: Any, owner: type[Enum]):
    assert values(alias) == {member.value for member in owner}


def test_the_panel_knows_every_kind_of_market():
    assert values(models.Regime) == {r.name for r in Regime if r is not Regime.UNKNOWN}


def test_every_condition_of_the_gate_has_a_polish_name():
    unusable = desk(risk=replace(desk().risk, balance=math.nan))
    verdicts = examine(), examine(unusable), examine(broker=Silent(CENTS))
    names = {check.name for verdict in verdicts for check in verdict.checks}
    assert names == set(queries.CONDITIONS)


def test_the_panel_knows_every_process_and_its_states():
    assert values(models.ProcessName) == set(board.SILENCE) == set(queries.LABELS)
    assert values(models.ProcessStatus) == set(board.STATUSES)
    assert values(models.Agent) == set(queries.AGENTS) == {role.name for role in runner.ROLES}
    assert values(models.Source) == set(get_args(board.AccountView.model_fields["source"].annotation))


def test_the_panel_knows_every_state_that_the_database_allows(ctx: Any):
    def allowed(table: str, column: str) -> set[str]:
        sql = ctx.db.one("SELECT sql FROM sqlite_master WHERE name = ?", (table,))["sql"]
        listed = sql.split(f"CHECK ({column} IN")[1].split(")")[0]
        return {word.strip(" ('\n") for word in listed.split(",")}

    assert values(models.IntentState) == allowed("intents", "state")
    assert values(models.StrategyStatus) == allowed("strategies", "status")
    assert values(models.ProposalStatus) == allowed("proposals", "status")
    assert values(models.Severity) < allowed("events", "severity")


@pytest.mark.parametrize(
    ("model", "view"),
    [
        (models.Account, board.AccountView),
        (models.Terminal, board.TerminalView),
        (models.TradeGate, board.GateView),
        (models.Risk, board.RiskView),
        (models.Position, board.PositionView),
        (models.MarketQuote, board.SymbolView),
    ],
)
def test_the_panel_passes_on_everything_that_the_trader_posts(model: type[BaseModel], view: type[BaseModel]):
    assert set(view.model_fields) <= set(model.model_fields)


def test_the_key_figures_are_those_of_the_desk():
    assert set(models.Figures.model_fields) == set(performance.Metrics.__slots__)
    assert performance.WINDOWS == (20, 60)  # the names last_20, mean_60 and their texts depend on it
