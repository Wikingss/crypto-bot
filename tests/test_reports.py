"""Texts for the owner: results with their label, old data marked as old, nothing invented."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from desk import board, reports, switches
from desk.config import BrokerSettings, Secrets, Settings
from desk.context import Context
from desk.data.barstore import BarStore
from desk.domain import Mode
from desk.store.db import Database, Event, dumps, insert, iso
from tests.factories import equity, intent
from tests.supervisor_doubles import ALERTS, PINGS, FakeClock

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)  # Tuesday, 16:00 in Poland, 10:00 in New York
TUESDAY = date(2027, 1, 5)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "desk.db") as database:
        yield database


@pytest.fixture
def ctx(db: Database, tmp_path: Path) -> Context:
    return Context(
        settings=Settings(broker=BrokerSettings(login=54321), home=tmp_path),
        secrets=Secrets(alert_url=ALERTS),
        db=db,
        store=BarStore(tmp_path / "bars"),
        clock=FakeClock(NOW),
        state_dir=tmp_path,
    )


def account(**more: object) -> board.AccountView:
    fields = {
        "source": "paper",
        "server": "symulacja",
        "login": "***67",
        "currency": "USD",
        "balance": 1003.2,
        "equity": 1004.4,
        "margin_free": 990.0,
        "beyond": 0.0,
        "is_demo": True,
        "hedging": True,
    }
    return board.AccountView.model_validate(fields | more)


def problem(
    db: Database, text: str, now: datetime = NOW, severity: str = "warning", kind: str = "error"
) -> None:
    db.log("trader", kind, {"message": text}, now=now, severity=severity)


def problems_named(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("- ")]


def halt(db: Database, reason: str, mode: str = "DRY_RUN") -> None:
    row = {"mode": mode, "account": "", "beyond": 0.0, "day": "2027-01-05", "high_water": 1.0, "paid_in": 1.0}
    with db.write() as con:
        insert(con, "risk_state", {**row, "halted": reason, "updated": iso(NOW)})


# -- the day's summary -----------------------------------------------------------------------------


def test_a_day_is_summed_up_in_four_short_lines(db):
    equity(db, NOW - timedelta(days=1), 1000)  # the desk started on Monday
    equity(db, NOW, 1000)
    intent(db, NOW - timedelta(days=1), net=-1.2)
    intent(db, NOW, net=5.0)
    intent(db, NOW, net=-0.8)
    intent(db, NOW, net=-1.0)
    board.post(db, account(), NOW)
    assert reports.daily(db, Mode.DRY_RUN, TUESDAY).splitlines() == [
        "SYMULACJA, wtorek 05.01.2027",
        "Wynik dnia: +3.20 USD, transakcje: 3, w tym na plus: 1",
        "Srednio na sesje: +1.00 USD (dopiero 2 sesje)",
        "Sygnaly: brak",
        "Problemy: brak",
    ]


def test_the_costs_of_the_broker_stand_beside_those_of_the_study(db):
    equity(db, NOW, 1000)
    context = dumps({"quote_spread": 0.60, "study_spread": 0.52})
    for hours in range(3):  # 1 USD of the price is 0.25 USD here
        closed = NOW - timedelta(hours=hours)
        intent(db, closed, net=1.0, context=context, requested_price=3600.0, fill_price=3600.04)
    assert "Koszty transakcji (srednio z 3): spread 0.150" in reports.daily(db, Mode.DRY_RUN, TUESDAY)
    board.post(db, account(), NOW)
    lines = reports.daily(db, Mode.DRY_RUN, TUESDAY).splitlines()
    assert lines[2].startswith("Srednio na sesje")
    assert lines[3] == (
        "Koszty transakcji (srednio z 3, w USD): spread 0.150, w badaniu 0.130;"
        " poslizg i prowizja 0.010, w badaniu 0.033"
    )
    equity(db, NOW, 1000, mode="DEMO")
    assert "Koszty" not in reports.daily(db, Mode.DEMO, TUESDAY)


def signal(db: Database, now: datetime, ok: bool, mode: str = "DRY_RUN", name: str = "") -> None:
    known = name or f"d{len(db.events(kind='gate'))}"
    db.log("bramka", "gate", {"ok": ok, "mode": mode, "checks": []}, now=now, ref=known)


def test_the_signals_of_the_day_are_counted_with_those_that_were_taken(db):
    """A day without a trade is a different thing when nothing has come and when everything was refused."""
    equity(db, NOW - timedelta(days=1), 1000)
    equity(db, NOW, 1000)
    for ok in (True, False, False, True, False):
        signal(db, NOW, ok)
    signal(db, NOW, True, mode="DEMO")
    signal(db, NOW - timedelta(days=1), True)
    signal(db, NOW + timedelta(days=1), True)
    text = reports.daily(db, Mode.DRY_RUN, TUESDAY)
    assert "Sygnaly: 5, przyjete: 2" in text.splitlines()
    assert "Sygnaly: 1, przyjete: 1" in reports.daily(db, Mode.DRY_RUN, date(2027, 1, 4)).splitlines()


def test_a_signal_that_was_decided_twice_is_one_signal(db):
    """The database was busy before the order could leave, so the gate was asked again a second later."""
    equity(db, NOW, 1000)
    signal(db, NOW, True, name="da")
    signal(db, NOW + timedelta(seconds=1), True, name="da")
    signal(db, NOW, True, name="db")
    signal(db, NOW + timedelta(seconds=1), False, name="db")  # the price had run away by then
    text = reports.daily(db, Mode.DRY_RUN, TUESDAY)
    assert "Sygnaly: 2, przyjete: 1" in text.splitlines()


def gate(*why: str, is_open: bool = False) -> board.GateView:
    return board.GateView(mode="DEMO", open=is_open, blocked_by=list(why))


def test_the_summary_says_that_nothing_may_be_opened(db):
    equity(db, NOW, 1000)
    late = NOW + timedelta(hours=8)
    board.post(db, gate("handel automatyczny jest wylaczony"), late)
    line = "Nowe pozycje: WSTRZYMANE: handel automatyczny jest wylaczony"
    assert line in reports.daily(db, Mode.DRY_RUN, TUESDAY, now=late).splitlines()
    assert "WSTRZYMANE" not in reports.daily(db, Mode.DRY_RUN, TUESDAY)  # a report about an old day
    # others tell that the trader is silent
    assert "WSTRZYMANE" not in reports.daily(db, Mode.DRY_RUN, TUESDAY, now=late + timedelta(hours=1))
    board.post(db, gate(is_open=True), late)
    assert "Nowe pozycje" not in reports.daily(db, Mode.DRY_RUN, TUESDAY, now=late)


def test_the_average_covers_the_last_twenty_sessions_with_the_idle_ones(db):
    start = datetime(2026, 11, 2, 15, 0, tzinfo=UTC)
    equity(db, start, 1000)
    intent(db, start, net=1000.0)  # long ago, outside the last twenty
    intent(db, NOW, net=40.0)
    text = reports.daily(db, Mode.DRY_RUN, TUESDAY)
    assert "Srednio na sesje: +2.00 (ostatnie 20 sesji)" in text


@pytest.mark.parametrize(
    ("mode", "source", "label"),
    [
        (Mode.DRY_RUN, "paper", "SYMULACJA"),
        (Mode.DEMO, "mt5", "RACHUNEK DEMO"),
        (Mode.DRY_RUN, "replay", "ODTWARZANIE HISTORII"),
    ],
)
def test_every_summary_says_first_what_kind_of_money_it_is_about(db, mode, source, label):
    equity(db, NOW, 1000, mode=mode.value)
    board.post(db, account(source=source), NOW)
    assert reports.daily(db, mode, TUESDAY).startswith(label)


def test_a_currency_of_another_account_is_not_borrowed(db):
    equity(db, NOW, 1000, mode="DEMO")
    board.post(db, account(source="paper", currency="PLN"), NOW)
    text = reports.daily(db, Mode.DEMO, TUESDAY)
    assert "PLN" not in text
    assert "Wynik dnia: 0.00, bez transakcji" in text


def test_a_desk_that_never_ran_has_no_result(db):
    text = reports.daily(db, Mode.DRY_RUN, TUESDAY)
    assert "brak danych" in text
    assert "0.00" not in text


@pytest.mark.parametrize("day", [date(2027, 1, 9), date(2027, 1, 1)])  # Saturday, New Year
def test_a_day_without_a_session_is_no_day_with_a_zero_result(db, day):
    equity(db, NOW - timedelta(days=30), 1000)
    text = reports.daily(db, Mode.DRY_RUN, day)
    assert "rynki byly zamkniete" in text
    assert "0.00" not in text


def test_a_day_before_the_first_one_has_no_result(db):
    equity(db, NOW, 1000)
    text = reports.daily(db, Mode.DRY_RUN, date(2027, 1, 4))
    assert "brak danych" in text
    assert "0.00" not in text


def test_a_day_on_which_the_desk_was_off_is_not_shown_as_a_quiet_day(db):
    equity(db, NOW - timedelta(days=1), 1000)
    assert "brak zapisow rachunku" in reports.daily(db, Mode.DRY_RUN, TUESDAY)


def test_an_unsettled_trade_makes_the_result_provisional(db):
    equity(db, NOW, 1000)
    intent(db, NOW, net=5.0)
    intent(db, state="UNKNOWN", opened=NOW)
    intent(db, state="REJECTED", opened=NOW)
    intent(db, state="OPEN", opened=NOW + timedelta(days=1))  # it belongs to the next day
    assert "nierozliczone: 1" in reports.daily(db, Mode.DRY_RUN, TUESDAY)


def test_problems_of_the_day_are_counted_and_the_worst_ones_named(db):
    equity(db, NOW, 1000)
    problem(db, "wczorajszy", NOW - timedelta(days=1), "critical")
    problem(db, "juz jutrzejszy", datetime(2027, 1, 5, 22, 0, tzinfo=UTC), "critical")
    problem(db, "zlecenie bez odpowiedzi", NOW - timedelta(hours=1), "critical")
    for number in range(5):
        problem(db, f"ostrzezenie {number}", NOW + timedelta(minutes=number))
    db.set_control("mode", "DRY_RUN", actor="cli", now=NOW)  # a decision of the owner is no problem
    text = reports.daily(db, Mode.DRY_RUN, TUESDAY)
    assert "Problemy: alarmy 1, ostrzezenia 5" in text
    assert problems_named(text)[:3] == [
        "- 15:00 zlecenie bez odpowiedzi",
        "- 16:04 ostrzezenie 4",
        "- 16:03 ostrzezenie 3",
    ]
    assert "jutrzejszy" not in text
    assert "wczorajszy" not in text


def test_trouble_of_the_weekend_is_told_on_monday(db):
    """Nobody writes a summary on Saturday, and the last audit of the week comes after that of Friday."""
    friday, monday = date(2027, 1, 8), date(2027, 1, 11)
    equity(db, datetime(2027, 1, 8, 15, 0, tzinfo=UTC), 1000)
    problem(db, "piatkowe", datetime(2027, 1, 8, 15, 0, tzinfo=UTC))
    problem(db, "sobotnie", datetime(2027, 1, 9, 14, 0, tzinfo=UTC))
    problem(db, "poniedzialkowe", datetime(2027, 1, 11, 9, 0, tzinfo=UTC))
    assert problems_named(reports.daily(db, Mode.DRY_RUN, friday)) == ["- 16:00 piatkowe"]
    assert problems_named(reports.daily(db, Mode.DRY_RUN, monday)) == [
        "- 10:00 poniedzialkowe",
        "- 09.01 15:00 sobotnie",
    ]


def test_what_comes_between_the_end_of_a_day_and_its_summary_is_in_this_one_and_in_no_other(db):
    """The AI agent that reads the journal of a day has finished before the summary is sent."""
    wednesday, sent = TUESDAY + timedelta(days=1), datetime(2027, 1, 5, 22, 5, tzinfo=UTC)
    equity(db, NOW, 1000)
    problem(db, "audyt", sent - timedelta(minutes=4))
    summary = reports.daily(db, Mode.DRY_RUN, TUESDAY, now=sent)
    assert problems_named(summary) == ["- 23:01 audyt"]
    db.log("supervisor", "system", {"message": summary}, now=sent, ref=f"{reports.SUMMARY}{TUESDAY}")
    problem(db, "kopia", sent)
    later = sent + timedelta(days=1)
    assert problems_named(reports.daily(db, Mode.DRY_RUN, wednesday, now=later)) == ["- 05.01 23:05 kopia"]
    assert problems_named(reports.daily(db, Mode.DRY_RUN, TUESDAY)) == ["- 23:01 audyt"]  # read again


def test_a_summary_after_a_long_pause_looks_back_to_the_last_one(db):
    equity(db, NOW, 1000)
    told = datetime(2027, 1, 5, 22, 5, tzinfo=UTC)
    db.log("supervisor", "system", {"message": "wtorek"}, now=told, ref=f"{reports.SUMMARY}{TUESDAY}")
    problem(db, "sroda", told + timedelta(hours=20))
    assert problems_named(reports.daily(db, Mode.DRY_RUN, date(2027, 1, 8))) == ["- 06.01 19:05 sroda"]


def test_the_same_trouble_is_named_once_so_that_it_hides_no_other(db):
    equity(db, NOW, 1000)
    problem(db, "nikt nie zauwazy, ze serwer padl", NOW - timedelta(hours=6))
    for hour in range(4):
        problem(db, "kalendarza nie pobrano", NOW + timedelta(hours=hour))
    text = reports.daily(db, Mode.DRY_RUN, TUESDAY)
    assert "Problemy: alarmy 0, ostrzezenia 5" in text
    assert problems_named(text) == [
        "- 19:00 kalendarza nie pobrano (4 razy)",
        "- 10:00 nikt nie zauwazy, ze serwer padl",
    ]


def test_a_list_that_is_cut_says_so(db):
    equity(db, NOW, 1000)
    for number in range(8):
        problem(db, f"ostrzezenie {number}", NOW + timedelta(minutes=number))
    *named, last = problems_named(reports.daily(db, Mode.DRY_RUN, TUESDAY))
    assert [line[-1] for line in named] == ["7", "6", "5", "4", "3"]
    assert last == "- i jeszcze 3, wszystkie sa w panelu, na stronie Alerty"


def test_a_summary_stays_short_whatever_went_wrong(db):
    """A longer message would arrive on the phone without its end."""
    equity(db, NOW, 1000)
    context = dumps({"quote_spread": 0.6, "study_spread": 0.6})
    intent(db, closed=NOW, net=-1.5, context=context)
    intent(db, state="OPEN", opened=NOW)
    for number in range(500):
        problem(db, f"{number % 9} {'x' * 5000}")
    why = [
        "wylacznik awaryjny (panel): spread oszalal po publikacji, zamykam wszystko do jutra",
        "terminal nie ma polaczenia z serwerem brokera",
        "strata dnia 10.25 z 1000.00, limit 1.0%, dzis nic juz nie otworze",
    ]
    board.post(db, board.GateView(mode="DRY_RUN", open=False, blocked_by=why), NOW)
    text = reports.daily(db, Mode.DRY_RUN, TUESDAY, now=NOW)
    assert "ostrzezenia 500" in text
    assert "Koszty transakcji" in text
    assert "WSTRZYMANE" in text
    assert "nierozliczone: 1" in text
    assert text.endswith("i jeszcze 4, wszystkie sa w panelu, na stronie Alerty")
    assert len(text) < 1500


# -- the state of the desk -------------------------------------------------------------------------


def working(db: Database, now: datetime = NOW) -> None:
    for name in board.SILENCE:
        board.beat(db, name, now - timedelta(seconds=3), pid=100)
    board.post(db, account(), now)
    board.post(db, board.GateView(mode="DRY_RUN", open=True, blocked_by=[]), now)
    board.post(db, board.PositionsView(rows=[]), now)


def marked(text: str) -> list[str]:
    """The lines that ask for the owner's attention; the headline has to agree with them."""
    head, *lines = text.splitlines()
    found = [line[2:] for line in lines if line.startswith("!")]
    assert ("WYMAGA UWAGI" in head) is bool(found)
    return found


