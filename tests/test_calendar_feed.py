"""The calendar: the program's own list decides, two outside sources can only add caution.

The files in `samples/` were recorded on 2026-12-22 and shortened; every other answer is made up here to
play a source that is late, wrong, broken or hostile.
"""

from __future__ import annotations

import gzip
import json
import re
import tracemalloc
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from desk import calendar_feed
from desk.store.db import Database, iso, parse

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
FOREXFACTORY = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FED = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
SAMPLES = Path(__file__).parent / "samples"

type Answer = httpx.Response | Exception


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


class Body(httpx.SyncByteStream):
    """Bytes as they arrive from a network: in pieces, and the transfer may break or crawl."""

    def __init__(self, *pieces: bytes | Exception, wait: Callable[[], None] = lambda: None) -> None:
        self.pieces, self.wait = pieces, wait

    def __iter__(self) -> Iterator[bytes]:
        for piece in self.pieces:
            self.wait()
            if isinstance(piece, Exception):
                raise piece
            yield piece


def ok(*pieces: bytes | Exception, **more: Callable[[], None]) -> httpx.Response:
    return httpx.Response(200, stream=Body(*pieces, **more))


class Web:
    """The two addresses as the desk sees them; anything else does not exist."""

    def __init__(self) -> None:
        self.answers: dict[str, Callable[[], Answer]] = {
            FOREXFACTORY: lambda: ok((SAMPLES / "forexfactory_week.json").read_bytes()),
            FED: lambda: ok((SAMPLES / "fed_calendar.html").read_bytes()),
        }
        self.asked: list[httpx.Request] = []
        self.client = httpx.Client(transport=httpx.MockTransport(self._serve), follow_redirects=True)

    def _serve(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        answer = self.answers[str(request.url)]()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def count(self, url: str) -> int:
        return sum(str(r.url) == url for r in self.asked)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "desk.db") as database:
        yield database


@pytest.fixture
def web() -> Iterator[Web]:
    web = Web()
    with web.client:
        yield web


def offline(web: Web) -> None:
    for url in web.answers:
        web.answers[url] = lambda: httpx.ConnectError("no route")


def quiet(db: Database, source: str = "official") -> list[tuple[str, datetime, datetime]]:
    rows = db.query("SELECT * FROM blackouts WHERE source = ? ORDER BY start", (source,))
    return [(r["reason"], parse(r["start"]), parse(r["stop"])) for r in rows]


# -- the program's own list --------------------------------------------------------------------------


def test_the_official_releases_of_the_next_400_days_are_in_the_calendar_even_without_a_network(db, web):
    offline(web)
    calendar_feed.refresh(db, web.client, NOW)
    events = calendar_feed.upcoming(db, NOW, timedelta(days=400))
    assert {e.source for e in events} == {"official"}
    assert [(e.time, e.country, e.impact) for e in events[:4]] == [
        (utc(2027, 1, 8, 13, 30), "USD", "High"),
        (utc(2027, 1, 13, 13, 30), "USD", "High"),
        (utc(2027, 1, 27, 19, 0), "USD", "High"),
        (utc(2027, 2, 5, 13, 30), "USD", "High"),
    ]
    for event, name in zip(events, ("NFP", "CPI", "FOMC", "NFP"), strict=False):
        assert name in event.title
    assert len(events) == 32  # twelve jobs reports, twelve price reports and eight Fed meetings of 2027


def test_quiet_windows_exist_only_for_official_releases_of_the_next_60_days(db, web):
    calendar_feed.refresh(db, web.client, NOW)
    assert quiet(db) == [
        ("NFP", utc(2027, 1, 8, 12, 30), utc(2027, 1, 8, 14, 0)),
        ("CPI", utc(2027, 1, 13, 12, 30), utc(2027, 1, 13, 14, 0)),
        ("FOMC", utc(2027, 1, 27, 18, 0), utc(2027, 1, 27, 20, 30)),
        ("NFP", utc(2027, 2, 5, 12, 30), utc(2027, 2, 5, 14, 0)),
        ("CPI", utc(2027, 2, 11, 12, 30), utc(2027, 2, 11, 14, 0)),
    ]
    rows = db.query("SELECT DISTINCT symbols FROM blackouts")
    assert [r["symbols"] for r in rows] == [""]  # no names: every market, as the panel reads it
    # other important events of the week are shown, but only the three releases stop the trading
    assert db.one("SELECT COUNT(*) AS n FROM blackouts")["n"] == 5


