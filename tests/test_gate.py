"""The Trade Gate: one failing condition is enough, and the answer names it."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from desk import gate
from desk.broker.base import BrokerError
from desk.domain import Account, Mode, Quote, Side, Signal, Terminal
from desk.gate import Desk, Place
from desk.lab.universe import trials
from desk.quant.strategy import code_fingerprint
from desk.registry import Entry
from desk.releases import Window
from desk.risk import Exposure, RiskLimits, RiskState
from tests.test_domain import gold

#: Monday 4 January 2027, 10:00:02 New York
T = datetime(2027, 1, 4, 15, tzinfo=UTC)
NOW = T + timedelta(seconds=2)
LIMITS = RiskLimits()
TRIAL = next(t for t in trials() if t.cell == "trend-gold")
CENTS = gold(contract_size=1.0, tick_value_loss=0.01, volume_step=0.01)
"""Gold with one ounce per lot, which fits into 1000 dollars."""


class Calculator:
    """The broker's own arithmetic for a contract; `factor` makes it disagree with the published terms."""

    def __init__(self, spec, factor=1.0, margin=0.05):
        self.spec, self.factor, self.share = spec, factor, margin

    def loss(self, symbol, side, volume, entry, stop):
        assert (entry - stop) * side > 0
        return abs(entry - stop) * self.spec.contract_size * volume * self.factor

    def margin(self, symbol, side, volume, price):
        return price * self.spec.contract_size * volume * self.share


def desk(**changes) -> Desk:
    good = Desk(
        now=NOW,
        mode=Mode.DEMO,
        killed="",
        pinned=(123456, "Broker-Demo"),
        account=Account(123456, "Broker-Demo", True, "USD", 1000.0, 1000.0, 1000.0, True, True),
        terminal=Terminal(True, True, 6400, 20.0),
        doubts=(),
        calendar=(),
        experiments=False,
        risk=RiskState(1000.0, 1000.0, 1000.0, 1000.0, "", (), 0),
    )
    return replace(good, **changes)


def place(**changes) -> Place:
    good = Place(
        market="XAUUSD",
        spec=CENTS,
        quote=Quote("XAUUSD", 3600.0, 3600.3, NOW),
        usual_spread=0.25,
        closes=T + timedelta(hours=6),
        windows=(),
    )
    return replace(good, **changes)


def signal(**changes) -> Signal:
    good = Signal(TRIAL.id, "f", "XAUUSD", Side.LONG, T, 10.0, None, T + timedelta(hours=6))
    return replace(good, **changes)


def entry(status="APPROVED", fingerprint=None) -> Entry:
    return Entry(TRIAL, status, fingerprint or code_fingerprint(), ("XAUUSD",), "")


def examine(d=None, p=None, s=None, e=None, broker=None):
    p = p or place()
    return gate.examine(d or desk(), p, s or signal(), e or entry(), LIMITS, broker or Calculator(p.spec))


def failed(verdict):
    return {c.name for c in verdict.checks if not c.ok}


def test_an_order_that_meets_every_condition_is_sized_and_priced():
    verdict = examine()
    assert failed(verdict) == set()
    assert verdict.ok
    assert verdict.volume == pytest.approx(0.25)  # 2.50 dollars over a stop of 10 dollars an ounce
    assert verdict.risk == pytest.approx(2.5)
    assert verdict.price == 3600.3
    assert (verdict.sl, verdict.tp) == (3590.3, 0.0)


def test_a_short_sells_at_the_bid_with_its_stop_above_and_its_target_below():
    verdict = examine(s=signal(side=Side.SHORT, target_distance=20.0))
    assert verdict.ok
    assert (verdict.price, verdict.sl, verdict.tp) == (3600.0, 3610.0, 3580.0)


def test_a_spread_that_is_nothing_against_the_stop_is_never_refused():
    """Some brokers note the smallest spread of a minute, and on a raw account that is often zero."""
    assert examine(p=place(usual_spread=0.0, quote=replace(QUOTE, ask=3600.2))).ok
    assert "spread" in failed(examine(p=place(usual_spread=0.0, quote=replace(QUOTE, ask=3600.21))))


def test_two_windows_with_one_reason_are_named_once():
    window = Window(NOW, NOW, NOW + timedelta(minutes=5), "CPI")
    [check] = [c for c in examine(p=place(windows=(window, window))).checks if c.name == "release"]
    assert not check.ok
    assert check.detail.count("CPI") == 1