def test_a_working_desk_says_so_in_the_first_lines(db, ctx):
    working(db)
    text = reports.status(ctx, NOW)
    assert text.splitlines()[0] == "Stan z 05.01.2027 16:00 (czas polski): wszystko pracuje"
    assert "Tryb: SYMULACJA (DRY_RUN)" in text
    assert "Nowe pozycje: dozwolone" in text
    assert "handel: pracuje, znak zycia sprzed 3 s" in text
    assert "1004.40 USD" in text
    assert "Alarmy i ostrzezenia z ostatniej doby: brak" in text
    assert "STARE" not in text
    assert marked(text) == []


def test_the_troubles_of_the_last_day_are_counted_and_the_latest_ones_shown(db, ctx):
    working(db)
    problem(db, "przedwczorajszy", NOW - timedelta(days=1, minutes=1))
    for number in range(7):
        problem(db, f"ostrzezenie {number}", NOW - timedelta(minutes=10 - number))
    text = reports.status(ctx, NOW)
    assert "Alarmy i ostrzezenia z ostatniej doby: 7" in text
    assert [n for n in range(7) if f"ostrzezenie {n}" in text] == [2, 3, 4, 5, 6]
    assert "przedwczorajszy" not in text


def test_the_state_names_the_same_trouble_once_as_well(db, ctx):
    working(db)
    problem(db, "zegar serwera", NOW - timedelta(hours=9))
    for number in range(6):
        problem(db, "kalendarza nie pobrano", NOW - timedelta(hours=6 - number))
    text = reports.status(ctx, NOW)
    assert "Alarmy i ostrzezenia z ostatniej doby: 7" in text
    assert "  15:00 kalendarza nie pobrano (6 razy)" in text
    assert "  07:00 zegar serwera" in text


