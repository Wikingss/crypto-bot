"""Quotes, the scanner's ranking and the calendar of releases."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from desk import board, calendar_feed, releases, scanner
from desk.context import Context
from desk.domain import Quote
from desk.quant.regime import Regime
from desk.store.db import iso
from tests.api.conftest import NOW, StoppedClock
from tests.quant.market import random_market
from tests.test_domain import gold

GOLD = board.SymbolView(
    market="XAUUSD", symbol="GOLD.pro", bid=3600.1, ask=3600.4, quote_time=NOW, spread=0.3, usual_spread=0.28,
    state="", next_release=datetime(2027, 1, 8, 13, 30, tzinfo=UTC),
)  # fmt: skip


#: The scanner's opinion about one market.
ROW = scanner.Row("XAUUSD", "GOLD.pro", True, 81.5, {}, ())


# -- markets -------------------------------------------------------------------------------------


def test_before_anything_is_known_there_are_no_quotes_and_no_scan(client: TestClient):
    data = client.get("/api/markets").json()
    assert (data["quotes"], data["scan"]) == (None, None)


def test_quotes_come_from_the_trader(ctx: Context, client: TestClient):
    board.post(ctx.db, board.SymbolsView(rows=[GOLD]), NOW)
    assert client.get("/api/markets").json()["quotes"] == {
        "as_of": "2027-01-05T15:00:00Z", "age_seconds": 0.0, "stale": False,
        "rows": [
            {
                "market": "XAUUSD", "group": "GOLD", "symbol": "GOLD.pro", "bid": 3600.1, "ask": 3600.4,
                "spread": 0.3, "usual_spread": 0.28, "quote_time": "2027-01-05T15:00:00Z", "state": "",
                "next_release": "2027-01-08T13:30:00Z",
            }
        ],
    }  # fmt: skip


def test_a_market_that_was_never_quoted_has_no_price_instead_of_zero(ctx: Context, client: TestClient):
    silent = GOLD.model_copy(
        update={"bid": 0.0, "ask": 0.0, "spread": 0.0, "quote_time": None, "market": "X"}
    )
    board.post(ctx.db, board.SymbolsView(rows=[silent]), NOW)
    (row,) = client.get("/api/markets").json()["quotes"]["rows"]
    assert (row["bid"], row["ask"], row["spread"], row["group"]) == (None, None, None, None)


def test_only_the_latest_scan_is_shown_with_the_usable_markets_first(ctx: Context, client: TestClient):
    scanner.store(ctx.db, [replace(ROW, score=99.0)], NOW - timedelta(hours=1))
    by_hand = scanner.Row("EURUSD", "Euro/Dollar by hand", False, 90.0, {}, ("koszt 0.120 R",))
    scanner.store(ctx.db, [by_hand, ROW], NOW)
    data = client.get("/api/markets").json()["scan"]
    assert (data["as_of"], data["stale"]) == ("2027-01-05T15:00:00Z", False)
    names = ("market", "symbol", "eligible", "score", "reasons")
    assert [tuple(r[n] for n in names) for r in data["rows"]] == [
        ("XAUUSD", "GOLD.pro", True, 81.5, []),
        ("EURUSD", "Euro/Dollar by hand", False, 90.0, ["koszt 0.120 R"]),
    ]


def test_every_measurement_of_the_scanner_reaches_the_panel(ctx: Context, client: TestClient):
    minutes = random_market(days=120, seed=3, start=NOW - timedelta(days=120))
    price = float(minutes["bc"][-1])
    known = scanner.Candidate(
        "XAUUSD", "GOLD.pro", gold(), Quote("GOLD.pro", price, price + 0.3, NOW), minutes, budget=1000.0
    )
    unknown = scanner.Candidate("XAGUSD", "SILVER", None, None, minutes.clear(), budget=0.0)
    rows = scanner.scan([known, unknown], NOW)
    scanner.store(ctx.db, rows, NOW)
    first, second = (r["metrics"] for r in client.get("/api/markets").json()["scan"]["rows"])
    assert first == rows[0].metrics | {"regime": Regime(int(rows[0].metrics["regime"])).name}
    assert second == dict.fromkeys(first) | {"days": 0}


def test_a_measurement_that_the_panel_does_not_know_is_left_out(ctx: Context, client: TestClient):
    scanner.store(ctx.db, [replace(ROW, metrics={"novelty": 1.0, "cost_r": 0.04})], NOW)
    (row,) = client.get("/api/markets").json()["scan"]["rows"]
    assert {name: value for name, value in row["metrics"].items() if value is not None} == {"cost_r": 0.04}


@pytest.mark.parametrize("odd", [float("nan"), float("inf"), "duzo", None, [1], 10**400, True])
def test_an_odd_measurement_is_unknown_and_does_not_hide_the_scan(ctx: Context, client: TestClient, odd: Any):
    metrics = dict.fromkeys(("stop", "range_rank", "regime"), odd) | {"cost_r": 0.04}
    scanner.store(ctx.db, [replace(ROW, metrics=metrics)], NOW)
    (row,) = client.get("/api/markets").json()["scan"]["rows"]
    assert {name: value for name, value in row["metrics"].items() if value is not None} == {"cost_r": 0.04}


@pytest.mark.parametrize("code", [0.0, 7.0, 2.5, -1.0])
def test_a_kind_of_market_from_another_version_is_unknown(ctx: Context, client: TestClient, code: float):
    scanner.store(ctx.db, [replace(ROW, metrics={"regime": code})], NOW)
    assert client.get("/api/markets").json()["scan"]["rows"][0]["metrics"]["regime"] is None


@pytest.mark.parametrize(
    ("scanned", "now", "stale"),
    [
        (NOW, NOW + timedelta(minutes=119), False),
        (NOW, NOW + timedelta(minutes=121), True),
        # Friday afternoon seen on Saturday: nobody scans a closed market
        (datetime(2027, 1, 8, 21, tzinfo=UTC), datetime(2027, 1, 9, 21, tzinfo=UTC), False),
        # and seen on Monday morning: the scanner should have worked for hours
        (datetime(2027, 1, 8, 21, tzinfo=UTC), datetime(2027, 1, 11, 9, tzinfo=UTC), True),
        # Thursday seen on Saturday, and before Christmas on a Sunday in January: it had stopped long before
        (datetime(2027, 1, 7, 21, tzinfo=UTC), datetime(2027, 1, 9, 21, tzinfo=UTC), True),
        (datetime(2026, 12, 23, 15, tzinfo=UTC), datetime(2027, 1, 10, 15, tzinfo=UTC), True),
        # the daily pause from 17:00 to 18:00 in New York
        (datetime(2027, 1, 5, 21, 30, tzinfo=UTC), datetime(2027, 1, 5, 22, 59, tzinfo=UTC), False),
        (datetime(2027, 1, 5, 18, tzinfo=UTC), datetime(2027, 1, 5, 22, 30, tzinfo=UTC), True),
        # a clock that was set back, on a Saturday
        (datetime(2027, 1, 9, 21, tzinfo=UTC), datetime(2027, 1, 9, 15, tzinfo=UTC), True),
    ],
)
def test_a_scan_is_old_when_a_newer_one_should_exist(
    ctx: Context, client: TestClient, clock: StoppedClock, scanned: datetime, now: datetime, stale: bool
):
    scanner.store(ctx.db, [ROW], scanned)
    clock.moment = now
    assert client.get("/api/markets").json()["scan"]["stale"] is stale


# -- calendar ------------------------------------------------------------------------------------

WEEK = [
    {"title": title, "country": "USD", "date": moment, "impact": impact}
    for title, moment, impact in (
        ("Non-Farm Employment Change", "2027-01-08T08:30:00-05:00", "High"),
        ("Crude Oil Inventories", "2027-01-06T10:30:00-05:00", "Low"),
    )
]


def refresh(ctx: Context, now: datetime, *, week: int = 200, fed: int = 503) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if "faireconomy" in request.url.host:
            return httpx.Response(week, stream=httpx.ByteStream(json.dumps(WEEK).encode()))
        return httpx.Response(fed)

    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        calendar_feed.refresh(ctx.db, http, now)


def test_the_calendar_shows_releases_of_all_sources(ctx: Context, client: TestClient):
    refresh(ctx, NOW)
    data = client.get("/api/calendar").json()
    due = [r for r in releases.official() if NOW <= r.time <= NOW + timedelta(days=60)]
    official = [e for e in data["events"] if e["source"] == "official"]
    assert [datetime.fromisoformat(e["time"]) for e in official] == [r.time for r in due]
    (other,) = [e for e in data["events"] if e["source"] == "forexfactory"]
    assert other == {
        "time": "2027-01-08T13:30:00Z", "country": "USD", "title": "Non-Farm Employment Change",
        "impact": "High", "source": "forexfactory", "fetched": "2027-01-05T15:00:00Z",
    }  # fmt: skip
    assert data["missing"] == []


def test_a_release_of_this_morning_is_still_shown(ctx: Context, client: TestClient, clock: StoppedClock):
    refresh(ctx, NOW)
    clock.moment = datetime(2027, 1, 8, 20, tzinfo=UTC)
    assert client.get("/api/calendar").json()["events"][0]["time"] == "2027-01-08T13:30:00Z"
    clock.moment = datetime(2027, 1, 9, 20, tzinfo=UTC)
    assert client.get("/api/calendar").json()["events"][0]["time"] > "2027-01-09"


def test_every_outside_source_says_when_it_last_answered(
    ctx: Context, client: TestClient, clock: StoppedClock
):
    assert client.get("/api/calendar").json()["sources"] == [
        {"name": s.name, "label": s.label, "as_of": None, "problem": None}
        for s in (calendar_feed.FOREXFACTORY, calendar_feed.FED)
    ]
    refresh(ctx, NOW)
    clock.sleep(2 * 3600)
    refresh(ctx, clock.now(), week=500)
    week, fed = client.get("/api/calendar").json()["sources"]
    assert week["as_of"] == "2027-01-05T15:00:00Z"  # the last good answer, not the last attempt
    assert "kod 500" in week["problem"]
    assert fed["as_of"] is None
    assert "kod 503" in fed["problem"]


def test_a_damaged_entry_about_a_download_does_not_hide_the_calendar(ctx: Context, client: TestClient):
    refresh(ctx, NOW)
    for number, payload in enumerate(("", "[]", '{"message": ')):
        row = {
            "ts": iso(NOW), "actor": "x", "kind": "calendar", "severity": "warning", "ref": "forexfactory",
            "payload": payload, "prev_hash": "", "hash": str(number),
        }  # fmt: skip
        ctx.db.insert("events", row)
        data = client.get("/api/calendar").json()
        assert data["sources"][0]["problem"] == "calendar"
        assert data["events"]


def test_quiet_windows_are_listed_until_they_end(ctx: Context, client: TestClient, clock: StoppedClock):
    refresh(ctx, NOW)
    planned = client.get("/api/calendar").json()["blackouts"]
    first = planned[0]
    assert first["symbols"] == []
    assert first["reason"]
    assert (first["source"], first["active"]) == ("official", False)
    assert planned == sorted(planned, key=lambda b: b["start"])

    clock.moment = datetime.fromisoformat(first["start"])
    assert client.get("/api/calendar").json()["blackouts"][0]["active"] is True
    clock.moment = datetime.fromisoformat(first["stop"])
    assert client.get("/api/calendar").json()["blackouts"][0]["id"] != first["id"]


@pytest.mark.parametrize("symbols", ["XAUUSD,XAGUSD", '["XAUUSD", "XAGUSD"]', "XAUUSD XAGUSD"])
def test_a_window_can_be_limited_to_some_markets(ctx: Context, client: TestClient, symbols: str):
    row = {
        "start": iso(NOW - timedelta(minutes=5)), "stop": iso(NOW + timedelta(hours=1)), "symbols": symbols,
        "reason": "nadzwyczajne posiedzenie", "source": "ai:researcher", "created": iso(NOW),
    }  # fmt: skip
    ctx.db.insert("blackouts", row)
    (window,) = client.get("/api/calendar").json()["blackouts"]
    assert window["symbols"] == ["XAUUSD", "XAGUSD"]
    assert (window["source"], window["active"]) == ("ai:researcher", True)


def test_an_official_calendar_that_runs_out_is_reported(client: TestClient, clock: StoppedClock):
    clock.moment = datetime(2035, 1, 5, 15, tzinfo=UTC)
    assert client.get("/api/calendar").json()["missing"]