ACCOUNT, TERMINAL, QUOTE = desk().account, desk().terminal, place().quote


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("kill", {"d": desk(killed="wylacznik awaryjny (wlasciciel): test")}),
        ("demo_account", {"d": desk(account=replace(ACCOUNT, is_demo=False))}),
        ("demo_account", {"d": desk(account=replace(ACCOUNT, login=999))}),
        ("demo_account", {"d": desk(account=replace(ACCOUNT, server="Broker-Live"))}),
        ("demo_account", {"d": desk(pinned=(0, ""))}),
        ("trading_allowed", {"d": desk(account=replace(ACCOUNT, trade_allowed=False))}),
        ("trading_allowed", {"d": desk(terminal=replace(TERMINAL, trade_allowed=False))}),
        ("connection", {"d": desk(terminal=replace(TERMINAL, connected=False))}),
        ("books", {"d": desk(doubts=("nieznany wynik zlecenia abc",))}),
        ("calendar", {"d": desk(calendar=("NFP w ciagu 40 dni",))}),
        ("halt", {"d": desk(risk=replace(desk().risk, halted="obsuniecie"))}),
        ("strategy", {"e": entry("SUSPENDED")}),
        ("strategy", {"e": entry("EXPERIMENT")}),
        ("strategy", {"e": entry(fingerprint="inny kod")}),
        ("signal", {"s": signal(bar_close=NOW - timedelta(seconds=61))}),
        ("signal", {"s": signal(bar_close=NOW + timedelta(seconds=1))}),
        ("quote", {"p": place(quote=replace(QUOTE, time=NOW - timedelta(seconds=11)))}),
        ("spread", {"p": place(quote=replace(QUOTE, ask=3600.8))}),
        ("spread", {"p": place(usual_spread=None)}),
        ("symbol_open", {"p": place(spec=replace(CENTS, trade_mode=3))}),
        ("time_left", {"p": place(closes=NOW)}),
        ("time_left", {"s": signal(hold_until=NOW)}),
        ("stop_distance", {"p": place(spec=replace(CENTS, stops_level_points=1000))}),
        ("money", {"broker": Calculator(CENTS, factor=1.06)}),
        ("money", {"broker": Calculator(CENTS, factor=0.5)}),
        ("margin", {"broker": Calculator(CENTS, margin=14)}),  # not even for the smallest position
    ],
)
def test_each_condition_alone_stops_the_order(name, change):
    verdict = examine(**change)
    assert failed(verdict) == {name}
    assert not verdict.ok
    assert next(c.detail for c in verdict.checks if c.name == name)


def test_a_release_or_an_added_window_closes_the_gate_from_its_start_to_its_end():
    window = Window(T, T + timedelta(minutes=50), T + timedelta(minutes=90), "CPI")
    assert failed(examine(p=place(windows=(window,)))) == {"release"}
    over = Window(T - timedelta(hours=2), T - timedelta(hours=1), NOW, "CPI")
    ahead = Window(NOW + timedelta(seconds=1), T + timedelta(hours=1), T + timedelta(hours=2), "FOMC")
    assert examine(p=place(windows=(over, ahead))).ok


def test_an_experiment_trades_in_a_dry_run_and_on_demo_only_when_switched_on():
    paper = replace(ACCOUNT, login=0, server="symulacja", is_demo=False)
    assert examine(desk(mode=Mode.DRY_RUN, account=paper), e=entry("EXPERIMENT")).ok
    assert examine(desk(experiments=True), e=entry("EXPERIMENT")).ok


def test_a_closed_gate_gives_its_reasons_in_words():
    """The panel and the phone show them without the names of the conditions."""
    broken = desk(
        terminal=replace(TERMINAL, connected=False, trade_allowed=False), account=replace(ACCOUNT, login=1)
    )
    reasons = {c.name: c.detail for c in gate.standing(broken) if not c.ok}
    assert reasons == {
        "demo_account": "to nie jest rachunek demonstracyjny wpisany w konfiguracji",
        "connection": "terminal nie ma polaczenia z brokerem",
        "trading_allowed": "handel automatyczny jest wylaczony, w terminalu albo na rachunku",
    }