def test_refreshing_again_adds_nothing_twice(db, web):
    calendar_feed.refresh(db, web.client, NOW)
    calendar_feed.refresh(db, web.client, NOW + timedelta(hours=6))
    assert len(quiet(db)) == 5
    assert len(calendar_feed.upcoming(db, NOW, timedelta(days=400))) == 36


def test_a_window_that_has_begun_is_still_added(db, web):
    begun = utc(2027, 1, 8, 13, 50)  # the desk is started twenty minutes after the jobs report
    calendar_feed.refresh(db, web.client, begun)
    assert quiet(db)[0] == ("NFP", utc(2027, 1, 8, 12, 30), utc(2027, 1, 8, 14, 0))
    calendar_feed.refresh(db, web.client, begun + timedelta(minutes=10))
    assert calendar_feed.upcoming(db, begun, timedelta(days=7))[0].time == utc(2027, 1, 13, 13, 30)


def test_the_calendar_never_looks_fresher_than_its_last_download(db, web):
    calendar_feed.refresh(db, web.client, NOW)
    offline(web)
    calendar_feed.refresh(db, web.client, NOW + timedelta(days=2))
    assert db.one("SELECT MAX(fetched) AS ts FROM calendar")["ts"] == iso(NOW)
    assert {e.fetched for e in calendar_feed.upcoming(db, NOW, timedelta(days=400))} == {NOW}


def test_a_release_that_left_the_list_leaves_the_calendar(db, web):
    old = {"id": "x", "ts": iso(utc(2027, 1, 15, 13, 30)), "country": "USD", "title": "NFP"}
    db.insert("calendar", old | {"impact": "High", "source": "official", "fetched": iso(NOW)})
    calendar_feed.refresh(db, web.client, NOW)
    times = [e.time for e in calendar_feed.upcoming(db, NOW, timedelta(days=60)) if e.source == "official"]
    assert utc(2027, 1, 15, 13, 30) not in times
    assert utc(2027, 1, 8, 13, 30) in times


# -- ForexFactory --------------------------------------------------------------------------------------


def week(*events: tuple[str, str], country: str = "USD", impact: str = "High") -> bytes:
    """A weekly file in ForexFactory's format with (title, New York time) entries."""
    items = [{"title": t, "country": country, "date": d, "impact": impact, "forecast": ""} for t, d in events]
    return json.dumps(items).encode()


def attempts(db: Database, source: str) -> list[tuple[str, str]]:
    """Severity and sentence of every noted download, newest first."""
    return [(e.severity, e.payload["message"]) for e in db.events(kind="calendar", ref=source)]


def outside(db: Database, now: datetime = NOW) -> list[tuple[datetime, str, str]]:
    events = calendar_feed.upcoming(db, now, timedelta(days=30))
    return [(e.time, e.country, e.title) for e in events if e.source == "forexfactory"]


def test_this_weeks_important_events_are_added_from_forexfactory(db, web):
    assert calendar_feed.refresh(db, web.client, NOW) == []
    assert outside(db) == [
        (utc(2026, 12, 23, 13, 30), "USD", "Core PCE Price Index m/m"),
        (utc(2026, 12, 23, 13, 30), "USD", "Final GDP q/q"),
        (utc(2026, 12, 23, 13, 30), "CAD", "GDP m/m"),
        (utc(2026, 12, 24, 1, 5), "JPY", "BOJ Gov Ueda Speaks"),
    ]
    event = calendar_feed.upcoming(db, NOW, timedelta(days=2))[0]
    assert (event.impact, event.fetched) == ("High", NOW)
    ((severity, message),) = attempts(db, "forexfactory")
    assert severity == "info"
    assert "20.12.2026" in message  # the week it covers


def test_the_desk_says_who_it_is_and_nothing_more(db, web):
    calendar_feed.refresh(db, web.client, NOW)
    asked = {str(r.url): r for r in web.asked}
    assert set(asked) == {FOREXFACTORY, FED}
    for request in web.asked:
        assert request.method == "GET"
        assert request.headers["user-agent"] == "desk-calendar/0.1"
        assert set(request.headers) == {"host", "accept", "accept-encoding", "connection", "user-agent"}
        assert set(request.extensions["timeout"].values()) == {5.0}


