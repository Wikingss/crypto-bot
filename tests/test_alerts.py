"""Messages to the owner's phone: every critical event once, no flood, no secrets."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from desk.alerts import LIMIT, PHONE, WINDOW, Address, Alerts
from desk.store.db import Database
from tests.supervisor_doubles import ALERTS, Internet

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)  # 16:00 in Poland


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "desk.db") as database:
        yield database


@pytest.fixture
def internet() -> Internet:
    return Internet()


@pytest.fixture
def alerts(db: Database, internet: Internet) -> Iterator[Alerts]:
    with internet.client() as http:
        yield Alerts(db, http, ALERTS)


def critical(db: Database, text: str, now: datetime = NOW, *, kind: str = "error") -> int:
    return db.log("trader", kind, {"message": text}, now=now, severity="critical")


def death(db: Database, end: str, now: datetime) -> int:
    """Last words of a trader that has ended by an error of the program."""
    text = f"trader zatrzymany przez blad RuntimeError: proba; {end}"
    payload = {"message": text, "traceback": f"Traceback {now}", "open": re.findall("XAUUSD|EURUSD", end)}
    return db.log("trader", "error", payload, now=now, severity="critical")


def test_a_critical_event_reaches_the_phone_once(db, internet, alerts):
    critical(db, "zlecenie bez odpowiedzi", kind="order")
    db.log("trader", "gate", {"message": "zwykle ostrzezenie"}, now=NOW, severity="warning")
    alerts.flush(NOW)
    alerts.flush(NOW + timedelta(seconds=5))
    assert internet.messages == ["16:00 zlecenie bez odpowiedzi"]  # the owner's time, not UTC


def test_events_arrive_in_the_order_in_which_they_happened(db, internet, alerts):
    for text in ("pierwsze", "drugie", "trzecie"):
        critical(db, text)
    alerts.flush(NOW)
    assert [m.rsplit(" ", 1)[-1] for m in internet.messages] == ["pierwsze", "drugie", "trzecie"]


def test_an_alarm_that_comes_while_another_is_being_sent_is_not_lost(db, internet):
    def slow(request: httpx.Request) -> httpx.Response:
        if not internet.requests:
            critical(db, "drugi")
        return internet(request)

    critical(db, "pierwszy")
    with httpx.Client(transport=httpx.MockTransport(slow)) as http:
        alerts = Alerts(db, http, ALERTS)
        for second in (0, 5, 10):
            alerts.flush(NOW + timedelta(seconds=second))
    assert [m.rsplit(" ", 1)[-1] for m in internet.messages] == ["pierwszy", "drugi"]


def test_a_restart_repeats_nothing_and_loses_nothing(db, internet, alerts):
    critical(db, "przed restartem")
    alerts.flush(NOW)
    critical(db, "w czasie restartu")
    with internet.client() as http:
        Alerts(db, http, ALERTS).flush(NOW + timedelta(minutes=1))
    assert ["przed restartem" in m for m in internet.messages] == [True, False]
    assert "w czasie restartu" in internet.messages[1]


def test_the_phone_rings_loudly_only_for_critical_events(db, internet, alerts):
    critical(db, "awaria")
    db.log("supervisor", "system", {"message": "wynik +1.00"}, now=NOW, ref=f"{PHONE}summary:2027-01-05")
    alerts.flush(NOW)
    assert [r.headers.get("Priority") for r in internet.requests] == ["urgent", None]
    assert "wynik +1.00" in internet.messages[1]


@pytest.mark.parametrize(
    "answer", [500, 403, 302, httpx.ConnectError("brak sieci"), httpx.ReadTimeout("cisza")]
)
def test_a_failed_message_is_kept_and_tried_again_after_a_pause(db, internet, alerts, answer):
    critical(db, "wazne")
    internet.answer = answer
    alerts.flush(NOW)
    alerts.flush(NOW + timedelta(seconds=1))
    assert len(internet.requests) == 1  # a dead address must not hold up the supervisor at every step
    internet.answer = 200
    alerts.flush(NOW + timedelta(seconds=30))
    assert len(internet.messages) == 1
    assert "wazne" in internet.messages[0]
    critical(db, "nastepne")
    internet.answer = answer
    alerts.flush(NOW + timedelta(seconds=60))
    alerts.flush(NOW + timedelta(seconds=66))
    assert len(internet.requests) == 4  # another outage begins with a short pause again


def test_a_long_outage_is_followed_by_a_try_at_least_every_five_minutes(db, internet, alerts):
    critical(db, "wazne")
    internet.answer = httpx.ConnectError("brak sieci")
    now = NOW
    for _ in range(12 * 60):  # an hour, one look every five seconds
        alerts.flush(now)
        now += timedelta(seconds=5)
    assert 15 <= len(internet.requests) <= 25
    internet.answer = 200
    alerts.flush(now + timedelta(minutes=5))
    assert len(internet.messages) == 1


def test_an_outage_is_noted_once_and_never_with_the_address(db, internet, alerts):
    critical(db, "wazne")
    internet.answer = httpx.ConnectError(f"cannot reach {ALERTS}")
    for minute in range(0, 60, 5):
        alerts.flush(NOW + timedelta(minutes=minute))
    notes = [e for e in db.events(min_severity="warning") if e.severity == "warning"]
    assert len(notes) == 1
    assert "ConnectError" in str(notes[0].payload)
    internet.answer = 200
    alerts.flush(NOW + timedelta(hours=1))
    assert "znowu" in str(db.events(limit=1)[0].payload)
    assert not any("tajny" in str(e.payload) for e in db.events())


def test_an_address_that_never_works_is_in_the_summary_of_every_day(db, internet):
    """A mistyped address of the outside guard was told on the first evening only."""
    internet.answer = httpx.ConnectError("no such host")
    with internet.client() as http:
        guard = Address(db, http, "https://ping.example/pomylka", "straznik")
        for minute in range(0, 3 * 24 * 60, 5):
            guard.attempt(NOW + timedelta(minutes=minute), "GET")
        assert [e.ts for e in db.events()] == [NOW + timedelta(days=day) for day in (2, 1, 0)]
        assert {e.severity for e in db.events()} == {"warning"}
        # and a clock that is set back does not silence it for the time it was wrong
        guard.attempt(NOW - timedelta(days=30), "GET")
        assert len(db.events()) == 4
        internet.answer = 200
        for minute in range(5):
            guard.attempt(NOW + timedelta(days=4, minutes=minute), "GET")
    assert ["znowu dochodzi" in str(e.payload) for e in db.events()] == [True, *[False] * 4]


def test_a_flood_is_cut_to_ten_messages_with_one_that_counts_the_rest(db, internet, alerts):
    for number in range(1, 38):
        critical(db, f"awaria numer {number}")
    alerts.flush(NOW)
    assert len(internet.messages) == LIMIT == 10
    assert "awaria numer 9" in internet.messages[8]
    assert "i 28 kolejnych" in internet.messages[9]
    assert "awaria numer 37" in internet.messages[9]  # the latest state is the most useful one
    alerts.flush(NOW + timedelta(seconds=5))
    assert len(internet.messages) == 10


def test_the_last_message_counts_even_two_events(db, internet, alerts):
    for number in range(LIMIT + 1):
        critical(db, f"awaria numer {number}")
    alerts.flush(NOW)
    assert internet.messages[-1] == "i 2 kolejnych, ostatni: 16:00 awaria numer 10"


def test_an_alarm_among_the_counted_ones_still_rings_loudly(db, internet, alerts):
    for number in range(LIMIT + 5):
        critical(db, f"awaria numer {number}")
    db.log("supervisor", "system", {"message": "wynik +1.00"}, now=NOW, ref=f"{PHONE}summary:2027-01-05")
    alerts.flush(NOW)
    assert "wynik +1.00" in internet.messages[-1]
    assert internet.requests[-1].headers["Priority"] == "urgent"


def test_after_a_flood_the_phone_stays_quiet_until_the_window_has_passed(db, internet, alerts):
    now = NOW
    for second in range(0, 1200, 5):  # twenty minutes with a new failure every five seconds
        now = NOW + timedelta(seconds=second)
        critical(db, f"awaria po {second} s", now)
        alerts.flush(now)
    assert len(internet.messages) <= 2 * LIMIT
    alerts.flush(now + WINDOW)
    assert "awaria po 1195 s" in internet.messages[-1]  # nothing is dropped silently


def test_a_trader_that_keeps_dying_rings_with_the_same_words_every_half_an_hour(db, internet, alerts):
    """While something is open it comes back within a minute, and it may end the same way every time."""
    for minute in range(59):
        now = NOW + timedelta(minutes=minute)
        death(db, "NIE UDALO SIE zamknac pozycji: XAUUSD 0.5", now)
        alerts.flush(now)
    assert [m[:5] for m in internet.messages] == ["16:00", "16:30"]
    for end in ("nic nie jest otwarte", "NIE UDALO SIE zamknac pozycji: XAUUSD 0.5"):
        now += timedelta(seconds=20)
        death(db, end, now)
        alerts.flush(now)
    # what was said half an hour ago is news again after an all-clear
    assert [m[:5] for m in internet.messages] == ["16:00", "16:30", "16:58", "16:58"]
    with internet.client() as http:
        Alerts(db, http, ALERTS).flush(now)
    assert len(internet.messages) == 4


def test_a_clock_that_was_set_back_does_not_silence_the_trader(db, internet, alerts):
    for now in (NOW, NOW - timedelta(hours=3)):
        death(db, "NIE UDALO SIE zamknac pozycji: XAUUSD 0.5", now)
        alerts.flush(now)
    assert len(internet.messages) == 2


def test_two_reasons_by_turns_ring_no_more_often_than_one(db, internet, alerts):
    """The same position does not close, and only what the broker says to it is another time different."""
    for minute in range(29):
        now, why = NOW + timedelta(minutes=minute), ("rynek zamkniety", "brak ceny")[minute % 2]
        death(db, f"NIE UDALO SIE zamknac pozycji: XAUUSD 0.5: {why}", now)
        alerts.flush(now)
    assert [m[:5] for m in internet.messages] == ["16:00", "16:01"]


@pytest.mark.parametrize("last", ["an alarm", "another end"])
def test_only_words_that_were_shown_are_known(db, internet, alerts, last):
    """The last message of a flood only counts the others, so the owner has not read those."""
    known, counted = "terminal nie odpowiada: XAUUSD", "NIE UDALO SIE zamknac pozycji: XAUUSD 0.5"
    death(db, known, NOW)
    for number in range(LIMIT - 2):
        critical(db, f"awaria numer {number}")
    alerts.flush(NOW)
    death(db, counted, NOW)
    if last == "an alarm":
        critical(db, "handel: proces zakonczyl sie sam")
    else:
        death(db, "brak pamieci: XAUUSD", NOW)
    alerts.flush(NOW)
    assert "i 2 kolejnych, ostatni" in internet.messages[LIMIT - 1]
    assert counted not in internet.messages[LIMIT - 1]
    later = NOW + WINDOW
    for end in (known, counted):
        death(db, end, later)
        alerts.flush(later)
    assert len(internet.messages) == LIMIT + 1
    assert counted in internet.messages[LIMIT]


def test_a_death_that_could_not_be_told_is_not_forgotten(db, internet, alerts):
    internet.answer = 500
    for minute in range(5):
        now = NOW + timedelta(minutes=minute)
        death(db, "nic nie jest otwarte", now)
        alerts.flush(now)
    internet.answer = 200
    alerts.flush(now + timedelta(minutes=5))
    [message] = internet.messages
    assert message.startswith("16:00")


def test_any_other_alarm_rings_again_although_the_words_are_the_same(db, internet, alerts):
    for minute in (0, 5):
        now = NOW + timedelta(minutes=minute)
        critical(db, "pozycja nie jest jeszcze zamknieta", now)
        alerts.flush(now)
    assert len(internet.messages) == 2


@pytest.mark.parametrize("trouble", ["a flood", "a dead address"])
def test_the_last_message_of_all_waits_for_nothing_and_says_everything(db, internet, alerts, trouble):
    """Nobody sends anything after it before the next start. The newest words come first: it has an end."""
    if trouble == "a flood":
        for number in range(LIMIT):
            critical(db, f"awaria numer {number}")
    else:
        internet.answer = 500
        critical(db, "awaria numer 9")
    alerts.flush(NOW)
    internet.answer = 200
    now, before = NOW + timedelta(seconds=1), len(internet.messages)
    critical(db, "trader zatrzymany", now)
    critical(db, "na rachunku demo sa otwarte pozycje", now)
    assert alerts.flush(now, last=True)
    [message] = internet.messages[before:]
    said = ["na rachunku demo sa otwarte pozycje", "trader zatrzymany"]
    if trouble == "a dead address":
        said.append("awaria numer 9")
    assert message.splitlines() == [f"16:00 {text}" for text in said]


def test_the_last_words_say_whether_they_have_left(db, internet, alerts):
    critical(db, "na rachunku demo sa otwarte pozycje")
    internet.answer = 503
    assert not alerts.flush(NOW, last=True)
    internet.answer = 200
    assert alerts.flush(NOW, last=True)
    assert len(internet.messages) == 1
    assert alerts.flush(NOW, last=True)  # nothing waits any more
    assert len(internet.messages) == 1


def test_the_limit_survives_a_restart(db, internet, alerts):
    for number in range(LIMIT):
        critical(db, f"numer {number}")
    alerts.flush(NOW)
    critical(db, "po restarcie")
    with internet.client() as http:
        restarted = Alerts(db, http, ALERTS)
        restarted.flush(NOW + timedelta(minutes=1))
        assert len(internet.messages) == LIMIT
        restarted.flush(NOW + WINDOW)
    assert "po restarcie" in internet.messages[-1]


def test_a_clock_that_was_set_back_does_not_silence_the_phone(db, internet, alerts):
    for number in range(LIMIT):
        critical(db, f"numer {number}")
    alerts.flush(NOW)
    critical(db, "po zmianie zegara", NOW - timedelta(hours=2))
    alerts.flush(NOW - timedelta(hours=2))
    assert "po zmianie zegara" in internet.messages[-1]


def test_without_an_address_nothing_is_sent_and_old_events_do_not_come_back_later(db, internet):
    critical(db, "sprzed wpisania adresu")
    with internet.client() as http:
        silent = Alerts(db, http, "")
        assert silent.flush(NOW)
        assert silent.say("cokolwiek") is False
        assert internet.requests == []
        critical(db, "swieze")
        Alerts(db, http, ALERTS).flush(NOW)
    assert len(internet.messages) == 1
    assert "swieze" in internet.messages[0]


def test_the_position_is_no_event_of_its_own(db, internet, alerts):
    critical(db, "awaria")
    before = len(db.events())
    alerts.flush(NOW)
    assert len(db.events()) == before  # otherwise every message would add a warning to the panel
    assert db.verify_journal() == before
    noted = db.query("SELECT ts FROM controls WHERE key = 'alerts'")[0]["ts"]
    alerts.flush(NOW + timedelta(seconds=5))
    (again,) = db.query("SELECT ts FROM controls WHERE key = 'alerts'")
    assert again["ts"] == noted  # no writing every few seconds when nothing has happened


def test_a_damaged_position_means_send_again_rather_than_stay_silent(db, internet, alerts):
    critical(db, "awaria")
    with db.write() as con:
        con.execute("INSERT INTO controls(key, value, ts, actor) VALUES ('alerts', 'x{', 'x', 'x')")
    alerts.flush(NOW)
    assert len(internet.messages) == 1


@pytest.mark.parametrize("outage_before", [False, True])
def test_a_database_that_refuses_writing_does_not_repeat_messages(
    db, internet, alerts, tmp_path, outage_before
):
    critical(db, "awaria")
    if outage_before:
        internet.answer = 500
        alerts.flush(NOW - timedelta(minutes=1))
        internet.answer = 200
    db.patience = 0.01
    other = sqlite3.connect(tmp_path / "desk.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        for second in range(3):
            with pytest.raises(sqlite3.OperationalError):
                alerts.flush(NOW + timedelta(seconds=second))
        assert len(internet.messages) == 1
    finally:
        other.execute("ROLLBACK")
        other.close()
    alerts.flush(NOW + timedelta(seconds=4))
    with internet.client() as http:
        Alerts(db, http, ALERTS).flush(NOW + timedelta(seconds=5))
    assert len(internet.messages) == 1
    critical(db, "nastepna")
    alerts.flush(NOW + timedelta(seconds=6))
    notes = [e.payload["message"] for e in db.events() if e.actor == "supervisor"]
    assert sum("znowu dochodzi" in n for n in notes) == outage_before  # late, but noted


def test_secrets_and_account_numbers_never_leave(db, internet):
    with internet.client() as http:
        careful = Alerts(db, http, ALERTS, hide=("sk-ant-bardzo-tajne", "91234"))
        critical(db, f"klucz sk-ant-bardzo-tajne, adres {ALERTS}, konto 91234, inne konto 51234567")
        careful.flush(NOW)
    (message,) = internet.messages
    assert "tajn" not in message
    assert "91234" not in message
    assert "51234567" not in message
    assert "***67" in message


def test_prices_amounts_and_times_are_not_mistaken_for_account_numbers(db, internet, alerts):
    text = "cena 43250.55, kapital 1000000.25, o 2027-01-05T15:00:00.123456, strategia noise-123456"
    critical(db, text)
    alerts.flush(NOW)
    assert text in internet.messages[0]


def test_a_text_without_end_or_with_control_characters_becomes_a_short_line(db, internet, alerts):
    assert alerts.say("a\x00b\x1b[31m\r\n" + "x" * 10_000) is True
    (message,) = internet.messages
    assert len(message.encode()) < 2000
    assert "\x00" not in message
    assert "\x1b" not in message


def test_the_longest_summary_of_a_day_arrives_whole(db, internet, alerts):
    summary = "Wynik dnia: -10.25\n" * 78  # 1482 characters
    critical(db, summary)
    alerts.flush(NOW)
    assert summary.strip() in internet.messages[0]


def test_an_event_without_a_message_shows_its_fields(db, internet, alerts):
    db.log("collector", "instrument", {"symbol": "GOLD", "field": "volume_min"}, now=NOW, severity="critical")
    alerts.flush(NOW)
    assert "GOLD" in internet.messages[0]
    assert "volume_min" in internet.messages[0]


def test_spaces_around_the_address_do_no_harm(db, internet):
    with internet.client() as http:
        assert Alerts(db, http, f" {ALERTS}\n").say("proba") is True
    assert str(internet.requests[0].url) == ALERTS


def test_a_service_that_never_answers_does_not_hold_up_the_desk(db, internet):
    with httpx.Client(transport=httpx.MockTransport(internet), timeout=None) as http:
        Alerts(db, http, ALERTS).say("proba")
    assert all(0 < limit <= 10 for limit in internet.requests[0].extensions["timeout"].values())


@pytest.mark.parametrize("address", ["ntfy.sh/temat", "https//ntfy.sh/x", "http://\x00zle/"])
def test_a_mistyped_address_is_a_failure_and_not_a_crash(db, address):
    # the real client refuses these before it connects anywhere
    with httpx.Client(trust_env=False) as http:
        broken = Alerts(db, http, address)
        critical(db, "awaria")
        broken.flush(NOW)
        assert broken.say("proba") is False
    assert "nie dochodzi" in str(db.events(limit=1)[0].payload)


def test_an_event_that_waited_shows_its_day(db, internet, alerts):
    critical(db, "awaria przed weekendem", NOW - timedelta(days=3))
    alerts.flush(NOW)
    assert "02.01" in internet.messages[0]
