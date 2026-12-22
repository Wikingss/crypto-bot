"""Which recorded prices a replay plays, and what it says about them before it begins."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from desk import recordings, scanner
from desk.data.barstore import BROKER, BarStore
from desk.lab.universe import Trial, Unit, trials
from desk.markets import Group
from desk.performance import opening
from tests.quant.market import random_market
from tests.wishes import Wish, entry

#: Monday to Friday, 12 to 16 October 2026.
WEEK = tuple(date(2026, 10, day) for day in range(12, 17))
GOLD, SILVER = entry(Wish(), name="zloto"), entry(Wish(), name="srebro", market="XAGUSD")


@pytest.fixture
def store(tmp_path):
    return BarStore(tmp_path)


def record(store, feed, market="XAUUSD", first=date(2026, 9, 1), last=date(2026, 10, 30)):
    """A price every quarter of an hour, from the first of these trading days to the last one."""
    prices = random_market((last - first).days + 1, start=opening(first), every="15m")
    store.write(feed, market, prices)


def test_the_files_of_the_lab_come_before_what_the_collector_has_stored(store):
    record(store, "histdata")
    record(store, BROKER)
    found = recordings.find(store, [GOLD], WEEK)
    assert (found.feed, found.markets, found.sessions) == ("", ("XAUUSD",), WEEK)
    assert "HistData" in recordings.describe(found).splitlines()[0]


def test_a_server_without_the_files_of_the_lab_plays_the_prices_of_its_broker(store):
    record(store, BROKER)
    found = recordings.find(store, [GOLD], WEEK)
    assert (found.feed, found.markets) == (BROKER, ("XAUUSD",))
    first, *rest = recordings.describe(found).splitlines()
    assert "notowania brokera" in first
    assert "od 12.10.2026 do 16.10.2026" in first
    assert "HistData" not in "".join([first, *rest])


@pytest.mark.parametrize("feed", ["histdata", BROKER])
def test_the_owner_hears_whose_contracts_are_played(store, feed):
    record(store, feed)
    assert "Warunki kontraktow" in recordings.describe(recordings.find(store, [GOLD], WEEK))


def test_two_sources_are_never_mixed(store):
    """The lab's files end on Wednesday. Three days from there and two from the broker is no market."""
    record(store, "histdata", last=WEEK[2])
    record(store, "histdata-m1", "XAGUSD")
    record(store, BROKER)
    assert recordings.find(store, [GOLD], WEEK).feed == BROKER
    assert recordings.find(store, [GOLD], WEEK[:3]).feed == ""


def test_a_market_without_prices_is_named(store):
    """It would look like a market in which nobody wanted to trade."""
    record(store, BROKER)
    record(store, BROKER, "XAGUSD", last=date(2026, 10, 9))
    found = recordings.find(store, [GOLD, SILVER], WEEK)
    assert found.markets == ("XAUUSD",)
    [remark] = found.remarks
    assert "XAGUSD" in remark
    assert remark in recordings.describe(found)
    assert recordings.find(store, [GOLD], WEEK).remarks == ()


def test_a_day_that_nobody_has_recorded_is_named_with_what_there_is(store):
    record(store, "histdata", last=WEEK[2])
    record(store, BROKER, first=date(2026, 10, 14))
    with pytest.raises(ValueError, match="2026-10") as refused:
        recordings.find(store, [GOLD], WEEK)
    said = str(refused.value)
    assert "HistData: brak notowan z 2026-10-15, sa miesiace od 2026-08 do 2026-10" in said
    assert "broker: brak notowan z 2026-10-12, sa miesiace od 2026-10 do 2026-10" in said


def test_without_prices_or_strategies_there_is_nothing_to_play(store):
    with pytest.raises(ValueError, match=r"HistData: .*danych rynkow.*; broker: .*danych rynkow"):
        recordings.find(store, [GOLD], WEEK)
    record(store, BROKER)
    with pytest.raises(ValueError, match="brakuje wynikow badania"):
        recordings.find(store, [], WEEK)


def test_a_strategy_that_looks_back_too_far_is_named_with_the_day_on_which_it_begins_to_decide(store):
    """The prices begin on 1 September. The trader is content with a history that is four days short."""
    record(store, BROKER)
    known, later, never = (
        entry(Wish(memory=days), name=name) for days, name in ((44, "zna"), (47, "potem"), (90, "nigdy"))
    )
    found = recordings.find(store, [known, later, never], WEEK)
    assert found.remarks == (
        f"{later.id} potrzebuje 47 dni wczesniejszych notowan, wiec na XAUUSD decyduje dopiero od sesji"
        " 14.10.2026.",
        f"{never.id} potrzebuje 90 dni wczesniejszych notowan, wiec na XAUUSD w tych dniach nie decyduje.",
    )


def test_the_markets_of_a_strategy_share_a_remark_when_the_same_holds_for_them(store):
    both = Trial("para", {}, Group.GOLD, (Unit("XAUUSD", Wish(memory=90)), Unit("XAGUSD", Wish(memory=90))))
    record(store, BROKER)
    record(store, BROKER, "XAGUSD")
    pair = replace(GOLD, trial=both)
    [remark] = recordings.find(store, [GOLD, pair], WEEK).remarks
    assert remark.startswith(pair.id)
    assert "na XAUUSD, XAGUSD w tych dniach nie decyduje" in remark


def test_a_recording_in_which_nobody_could_decide_is_none(store):
    record(store, "histdata", first=date(2026, 10, 1))
    record(store, BROKER)
    assert recordings.find(store, [entry(Wish(memory=40))], WEEK).feed == BROKER
    old = entry(Wish(memory=90))
    with pytest.raises(ValueError, match="nie da sie odtworzyc") as refused:
        recordings.find(store, [old], WEEK)
    assert str(refused.value).count(f"{old.id} potrzebuje 90 dni") == 2


def test_every_strategy_of_the_lab_is_content_with_what_the_collector_fetches_at_first():
    longest = max(unit.strategy.history_days for trial in trials() for unit in trial.units)
    assert timedelta(days=longest) < scanner.HISTORY