def test_forexfactory_is_asked_at_most_once_an_hour_even_after_a_restart(db, web):
    for minutes in (0, 1, 59):
        calendar_feed.refresh(db, web.client, NOW + timedelta(minutes=minutes))
    assert web.count(FOREXFACTORY) == 1
    calendar_feed.refresh(db, web.client, NOW + timedelta(minutes=60))
    assert web.count(FOREXFACTORY) == 2


def test_a_clock_that_was_set_back_does_not_silence_the_downloads(db, web):
    calendar_feed.refresh(db, web.client, NOW + timedelta(days=900))
    web.asked.clear()
    calendar_feed.refresh(db, web.client, NOW)
    assert web.count(FOREXFACTORY) == 1


def test_a_newer_file_replaces_the_whole_week_and_only_that_week(db, web):
    calendar_feed.refresh(db, web.client, NOW)
    moved = [("Final GDP q/q", "2026-12-24T08:30:00-05:00")]
    web.answers[FOREXFACTORY] = lambda: ok(week(*moved))
    calendar_feed.refresh(db, web.client, NOW + timedelta(hours=6))
    assert outside(db) == [(utc(2026, 12, 24, 13, 30), "USD", "Final GDP q/q")]
    next_week = utc(2026, 12, 28, 6)
    web.answers[FOREXFACTORY] = lambda: ok(week(("ISM Manufacturing PMI", "2026-12-30T10:00:00-05:00")))
    calendar_feed.refresh(db, web.client, next_week)
    assert len(outside(db)) == 2


@pytest.mark.parametrize("now", [utc(2026, 12, 18, 6), utc(2026, 12, 27, 23)], ids=["Friday", "Sunday"])
def test_a_file_that_changes_early_or_late_at_the_weekend_is_no_failure(db, web, now):
    assert calendar_feed.refresh(db, web.client, now) == []
    assert [severity for severity, _ in attempts(db, "forexfactory")] == ["info"]


def test_an_odd_entry_neither_moves_the_week_nor_gets_in(db, web):
    web.answers[FOREXFACTORY] = lambda: ok(
        week(
            ("Written on another day", "2026-12-10T08:30:00-05:00"),
            ("Final GDP q/q", "2026-12-23T08:30:00-05:00"),
            ("Durable Goods Orders m/m", "2026-12-24T08:30:00-05:00"),
            ("Pending Home Sales m/m", "2026-12-30T10:00:00-05:00"),
        )
    )
    assert calendar_feed.refresh(db, web.client, NOW) == []
    rows = db.query("SELECT title FROM calendar WHERE source = 'forexfactory' ORDER BY ts")
    assert [r["title"] for r in rows] == ["Final GDP q/q", "Durable Goods Orders m/m"]


def test_the_sources_time_offset_is_respected_in_summer(db, web):
    summer = utc(2027, 7, 6, 12)
    web.answers[FOREXFACTORY] = lambda: ok(week(("ISM Services PMI", "2027-07-06T10:00:00-04:00")))
    calendar_feed.refresh(db, web.client, summer)
    assert outside(db, summer) == [(utc(2027, 7, 6, 14, 0), "USD", "ISM Services PMI")]


# -- a source that fails -------------------------------------------------------------------------------

REFUSAL = b"<!DOCTYPE html><html><head><title>Request Denied</title></head><body>wait</body></html>"