@pytest.mark.parametrize(("allowed", "word"), [(True, "dozwolone"), (False, "wylaczone")])
def test_a_working_desk_on_the_demo_account_says_what_may_trade_there(db, ctx, allowed, word):
    working(db)
    board.post(db, account(source="mt5"), NOW)
    switches.set_mode(db, Mode.DEMO, actor="cli", now=NOW, reason="proba")
    switches.set_experiments(db, allowed, actor="cli", now=NOW)
    text = reports.status(ctx, NOW)
    assert "Rachunek: RACHUNEK DEMO, kapital 1004.40 USD, saldo 1003.20, symulacja ***67" in text
    assert f"Strategie bez dowodu skutecznosci: {word}" in text
    assert marked(text) == []


def test_money_that_the_desk_leaves_alone_is_named(db, ctx):
    """Otherwise its numbers would not agree with the ones that the owner sees in the terminal."""
    working(db)
    board.post(db, account(source="mt5", beyond=49_000.0), NOW)
    text = reports.status(ctx, NOW)
    assert "kapital 1004.40 USD, saldo 1003.20, poza systemem 49000.00, symulacja ***67" in text


def test_an_empty_desk_shows_what_is_missing_and_no_numbers(ctx):
    text = reports.status(ctx, NOW)
    assert marked(text) == [
        *(f"{label}: jeszcze sie nie zglosil" for label in reports.LABELS.values()),
        "Rachunek: brak danych",
        "Otwarte pozycje: brak danych",
    ]
    assert "0.00" not in text


