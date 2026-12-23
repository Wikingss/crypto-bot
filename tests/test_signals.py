"""Asking the strategies: once per finished bar, with the lab's own functions, and nobody twice."""

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from desk.broker.base import BrokerError
from desk.domain import Quote, Side
from desk.history import Tape
from desk.quant.bars import from_micros, resample
from desk.quant.strategies import build
from desk.quant.strategy import code_fingerprint
from desk.registry import Entry
from desk.releases import Release, windows
from desk.signals import Signals
from tests.quant.market import random_market
from tests.wishes import Wish, entry

#: Wednesday 21 October 2026, 11:00 New York
T = datetime(2026, 10, 21, 15, tzinfo=UTC)


class Feed:
    def __init__(self, bars: pl.DataFrame) -> None:
        self.bars, self.loads, self.broken = bars, 0, False

    def minutes(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        if self.broken:
            raise BrokerError("terminal wciaz pobiera historie")
        self.loads += 1
        return self.bars.filter(pl.col("t") >= start, pl.col("t") < end)


@pytest.fixture(scope="module")
def market() -> pl.DataFrame:
    return random_market(days=51, start=datetime(2026, 9, 2, tzinfo=UTC))


class Ear:
    """One gold market with the desk's ear on it."""

    def __init__(self, bars: pl.DataFrame, releases=()) -> None:
        self.feed = Feed(bars)
        self.tape = Tape(self.feed, "GOLD.x", "XAUUSD", days=45)  # type: ignore[arg-type]
        self.signals = Signals({"XAUUSD": self.tape}, windows(releases))

    def hear(self, now: datetime, *entries: Entry, quoted: datetime | None = None):
        quote = Quote("GOLD.x", 2000.0, 2000.3, quoted or now)
        return self.signals.listen(entries, {"XAUUSD": quote}, now)


@pytest.fixture
def ear(market) -> Ear:
    return Ear(market)


def test_after_every_finished_bar_each_strategy_is_asked_once(ear, market):
    want = entry(Wish())
    [heard] = ear.hear(T + timedelta(seconds=2), want)
    assert (heard.entry, heard.market, heard.bar_close) == (want, "XAUUSD", T)
    signal = heard.signal
    assert (signal.strategy_id, signal.fingerprint) == (want.id, code_fingerprint())
    assert (signal.symbol, signal.side, signal.bar_close) == ("GOLD.x", Side.LONG, T)
    assert (signal.stop_distance, signal.target_distance) == (5.0, None)
    assert signal.hold_until == datetime(2026, 10, 21, 20, tzinfo=UTC)  # 16:00 New York
    last = market.filter(pl.col("t") < T)["bc"][-1]
    assert signal.context["close"] == last
    assert isinstance(signal.context["regime"], str)

    assert ear.hear(T + timedelta(seconds=3), want) == []
    assert ear.hear(T + timedelta(minutes=14, seconds=59), want) == []
    [again] = ear.hear(T + timedelta(minutes=15, seconds=2), want)
    assert again.signal.bar_close == T + timedelta(minutes=15)


def test_a_target_is_passed_on(ear):
    [heard] = ear.hear(T + timedelta(seconds=2), entry(Wish(target=12.5)))
    assert heard.signal.target_distance == 12.5


def test_several_strategies_share_one_look_at_the_broker(ear):
    heard = ear.hear(T + timedelta(seconds=2), entry(Wish()), entry(Wish(side=-1), name="other"))
    assert [h.signal.side for h in heard] == [Side.LONG, Side.SHORT]
    assert ear.feed.loads == 1


def test_a_bar_is_finished_when_a_later_quote_has_come(ear):
    want, before = entry(Wish()), T - timedelta(seconds=1)
    assert ear.hear(T, want) == []  # the terminal gets a second
    assert ear.hear(T + timedelta(seconds=2), want, quoted=before) == []
    assert len(ear.hear(T + timedelta(seconds=3), want)) == 1


def test_in_a_quiet_market_the_bar_is_finished_after_five_seconds(ear):
    want, before = entry(Wish()), T - timedelta(seconds=1)
    assert ear.hear(T + timedelta(seconds=4), want, quoted=before) == []
    [heard] = ear.hear(T + timedelta(seconds=5), want, quoted=before)
    assert heard.signal is not None


def test_a_bar_without_fresh_quotes_is_judged_only_when_it_is_too_old_to_be_traded(ear):
    """The connection broke before the end of the bar, so its last minutes are missing."""
    want, before = entry(Wish()), T - timedelta(minutes=3)
    assert ear.hear(T + timedelta(seconds=60), want, quoted=before) == []
    [heard] = ear.hear(T + timedelta(seconds=61), want, quoted=before)
    assert heard.signal.bar_close == T  # the gate will refuse it and say so


def test_whoever_has_to_wait_for_a_market_can_see_it(ear):
    want, before = entry(Wish()), T - timedelta(seconds=1)
    ear.hear(T + timedelta(seconds=2), want, quoted=before)
    assert ear.signals.unheard == {(want.id, "XAUUSD")}
    ear.hear(T + timedelta(seconds=3), want)
    assert ear.signals.unheard == set()
    ear.feed.broken = True
    later = T + timedelta(minutes=15, seconds=2)
    ear.hear(later, want)
    assert ear.signals.unheard == {(want.id, "XAUUSD")}
    ear.hear(later + timedelta(seconds=8), want)
    assert ear.signals.unheard == {(want.id, "XAUUSD")}
    ear.hear(later + timedelta(seconds=9), want)  # nobody waits longer for a market that is silent
    assert ear.signals.unheard == set()


def test_a_bar_that_the_market_did_not_make_gives_no_signal(market):
    torn = Ear(market.filter(~pl.col("t").is_between(T - timedelta(minutes=20), T - timedelta(minutes=1))))
    [heard] = torn.hear(T + timedelta(seconds=2), entry(Wish()))
    assert heard.signal is None


def test_after_a_restart_an_old_bar_is_heard_too_and_still_closes_positions(ear):
    since = T - timedelta(minutes=40)
    [heard] = ear.hear(T + timedelta(minutes=7), entry(Wish(leave="10:45")))
    assert heard.signal.bar_close == T
    assert heard.leaves(Side.LONG, since)
    assert heard.leaves(Side.SHORT, since)


def test_only_bars_after_the_opening_can_close_a_position(ear):
    [heard] = ear.hear(T + timedelta(seconds=2), entry(Wish(leave="11:00")))
    assert heard.leaves(Side.LONG, T - timedelta(seconds=1))
    assert not heard.leaves(Side.LONG, T + timedelta(seconds=1))
    [heard] = ear.hear(T + timedelta(seconds=3), entry(Wish(), name="calm"))
    assert not heard.leaves(Side.LONG, T - timedelta(days=1))


def test_the_calendar_removes_the_same_signals_as_in_the_lab(market):
    ear = Ear(market, [Release(T + timedelta(minutes=45), "CPI")])
    [heard] = ear.hear(T + timedelta(seconds=2), entry(Wish()))
    assert heard.signal is None
    ear = Ear(market, [Release(T + timedelta(minutes=90), "CPI")])
    [heard] = ear.hear(T + timedelta(seconds=2), entry(Wish()))
    assert heard.signal.hold_until == T + timedelta(minutes=80)  # out ten minutes before the release


def test_a_suspended_strategy_wants_nothing_new_but_still_closes(ear):
    [heard] = ear.hear(T + timedelta(seconds=2), entry(Wish(leave="11:00"), status="SUSPENDED"))
    assert heard.signal is None
    assert heard.leaves(Side.LONG, T - timedelta(hours=1))


def test_a_strategy_without_its_whole_memory_is_not_asked(ear):
    long, longer, short = entry(Wish(memory=90)), entry(Wish(memory=120), name="b"), entry(Wish(), name="c")
    now = T + timedelta(seconds=2)
    assert ear.hear(now, long, longer) == []
    assert ear.signals.lacking([long, longer, short], (), now) == {
        "XAUUSD": f"za malo historii, {longer.id} potrzebuje 120 dni"  # enough for this one is enough for all
    }
    assert not ear.signals.able([long, longer], now)
    assert ear.signals.able([long, short], now)
    assert ear.signals.lacking([short], (), now) == {}


def test_a_market_whose_history_is_still_being_loaded_lacks_it(market):
    signals = Signals({}, ())
    assert signals.lacking([entry(Wish())], ["XAUUSD"], T) == {"XAUUSD": "wczytywanie historii"}
    signals.troubles["XAUUSD"] = "terminal nie odpowiada"
    assert signals.lacking([entry(Wish())], ["XAUUSD"], T) == {"XAUUSD": "terminal nie odpowiada"}
    assert signals.lacking([entry(Wish())], (), T) == {}  # the broker does not have this market at all
    assert not signals.able([entry(Wish())], T)


def test_a_market_without_history_is_asked_again_and_does_not_stop_the_others(market):
    ear = Ear(market)
    ear.feed.broken = True
    good = Tape(Feed(market), "SILVER", "XAGUSD", days=45)  # type: ignore[arg-type]
    ear.signals = Signals({"XAUUSD": ear.tape, "XAGUSD": good}, ())
    both = entry(Wish()), entry(Wish(), market="XAGUSD", name="silver")
    quotes = {m: Quote(m, 2000.0, 2000.3, T + timedelta(seconds=2)) for m in ("XAUUSD", "XAGUSD")}
    heard = ear.signals.listen(both, quotes, T + timedelta(seconds=2))
    assert [h.market for h in heard] == ["XAGUSD"]
    assert "historie" in ear.signals.troubles["XAUUSD"]
    ear.feed.broken = False
    heard = ear.signals.listen(both, quotes, T + timedelta(seconds=3))
    assert [h.market for h in heard] == ["XAUUSD"]
    assert ear.signals.troubles == {}


def test_a_mistake_in_one_strategy_is_reported_and_does_not_stop_the_others(ear):
    broken = entry(Wish(side=9), name="broken")
    heard = ear.hear(T + timedelta(seconds=2), broken, entry(Wish()))
    assert [h.entry.id for h in heard if h.error] == [broken.id]
    assert "ZeroDivisionError" in heard[0].error
    assert heard[0].signal is None
    assert not heard[0].leaves(Side.LONG, T - timedelta(days=1))
    assert heard[1].signal is not None


def test_a_market_that_the_broker_does_not_have_is_left_out(ear):
    assert ear.hear(T + timedelta(seconds=2), entry(Wish(), market="GRXEUR")) == []


def test_the_answers_are_those_of_the_lab(market):
    """Bar by bar the desk hears what the lab computes from the whole history at once."""
    strategy = build("pullback", {"strength": 0.1, "reward": 0.0})
    whole = strategy.decide(resample(market, "XAUUSD", 15))
    bars = resample(market, "XAUUSD", 15)
    rows = np.flatnonzero((bars.close_time > 0) & (whole.side != 0))[-40:]
    ear, want = Ear(market), entry(strategy)
    assert len(rows) == 40
    for row in rows:
        close = from_micros(int(bars.close_time[row]))
        [heard] = ear.hear(close + timedelta(seconds=2), want)
        assert heard.signal.side == whole.side[row]
        assert heard.signal.stop_distance == pytest.approx(whole.stop[row], rel=1e-9)
        assert heard.signal.hold_until == from_micros(int(whole.hold_until[row]))