BROKEN: dict[str, Callable[[], Answer]] = {
    "no connection": lambda: httpx.ConnectError("no route"),
    "no answer in time": lambda: httpx.ReadTimeout("slow"),
    "breaks off": lambda: ok(b'[{"title": "CPI', httpx.ReadError("gone")),
    "server error": lambda: httpx.Response(500, stream=Body(b"[]")),
    "redirect elsewhere": lambda: httpx.Response(302, headers={"location": "https://x.test/"}, stream=Body()),
    "error page with status 200": lambda: ok(REFUSAL),
    "nothing": lambda: ok(b""),
    "too large": lambda: ok(*[b" " * 65_536] * 40),
    "compressed bomb": lambda: httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=Body(gzip.compress(b" " * 5_000_000))
    ),
}
BROKEN_JSON: dict[str, Callable[[], Answer]] = {
    "empty list": lambda: ok(b"[]"),
    "not a list": lambda: ok(b'{"title": "CPI m/m"}'),
    "only a number": lambda: ok(b"7"),
    "list of something else": lambda: ok(b'["CPI m/m", 7, null, {}, {"title": 5}, []]'),
    "nested without end": lambda: ok(b"[" * 200_000),
    "wrong encoding": lambda: ok(b"\xff\xfe\x00["),
    "monstrous number": lambda: ok(b"[" + b"9" * 10_000 + b"]"),
    "file of last week": lambda: ok(week(("CPI m/m", "2026-12-16T08:30:00-05:00"))),
    "thousands of entries": lambda: ok(week(*[("CPI m/m", "2026-12-23T08:30:00-05:00")] * 5000)),
    "file of another year": lambda: ok(week(("CPI m/m", "2027-12-22T08:30:00-05:00"))),
    "time without offset": lambda: ok(week(("CPI m/m", "2026-12-23T08:30:00"))),
    "no time at all": lambda: ok(week(("CPI m/m", "Tentative"))),
    "beginning of time": lambda: ok(week(("CPI m/m", "0001-01-01T12:00:00+00:00"))),
    "before the beginning": lambda: ok(week(("CPI m/m", "0001-01-01T00:00:00+14:00"))),
    "end of time": lambda: ok(week(("CPI m/m", "9999-12-31T12:00:00+00:00"))),
    "after the end": lambda: ok(week(("CPI m/m", "9999-12-31T23:59:59-12:00"))),
}
BROKEN_PAGE: dict[str, Callable[[], Answer]] = {
    "page without meetings": lambda: ok(b"<html><body><h4>2027 FOMC Meetings</h4></body></html>"),
    "meetings without a year": lambda: ok(
        b'<div class="fomc-meeting__month"><strong>March</strong></div>'
        b'<div class="fomc-meeting__date">16-17*</div>'
    ),
}


@pytest.mark.parametrize("name", [*BROKEN, *BROKEN_JSON])
def test_a_broken_forexfactory_answer_leaves_the_data_and_a_warning(db, web, name):
    calendar_feed.refresh(db, web.client, NOW)
    before = calendar_feed.upcoming(db, NOW, timedelta(days=400))
    web.answers[FOREXFACTORY] = (BROKEN | BROKEN_JSON)[name]
    problems = calendar_feed.refresh(db, web.client, NOW + timedelta(hours=1))
    assert calendar_feed.upcoming(db, NOW, timedelta(days=400)) == before
    severity, message = attempts(db, "forexfactory")[0]
    assert severity == "warning"
    assert "ForexFactory" in message
    assert message.isascii()
    assert problems == [message]


@pytest.mark.parametrize("name", [*BROKEN, *BROKEN_PAGE])
def test_a_broken_fed_page_leaves_a_warning_and_changes_nothing(db, web, name):
    web.answers[FED] = (BROKEN | BROKEN_PAGE)[name]
    problems = calendar_feed.refresh(db, web.client, NOW)
    severity, message = attempts(db, "fed")[0]
    assert severity == "warning"
    assert "Fed" in message
    assert problems == [message]
    assert [reason for reason, *_ in quiet(db)] == ["NFP", "CPI", "FOMC", "NFP", "CPI"]


def test_a_failure_stays_a_problem_until_the_next_good_download(db, web):
    web.answers[FOREXFACTORY] = BROKEN["server error"]
    first = calendar_feed.refresh(db, web.client, NOW)
    assert "500" in first[0]
    assert calendar_feed.refresh(db, web.client, NOW + timedelta(minutes=30)) == first
    assert web.count(FOREXFACTORY) == 1
    web.answers[FOREXFACTORY] = Web().answers[FOREXFACTORY]
    assert calendar_feed.refresh(db, web.client, NOW + timedelta(hours=1)) == []


def test_a_download_ends_after_the_size_limit(db, web):
    pieces = 0

    def count() -> None:
        nonlocal pieces
        pieces += 1

    web.answers[FOREXFACTORY] = lambda: ok(*[b" " * 65_536] * 1000, wait=count)
    calendar_feed.refresh(db, web.client, NOW)
    assert pieces <= 2 * 1024 * 1024 // 65_536 + 1
    assert "2 MB" in attempts(db, "forexfactory")[0][1]


def test_a_small_answer_that_unpacks_to_a_huge_one_costs_no_memory(db, web):
    bomb = gzip.compress(b" " * 60_000_000)
    assert len(bomb) < 100_000
    web.answers[FOREXFACTORY] = lambda: httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=Body(bomb)
    )
    tracemalloc.start()
    calendar_feed.refresh(db, web.client, NOW)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 10_000_000
    assert web.asked[0].headers["accept-encoding"] == "identity"  # and nobody asked for it