def test_when_the_trader_is_silent_its_last_words_are_marked_as_old(db, ctx):
    working(db, NOW - timedelta(minutes=12))
    text = reports.status(ctx, NOW)
    assert "Nowe pozycje: nie wiadomo" in text
    assert marked(text) == [
        *(f"{label}: MILCZY od 12 min" for label in reports.LABELS.values()),
        "Rachunek: SYMULACJA, kapital 1004.40 USD, saldo 1003.20 [STARE DANE sprzed 12 min]",
        "Otwarte pozycje: brak [STARE DANE sprzed 12 min]",
    ]


@pytest.mark.parametrize(
    ("process", "beat", "words", "trouble"),
    [
        ("trader", "busy", "handel: zajety (szczegol)", False),
        ("trader", "degraded", "handel: dziala czesciowo (szczegol)", True),
        ("trader", "error", "handel: zglasza blad (szczegol)", True),
        ("api", "degraded", "panel: dziala czesciowo (szczegol)", True),
        # the desk trades without the agents, and nobody has to buy a key for them
        ("agents", "degraded", "agenci AI: dziala czesciowo (szczegol)", False),
        ("agents", "error", "agenci AI: zglasza blad (szczegol)", True),
    ],
)
def test_a_process_that_cannot_do_its_work_is_marked(db, ctx, process, beat, words, trouble):
    working(db)
    board.beat(db, process, NOW, status=beat, detail="szczegol", pid=100)
    text = reports.status(ctx, NOW)
    assert words in text
    assert marked(text) == ([f"{words}, znak zycia sprzed 0 s"] if trouble else [])