def test_a_dry_run_needs_a_live_connection_but_no_permission_to_trade():
    paper = replace(ACCOUNT, login=0, server="symulacja", is_demo=False)
    d = desk(mode=Mode.DRY_RUN, account=paper, terminal=replace(TERMINAL, trade_allowed=False))
    assert examine(d).ok
    assert "connection" in failed(
        examine(desk(mode=Mode.DRY_RUN, account=paper, terminal=replace(TERMINAL, connected=False)))
    )


def test_the_risk_manager_has_the_last_word_on_size():
    too_big = place(spec=gold())  # 100 ounces per lot: the smallest order risks 10 dollars
    verdict = examine(p=too_big)
    assert "volume" in failed(verdict)
    assert verdict.volume == 0
    # nothing is asked about an order of size zero, and that alone is no second reason
    assert not {"money", "margin"} & failed(verdict)


RISKY = RiskLimits(risky=True)


def risky(stop=20.0, margin=0.05, limits=RISKY, **changes):
    """Gold of an ordinary broker, 100 ounces per lot from 0.01 lot, with a leverage of 1:20."""
    p = place(spec=gold())
    s, broker = signal(stop_distance=stop), Calculator(p.spec, margin=margin)
    return gate.examine(desk(**changes), p, s, entry(), limits, broker)


def test_the_risky_mode_trades_the_lots_that_the_owner_asked_for():
    """100 dollars may be lost. 0.02 lot blocks 360 of the 1000 dollars, 0.04 lot 720."""
    wide, narrow = risky(stop=40.0), risky(stop=25.0)
    assert (wide.ok, narrow.ok) == (True, True)
    assert (wide.volume, narrow.volume) == (pytest.approx(0.02), pytest.approx(0.04))
    assert (wide.risk, narrow.risk) == (pytest.approx(80), pytest.approx(100))


def test_a_position_too_large_for_the_free_margin_gets_smaller_instead_of_refused():
    verdict = risky(stop=10.0)  # 0.10 lot by its risk, 1800 dollars of margin
    assert verdict.ok
    assert verdict.volume == pytest.approx(0.04)
    assert verdict.risk == pytest.approx(40)
    details = {c.name: c.detail for c in verdict.checks}
    assert details["margin"] == "depozyt 720.06, dozwolony 900.00"
    assert "0.04 lota" in details["volume"]


def test_the_usual_mode_leaves_half_of_the_margin_free():
    usual = RISKY.model_copy(update={"margin": RiskLimits().margin})
    assert risky(stop=10.0, limits=usual).volume == pytest.approx(0.02)


def test_the_margin_that_other_positions_block_is_not_free():
    verdict = risky(stop=10.0, account=replace(ACCOUNT, margin_free=250.0))
    assert verdict.ok
    assert verdict.volume == pytest.approx(0.01)
    none = risky(stop=10.0, account=replace(ACCOUNT, margin_free=190.0))
    assert failed(none) == {"margin"}


@pytest.mark.parametrize("free", [0.0, -50.0])
def test_without_any_free_margin_nothing_is_opened(free):
    assert failed(risky(account=replace(ACCOUNT, margin_free=free))) == {"margin"}


def test_a_broker_that_blocks_nothing_gives_no_money_to_an_account_without_any():
    assert failed(risky(margin=0.0, account=replace(ACCOUNT, margin_free=-50.0))) == {"margin"}


def test_a_calculator_that_does_not_know_the_margin_closes_the_gate():
    class Silent(Calculator):
        def margin(self, symbol, side, volume, price):
            raise BrokerError("nie odpowiada")

    p = place()
    assert failed(gate.examine(desk(), p, signal(), entry(), LIMITS, Silent(p.spec))) == {"broker"}


@given(
    stops=st.lists(st.floats(1, 60), min_size=4, max_size=4),
    leverage=st.sampled_from([10, 20, 100]),
    limits=st.sampled_from([RISKY, RiskLimits(risky=True, open_total=0.35, daily_loss=0.35)]),
)
def test_when_every_stop_is_hit_the_broker_still_has_no_reason_to_close_anything(stops, leverage, limits):
    """Brokers in the EU close positions as soon as the equity falls to half of the margin."""
    exposures, blocked, lost = [], 0.0, 0.0
    for name, stop in zip("ABCD", stops, strict=True):
        state = replace(desk().risk, balance=1000.0, equity=1000.0, exposures=tuple(exposures))
        account = replace(ACCOUNT, margin_free=1000.0 - blocked)
        verdict = risky(stop=stop, margin=1 / leverage, limits=limits, risk=state, account=account)
        if verdict.ok:
            exposures.append(Exposure(name, Side.LONG, verdict.risk, "another", bet=name))
            blocked += verdict.price * 100 * verdict.volume / leverage
            lost += verdict.risk
    assert exposures
    assert 1000 - lost > 0.5 * blocked