def test_a_trickling_download_ends_after_twenty_seconds(db, web):
    seconds = 0.0

    def crawl() -> None:
        nonlocal seconds
        seconds += 4.0  # each piece arrives before the time limit of a single wait

    web.answers[FOREXFACTORY] = lambda: ok(*[b" "] * 1000, wait=crawl)
    calendar_feed.refresh(db, web.client, NOW, timer=lambda: seconds)
    assert seconds <= 20
    assert "za dlugo" in attempts(db, "forexfactory")[0][1]


@pytest.mark.parametrize(
    ("header", "pause"),
    [
        ("7200", timedelta(hours=2)),
        ("Tue, 22 Dec 2026 15:00:00 GMT", timedelta(hours=3)),
        ("60", timedelta(hours=1)),  # never sooner than the usual pause
        ("Mon, 21 Dec 2026 15:00:00 GMT", timedelta(hours=1)),
        ("soon", timedelta(hours=1)),
        ("-5", timedelta(hours=1)),
        ("9" * 5000, timedelta(days=7)),  # nobody waits forever because of one odd answer
        ("Fri, 31 Dec 9999 23:59:59 GMT", timedelta(days=7)),
    ],
)
@pytest.mark.parametrize("status", [429, 503])
def test_a_request_to_wait_is_honoured(db, web, status, header, pause):
    web.answers[FOREXFACTORY] = lambda: httpx.Response(
        status, headers={"retry-after": header}, stream=Body(REFUSAL)
    )
    calendar_feed.refresh(db, web.client, NOW)
    assert f"kalendarza nie pobrano (kod {status})," in attempts(db, "forexfactory")[0][1]
    calendar_feed.refresh(db, web.client, NOW + pause - timedelta(seconds=1))
    assert web.count(FOREXFACTORY) == 1
    calendar_feed.refresh(db, web.client, NOW + pause)
    assert web.count(FOREXFACTORY) == 2


# -- hostile text --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("Fed\u200b Chair\u202e Speaks\u2066", "Fed Chair Speaks"),
        ("first\r\nsecond\tthird\u2028fourth\x00\x1b[31m", "first second third fourth[31m"),
        ("\ufeffGDP\u00ad q/q\U000e0041\U000e0100\u3164\ufe0f", "GDP q/q"),
        ("broken \ud800 half", "broken half"),
        ("Zażółć gęślą jaźń 日本", "Zażółć gęślą jaźń 日本"),
        ("<b>CPI</b> &amp; <script>x()</script>", "<b>CPI</b> &amp; <script>x()</script>"),  # text stays text
        ("x" * 5000, "x" * 200),
        ("\u200b" * 5000 + "GDP", "GDP"),
    ],
)
def test_titles_lose_what_nobody_can_see(db, web, raw, shown):
    web.answers[FOREXFACTORY] = lambda: ok(week((raw, "2026-12-23T08:30:00-05:00")))
    calendar_feed.refresh(db, web.client, NOW)
    assert [title for _, _, title in outside(db)] == [shown]


def test_an_entry_without_a_visible_title_or_country_is_no_entry(db, web):
    when = "2026-12-23T08:30:00-05:00"
    items = json.loads(week(("\u200b\u3164 ", when), ("GDP q/q", when), ("GDP m/m", when)))
    items[2]["country"] = "\u200b"
    web.answers[FOREXFACTORY] = lambda: ok(json.dumps(items).encode())
    calendar_feed.refresh(db, web.client, NOW)
    assert [title for _, _, title in outside(db)] == ["GDP q/q"]


def test_the_country_is_cleaned_and_short_as_well(db, web):
    entry = ("GDP q/q", "2026-12-23T08:30:00-05:00")
    web.answers[FOREXFACTORY] = lambda: ok(week(entry, country="U\u200bSD\n" + "!" * 5000))
    calendar_feed.refresh(db, web.client, NOW)
    ((_, country, _),) = outside(db)
    assert country == "USD !!!!"


# -- two sources that disagree -------------------------------------------------------------------------
# The recorded week has none of the three releases, so these weeks are written in its format.

JOBS = "Non-Farm Employment Change"
MONDAY = utc(2027, 1, 4, 12)  # the week of the jobs report of Friday, 8 January, 13:30 UTC