def test_a_replay_is_an_old_story_and_no_silent_desk(db, ctx):
    past = NOW - timedelta(days=201)
    board.beat(db, "trader", past, pid=100)
    board.post(db, account(source="replay"), past)
    board.post(db, board.PositionsView(rows=[]), past)
    equity(db, past, 1000)
    intent(db, past, net=2.5)
    text = reports.status(ctx, NOW)
    head = "Stan z 18.06.2026 17:00 (czas polski): ODTWARZANIE HISTORII, a nie pracujacy system"
    assert text.splitlines()[0] == head
    assert marked(text) == []
    assert "Rachunek: ODTWARZANIE HISTORII, kapital 1004.40 USD, saldo 1003.20\n" in text
    assert "Dzis: +2.50 USD, transakcje: 1" in text
    assert "znak zycia" not in text


def test_a_time_from_the_future_is_not_fresh(db, ctx):
    working(db, NOW + timedelta(hours=1))
    text = reports.status(ctx, NOW)
    assert "handel: MILCZY" in text
    assert "Nowe pozycje: nie wiadomo" in text


def test_everything_that_holds_trading_back_is_named(db, ctx, tmp_path):
    working(db)
    blocked = board.GateView(mode="DRY_RUN", open=False, blocked_by=["blokada ryzyka", "za godzine NFP"])
    board.post(db, blocked, NOW)
    switches.kill(db, tmp_path, actor="panel", now=NOW, reason="spread oszalal")
    halt(db, "obsuniecie 5 procent")
    text = reports.status(ctx, NOW)
    assert "Nowe pozycje: WSTRZYMANE: blokada ryzyka; za godzine NFP" in text
    _, stop, risk = marked(text)
    assert stop.startswith("Zatrzymanie: ")
    assert "spread oszalal" in stop
    assert risk == "Blokada ryzyka: obsuniecie 5 procent"