@given(
    stop=st.floats(1, 200),
    leverage=st.sampled_from([10, 20, 30, 100, 500]),
    free=st.floats(0, 1000),
    lost=st.floats(0, 299),
)
def test_no_risky_order_loses_more_than_allowed_or_blocks_more_than_is_there(stop, leverage, free, lost):
    left = 1000.0 - lost
    state = replace(desk().risk, balance=left, equity=left)
    account = replace(ACCOUNT, margin_free=min(free, left))
    verdict = risky(stop=stop, margin=1 / leverage, risk=state, account=account)
    if verdict.ok:
        assert verdict.risk <= 0.10 * left * (1 + 1e-9)
        assert lost + verdict.risk <= 300 * (1 + 1e-9)
        assert verdict.price * 100 * verdict.volume / leverage <= 0.9 * account.margin_free * (1 + 1e-9)


def test_a_position_that_bets_on_the_same_thing_closes_the_gate():
    silver = Exposure("XAGUSD", Side.LONG, 1.0, "x", "metale w gore")
    state = replace(desk().risk, exposures=(silver,))
    assert failed(examine(desk(risk=state))) == {"same_bet"}
    assert examine(desk(risk=state), s=signal(side=Side.SHORT)).ok


class Silent(Calculator):
    def loss(self, *_):
        raise BrokerError("terminal nie odpowiada")


def test_a_broker_that_does_not_answer_is_a_reason_and_not_a_crash():
    verdict = examine(broker=Silent(CENTS))
    assert failed(verdict) == {"broker"}
    assert "terminal nie odpowiada" in str(verdict.checks)
    assert verdict.worth_waiting


def test_a_waiting_order_gets_another_chance_only_for_reasons_that_pass_by_themselves():
    assert examine(p=place(quote=replace(QUOTE, time=NOW - timedelta(seconds=11)))).worth_waiting
    assert examine(p=place(quote=replace(QUOTE, ask=3600.8))).worth_waiting
    assert examine(d=desk(doubts=("pozycja nie jest jeszcze zamknieta",))).worth_waiting
    assert examine(d=desk(terminal=replace(desk().terminal, connected=False))).worth_waiting
    assert examine(p=place(quote=replace(QUOTE, ask=QUOTE.bid + 20))).worth_waiting  # no room for the stop
    assert not examine(d=desk(killed="stop")).worth_waiting
    both = examine(d=desk(killed="stop"), p=place(quote=replace(QUOTE, ask=3600.8)))
    assert not both.worth_waiting
    assert not examine(p=place(spec=gold())).worth_waiting  # the smallest order is too large
    assert not examine().worth_waiting


def test_standing_conditions_say_whether_anything_could_be_ordered_now():
    assert all(c.ok for c in gate.standing(desk()))
    blocked = gate.standing(
        desk(killed="stop", doubts=("obca pozycja",), risk=replace(desk().risk, halted="x"))
    )
    assert {c.name for c in blocked if not c.ok} == {"kill", "books", "halt"}


@pytest.mark.parametrize(
    ("changes", "allowed", "word"),
    [
        ({"e": entry("APPROVED")}, True, "zatwierdzona"),
        ({"e": entry("EXPERIMENT")}, False, "eksperymenty wylaczone"),
        ({"e": entry("EXPERIMENT"), "d": desk(experiments=True)}, True, "eksperymenty wlaczone"),
        ({"e": entry("EXPERIMENT"), "d": desk(mode=Mode.DRY_RUN)}, True, "eksperymenty wlaczone"),
        ({"e": entry("SUSPENDED")}, False, "SUSPENDED"),
        ({"e": entry(fingerprint="inny kod")}, False, "kod strategii"),
    ],
)
def test_anybody_can_ask_whether_a_strategy_may_trade_at_all(changes, allowed, word):
    answer = gate.admitted(changes.get("d", desk()), changes["e"])
    assert answer.ok is allowed
    assert word in answer.detail
    assert answer in examine(**changes).checks