def alarms(db: Database) -> list[str]:
    return [e.payload["message"] for e in db.events(kind="calendar", min_severity="critical")]


def says(web: Web, *events: tuple[str, str], country: str = "USD", impact: str = "High") -> None:
    web.answers[FOREXFACTORY] = lambda: ok(week(*events, country=country, impact=impact))


def test_agreeing_sources_raise_no_alarm(db, web):
    says(
        web,
        ("ADP Non-Farm Employment Change", "2027-01-06T08:15:00-05:00"),
        ("FOMC Meeting Minutes", "2027-01-06T14:00:00-05:00"),
        (JOBS, "2027-01-08T08:30:00-05:00"),
        ("Unemployment Rate", "2027-01-08T08:30:00-05:00"),
    )
    assert calendar_feed.refresh(db, web.client, MONDAY) == []
    assert alarms(db) == []
    assert quiet(db, "forexfactory") == []


@pytest.mark.parametrize(
    ("given", "shown", "window"),
    [
        ("2027-01-07T08:30:00-05:00", "07.01.2027 14:30", (utc(2027, 1, 7, 12, 30), utc(2027, 1, 7, 14, 0))),
        ("2027-01-08T10:00:00-05:00", "08.01.2027 16:00", (utc(2027, 1, 8, 14, 0), utc(2027, 1, 8, 15, 30))),
    ],
)
def test_another_day_or_hour_is_an_alarm_and_closes_both_times(db, web, given, shown, window):
    says(web, (JOBS, given))
    (problem,) = calendar_feed.refresh(db, web.client, MONDAY)
    assert "NFP" in problem
    assert "08.01.2027 14:30" in problem  # the program's date, in Polish time
    assert shown in problem
    assert problem.isascii()
    assert alarms(db) == [problem]
    assert quiet(db)[0] == ("NFP", utc(2027, 1, 8, 12, 30), utc(2027, 1, 8, 14, 0))
    assert quiet(db, "forexfactory") == [("NFP wedlug ForexFactory", *window)]


def test_prices_that_move_by_a_day_without_a_word_are_an_alarm_and_close_both_days(db, web):
    monday, core = utc(2027, 1, 11, 12), "Core CPI m/m"
    says(web, ("CPI m/m", "2027-01-13T08:30:00-05:00"), (core, "2027-01-13T08:30:00-05:00"))
    assert calendar_feed.refresh(db, web.client, monday) == []
    says(web, ("CPI m/m", "2027-01-14T08:30:00-05:00"), (core, "2027-01-14T08:30:00-05:00"))
    (problem,) = calendar_feed.refresh(db, web.client, monday + timedelta(hours=6))
    assert problem == (
        "Rozne terminy CPI (czas polski): kalendarz programu: 13.01.2027 14:30;"
        " ForexFactory: 14.01.2027 14:30. W tych terminach system nie otwiera pozycji"
    )
    assert alarms(db) == [problem]
    assert ("CPI", utc(2027, 1, 13, 12, 30), utc(2027, 1, 13, 14, 0)) in quiet(db)
    assert quiet(db, "forexfactory") == [
        ("CPI wedlug ForexFactory", utc(2027, 1, 14, 12, 30), utc(2027, 1, 14, 14, 0))
    ]


def test_a_release_that_only_the_program_knows_is_an_alarm_and_stays_closed(db, web):
    says(web, ("ISM Services PMI", "2027-01-06T10:00:00-05:00"))
    (problem,) = calendar_feed.refresh(db, web.client, MONDAY)
    assert "NFP" in problem
    assert "ForexFactory: brak" in problem
    assert alarms(db) == [problem]
    assert quiet(db)[0][0] == "NFP"


def test_a_release_that_only_forexfactory_knows_is_an_alarm_and_closes_its_time(db, web):
    right = (JOBS, "2027-01-08T08:30:00-05:00")
    says(web, right, ("Core C\u200bPI m/m", "2027-01-06T08:30:00-05:00"), impact="Medium")
    (problem,) = calendar_feed.refresh(db, web.client, MONDAY)
    assert "CPI" in problem
    assert "06.01.2027 14:30" in problem
    assert quiet(db, "forexfactory") == [
        ("CPI wedlug ForexFactory", utc(2027, 1, 6, 12, 30), utc(2027, 1, 6, 14, 0))
    ]