def limits(over: str) -> board.RiskView:
    numbers = dict.fromkeys(set(board.RiskView.model_fields) - {"halted", "over"}, 0)
    return board.RiskView.model_validate({"halted": "", "over": over, **numbers})


@pytest.mark.parametrize(
    ("why", "calm"),
    [
        (["strata dnia 11.00"], True),  # that is how a bad day should end
        (["handel automatyczny jest wylaczony"], False),
        (["handel automatyczny jest wylaczony", "strata dnia 11.00"], False),
    ],
)
def test_a_gate_that_is_shut_needs_attention_unless_only_the_day_is_over(db, ctx, why, calm):
    board.post_all(db, (gate(*why), limits(over="strata dnia 11.00")), NOW)
    [line] = [text for text in reports.status(ctx, NOW).splitlines() if "Nowe pozycje" in text]
    assert "WSTRZYMANE" in line
    assert line.startswith(" ") is calm


def test_the_status_says_that_the_desk_plays_for_high_stakes(db, ctx):
    working(db)
    board.post(db, limits(over=""), NOW)
    assert "RYZYKOWNY" not in reports.status(ctx, NOW)
    numbers = {"risky": True, "per_trade": 100, "day_limit": 300}
    board.post(db, limits(over="").model_copy(update=numbers), NOW)
    text = reports.status(ctx, NOW)
    assert "  Ryzyko: TRYB RYZYKOWNY, do 100.00 na transakcje i 300.00 straty dziennie" in text.splitlines()
    assert marked(text) == []


def test_a_halt_of_the_other_mode_is_not_mixed_in(db, ctx):
    working(db)
    halt(db, "obsuniecie 5 procent", mode="DEMO")
    assert "obsuniecie" not in reports.status(ctx, NOW)


def test_open_positions_are_listed_with_their_stop(db, ctx):
    working(db)
    row = board.PositionView(
        intent_id="t1",
        strategy_id="noise-abc123",
        market="XAUUSD",
        symbol="GOLD",
        side=-1,
        volume=0.01,
        entry=3600.1,
        sl=3610.25,
        tp=0.0,
        price=3599.0,
        profit=1.1,
        r=0.1,
        risk=10.15,
        opened=NOW,
        hold_until=NOW,
    )
    other = row.model_copy(update={"side": 1, "sl": 3590.0, "profit": -1.1})
    board.post(db, board.PositionsView(rows=[row, other]), NOW)
    text = reports.status(ctx, NOW)
    assert "Otwarte pozycje: 2\n" in text
    assert "sprzedaz GOLD 0.01 po 3600.1, stop loss 3610.25, wynik +1.10\n" in text
    assert "kupno GOLD 0.01 po 3600.1, stop loss 3590, wynik -1.10\n" in text
    assert "+1.10" in text


