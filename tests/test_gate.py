"""The Trade Gate: one failing condition is enough, and the answer names it."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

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
        ("margin", {"broker": Calculator(CENTS, margin=0.6)}),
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