def test_the_fed_decision_is_compared_too(db, web):
    when = "2027-01-27T14:00:00-05:00"
    says(web, ("Federal Funds Rate", when), ("FOMC Statement", when))
    assert calendar_feed.refresh(db, web.client, utc(2027, 1, 25, 12)) == []
    says(web, ("Federal Funds Rate", "2027-01-26T14:00:00-05:00"))
    (problem,) = calendar_feed.refresh(db, web.client, utc(2027, 1, 25, 18))
    assert "FOMC" in problem
    assert quiet(db, "forexfactory") == [
        ("FOMC wedlug ForexFactory", utc(2027, 1, 26, 18, 0), utc(2027, 1, 26, 20, 30))
    ]


def test_prices_of_another_country_are_not_the_us_release(db, web):
    right = [(JOBS, "2027-01-08T08:30:00-05:00"), ("CPI m/m", "2027-01-06T08:30:00-05:00")]
    items = json.loads(week(*right))
    items[1]["country"] = "CAD"
    web.answers[FOREXFACTORY] = lambda: ok(json.dumps(items).encode())
    assert calendar_feed.refresh(db, web.client, MONDAY) == []


def test_the_same_alarm_rings_once_a_day_and_stays_a_problem(db, web):
    says(web, (JOBS, "2027-01-07T08:30:00-05:00"))
    first = calendar_feed.refresh(db, web.client, MONDAY)
    assert len(first) == 1
    for hours in (1, 6, 12, 23):
        assert calendar_feed.refresh(db, web.client, MONDAY + timedelta(hours=hours)) == first
    assert alarms(db) == first
    calendar_feed.refresh(db, web.client, MONDAY + timedelta(hours=24))
    assert alarms(db) == first * 2


def test_a_difference_is_not_forgotten_while_the_source_is_down(db, web):
    says(web, (JOBS, "2027-01-07T08:30:00-05:00"))
    (difference,) = calendar_feed.refresh(db, web.client, MONDAY)
    offline(web)
    problems = calendar_feed.refresh(db, web.client, MONDAY + timedelta(hours=6))
    assert problems[0] == difference
    assert len(problems) == 2


def test_a_difference_ends_when_all_its_times_are_over(db, web):
    says(web, (JOBS, "2027-01-07T08:30:00-05:00"))
    first = calendar_feed.refresh(db, web.client, MONDAY)
    assert len(first) == 1
    # the time given by ForexFactory is over, the program's own is not
    assert calendar_feed.refresh(db, web.client, utc(2027, 1, 8, 13, 59)) == first
    assert calendar_feed.refresh(db, web.client, utc(2027, 1, 8, 14, 0)) == []


def test_a_list_that_ends_is_an_alarm(db, web):
    offline(web)
    problems = calendar_feed.refresh(db, web.client, utc(2027, 12, 20))
    assert "NFP w ciagu 40 dni" in problems[0]
    assert "FOMC w ciagu 60 dni" in problems[0]
    assert problems[0].isascii()
    (entry,) = db.events(kind="calendar", ref="alarm")
    assert (entry.severity, entry.payload["message"]) == ("critical", problems[0])


def test_the_owner_hears_a_month_ahead_that_the_list_will_end(db, web):
    offline(web)
    calendar_feed.refresh(db, web.client, utc(2027, 10, 15))
    assert db.events(kind="calendar", ref="alarm") == []
    for day in range(4):
        calendar_feed.refresh(db, web.client, utc(2027, 11, 4 + day))
    (note,) = db.events(kind="calendar", ref="alarm")  # once a week is enough
    assert note.severity == "warning"
    assert "NFP" in note.payload["message"]
    assert alarms(db) == []


# -- the Fed's page ------------------------------------------------------------------------------------


def fed_page(month: str = "", days: str = "") -> bytes:
    """The recorded page, with other days for one meeting of 2027."""
    page = (SAMPLES / "fed_calendar.html").read_bytes().decode()
    past, year = page.split("2027 FOMC Meetings")
    if month:
        cell = rf"(<strong>{month}</strong>.*?__date[^>]*>)[^<]*"
        year, changed = re.subn(cell, rf"\g<1>{days}", year, count=1, flags=re.DOTALL)
        assert changed == 1
    return f"{past}2027 FOMC Meetings{year}".encode()