def test_an_account_that_is_not_a_demo_account_is_called_out(db, ctx):
    working(db)
    board.post(db, account(source="mt5", is_demo=False), NOW)
    (line,) = marked(reports.status(ctx, NOW))
    assert "TO NIE JEST RACHUNEK DEMO" in line


def test_a_view_of_another_version_is_missing_and_not_an_error(db, ctx):
    working(db)
    with db.write() as con:
        con.execute("UPDATE board SET payload = '{\"nowe_pole\": 1}' WHERE name = 'AccountView'")
    text = reports.status(ctx, NOW)
    assert "Rachunek: brak danych" in text
    assert "handel: pracuje" in text


def test_the_running_day_is_shown_but_not_averaged(db, ctx):
    working(db)
    equity(db, NOW - timedelta(days=1), 1000)
    intent(db, NOW - timedelta(days=1), net=2.0)
    intent(db, NOW, net=10.0)
    text = reports.status(ctx, NOW)
    assert "Dzis: +10.00 USD, transakcje: 1" in text
    assert "20 sesji: +2.00 USD (dopiero 1 sesja)" in text


def test_neither_secrets_nor_account_numbers_are_printed(db, ctx):
    working(db)
    problem(db, f"rachunek 54321 ani 51234567 pod {ALERTS} nie odpowiada")
    assert "rachunek ***21 ani ***67 pod *** nie odpowiada" in reports.status(ctx, NOW)


def test_an_address_typed_with_spaces_is_hidden_as_well(db, ctx, tmp_path):
    secrets = Secrets(alert_url=f" {ALERTS} ", ping_url=f"{PINGS}\t")
    careless = Context(ctx.settings, secrets, db, ctx.store, ctx.clock, tmp_path)
    assert reports.discreet(f"{ALERTS} i {PINGS}.", reports.private(careless)) == "*** i ***."


def test_a_short_account_number_a_key_and_control_characters_are_kept_out():
    text = "konto 4321, klucz sk-ant-tajne7\x1b[2J\r\nkoniec\x00"
    assert reports.discreet(text, ("4321", "sk-ant-tajne7", "")) == "konto ***21, klucz *** [2J \nkoniec "


def test_a_missing_address_for_alarms_is_visible(db, ctx, tmp_path):
    assert "Alarmy na telefon: wlaczone" in reports.status(ctx, NOW)
    bare = Context(ctx.settings, Secrets(), db, ctx.store, ctx.clock, tmp_path)
    assert "BRAK ADRESU" in reports.status(bare, NOW)


# -- wording ---------------------------------------------------------------------------------------


def test_times_are_polish_in_winter_and_in_summer():
    winter, summer = datetime(2027, 1, 5, 23, 30, tzinfo=UTC), datetime(2027, 7, 5, 12, 0, tzinfo=UTC)
    assert reports.local(winter, winter) == "00:30"
    assert reports.local(winter, winter - timedelta(hours=2)) == "06.01 00:30"
    assert reports.local(summer, summer) == "14:00"


@pytest.mark.parametrize(
    ("payload", "text"),
    [
        ({"message": "brak notowan"}, "brak notowan"),
        ({"message": "GOLD: brak notowan", "symbol": "GOLD"}, "GOLD: brak notowan"),
        ({"message": "brak notowan", "symbol": "GOLD"}, "GOLD: brak notowan"),
        (
            {"strategy": "noise-1", "status": "SUSPENDED", "reason": "rozjazd"},
            "noise-1 SUSPENDED: rozjazd",
        ),
        ({"key": "kill", "value": "on", "reason": "spread"}, "kill on: spread"),
        ({"a": 1, "b": None}, "a: 1, b: None"),
        ({}, "system"),
    ],
)
def test_a_journal_entry_becomes_a_sentence_that_names_its_subject(payload, text):
    assert reports.describe(Event(1, NOW, "x", "system", "warning", "", payload)) == text