def test_the_fed_page_confirms_the_programs_list(db, web):
    assert calendar_feed.refresh(db, web.client, NOW) == []
    (event,) = db.events(kind="calendar", ref="fed")
    assert event.payload["meetings"] == [
        "2027-01-27",
        "2027-03-17",
        "2027-04-28",
        "2027-06-09",
        "2027-07-28",
        "2027-09-15",
        "2027-10-27",
        "2027-11-17",
    ]


def test_a_meeting_moved_by_the_fed_is_an_alarm_and_closes_both_days(db, web):
    web.answers[FED] = lambda: ok(fed_page("April", "20-21"))
    now = utc(2027, 3, 10)
    problems = [p for p in calendar_feed.refresh(db, web.client, now) if "Fed" in p]
    assert len(problems) == 1
    assert "kalendarz programu: 28.04.2027; Fed: 21.04.2027." in problems[0]
    assert problems[0] in alarms(db)
    fomc = ("FOMC", utc(2027, 4, 28, 17), utc(2027, 4, 28, 19, 30))
    assert fomc in quiet(db)
    # 14:00 in New York is 18:00 UTC in April; the page itself names no hour
    assert quiet(db, "fed") == [("FOMC wedlug Fed", utc(2027, 4, 21, 17), utc(2027, 4, 21, 19, 30))]


def test_a_meeting_cancelled_by_the_fed_is_an_alarm_but_its_window_stays(db, web):
    web.answers[FED] = lambda: ok(fed_page("April", "27-28 (cancelled)"))
    problems = calendar_feed.refresh(db, web.client, utc(2027, 3, 10))
    assert any("28.04.2027" in p and "Fed: brak" in p for p in problems)
    assert "FOMC" in [reason for reason, start, _ in quiet(db) if start == utc(2027, 4, 28, 17)]


def test_an_impossible_day_on_the_fed_page_is_no_date(db, web):
    web.answers[FED] = lambda: ok(fed_page("November", "30-31*"))
    calendar_feed.refresh(db, web.client, NOW)
    (event,) = db.events(kind="calendar", ref="fed")
    assert event.payload["meetings"][-1] == "2027-10-27"  # there is no 31 November


def test_the_fed_page_is_read_once_a_week_and_compared_every_time(db, web):
    web.answers[FED] = lambda: ok(fed_page("January", "19-20"))
    first = calendar_feed.refresh(db, web.client, NOW)
    assert len(first) == 1
    for hours in range(6, 7 * 24, 6):
        assert first[0] in calendar_feed.refresh(db, web.client, NOW + timedelta(hours=hours))
    assert web.count(FED) == 1
    calendar_feed.refresh(db, web.client, NOW + timedelta(days=7))
    assert web.count(FED) == 2


def test_a_failed_fed_page_is_asked_again_the_next_day(db, web):
    web.answers[FED] = BROKEN["server error"]
    for hours in (0, 6, 12, 18, 23):
        calendar_feed.refresh(db, web.client, NOW + timedelta(hours=hours))
    assert web.count(FED) == 1
    calendar_feed.refresh(db, web.client, NOW + timedelta(hours=24))
    assert web.count(FED) == 2


def test_odd_entries_of_the_fed_page_are_read_right(db, web):
    calendar_feed.refresh(db, web.client, utc(2024, 4, 2))
    (event,) = db.events(kind="calendar", ref="fed")
    # "Apr/May 30-1" ends in May; the "22 (notation vote)" of August 2025 is no meeting
    assert event.payload["meetings"][:3] == ["2024-05-01", "2026-01-28", "2026-12-09"]


def test_a_year_that_the_program_does_not_know_yet_is_no_difference(db, web):
    page = fed_page().replace(b"2027 FOMC Meetings", b"2028 FOMC Meetings") + fed_page()
    web.answers[FED] = lambda: ok(page)
    assert calendar_feed.refresh(db, web.client, NOW) == []


def test_a_distant_fed_difference_rings_once_a_week(db, web):
    web.answers[FED] = lambda: ok(fed_page("September", "21-22*"))
    first = calendar_feed.refresh(db, web.client, NOW)
    assert len(first) == 1
    for day in range(1, 8):
        calendar_feed.refresh(db, web.client, NOW + timedelta(days=day))
    assert alarms(db) == first * 2
    assert quiet(db, "fed") == []  # its window is added when it comes within 60 days
    calendar_feed.refresh(db, web.client, utc(2027, 8, 1))
    assert [start for _, start, _ in quiet(db, "fed")] == [utc(2027, 9, 22, 17)]
