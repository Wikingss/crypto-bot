"""Results over time: trades, equity, sessions, months, strategies and the lab's report."""

import json
import math
import random
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
from fastapi.testclient import TestClient

from desk import performance, registry, switches
from desk.api import queries
from desk.clock import flat_deadline, trading_day
from desk.context import Context
from desk.domain import Mode
from desk.lab.report import LabReport
from desk.lab.universe import trials
from desk.risk import RiskLimits
from desk.riskbook import RiskBook
from desk.store.db import dumps, insert, iso
from tests.api.conftest import NOW, lab_report, publish
from tests.factories import equity, intent
from tests.wishes import study

# -- trades --------------------------------------------------------------------------------------


def test_closed_trades_come_newest_first(ctx: Context, client: TestClient):
    old = intent(ctx.db, NOW - timedelta(days=1), net=4.0, r=1.6)
    new = intent(ctx.db, NOW, net=-2.5, r=-1.0)
    intent(ctx.db)
    intent(ctx.db, state="REJECTED")
    data = client.get("/api/trades").json()
    assert [t["intent_id"] for t in data["rows"]] == [new, old]
    assert data["next"] is None


def test_a_trade_is_told_completely(ctx: Context, client: TestClient):
    name = intent(
        ctx.db, NOW, net=1.9, r=0.76, symbol="DZIWNA.NAZWA", side=-1, requested_price=3600.0,
        fill_price=3599.7, fill_time=iso(NOW - timedelta(hours=2)), close_price=3597.6, exit_reason="TARGET",
        gross=2.1, costs=-0.2, sl=3609.7, tp=3597.7,
    )  # fmt: skip
    assert client.get("/api/trades").json()["rows"] == [
        {
            "intent_id": name, "strategy_id": "noise-abc123", "market": "XAUUSD", "symbol": "DZIWNA.NAZWA",
            "side": -1, "volume": 0.01, "opened": "2027-01-05T13:00:00Z", "closed": "2027-01-05T15:00:00Z",
            "entry": 3599.7, "exit": 3597.6, "sl": 3609.7, "tp": 3597.7, "exit_reason": "TARGET", "risk": 2.5,
            # a short sold lower than wanted: worse, so positive
            "slippage": pytest.approx(0.3), "gross": 2.1, "costs": -0.2, "net": 1.9, "r": 0.76,
        }
    ]  # fmt: skip


def test_what_a_trade_lacks_is_missing_and_does_not_break_the_list(ctx: Context, client: TestClient):
    empty = (
        "requested_price", "fill_price", "fill_time", "fill_volume", "close_time", "close_price", "gross",
        "costs", "net", "r_multiple",
    )  # fmt: skip
    intent(ctx.db, NOW, market="", exit_reason="KSIEZYC", **dict.fromkeys(empty))
    (trade,) = client.get("/api/trades").json()["rows"]
    known = {"intent_id", "strategy_id", "symbol", "side", "volume", "closed", "sl", "risk"}
    assert {name for name, value in trade.items() if value is not None} == known
    assert trade["closed"] == "2027-01-05T15:00:00Z"  # the last change of the record


def test_the_fill_volume_counts_and_not_the_ordered_one(ctx: Context, client: TestClient):
    intent(ctx.db, NOW, volume=0.05, fill_volume=0.02)
    assert client.get("/api/trades").json()["rows"][0]["volume"] == 0.02


def test_a_trade_without_a_known_risk_has_no_result_in_r(ctx: Context, client: TestClient):
    intent(ctx.db, NOW, net=-12.0, r=0.0, risk_money=0.0)  # a position that the program found and closed
    (trade,) = client.get("/api/trades").json()["rows"]
    assert (trade["net"], trade["risk"], trade["r"]) == (-12.0, None, None)


def test_pages_of_trades_follow_each_other_without_gaps_or_repeats(ctx: Context, client: TestClient):
    # at the end of a day several trades close at the very same moment
    for minutes in (0, 0, 0, 5, 5, 9, 9):
        intent(ctx.db, NOW - timedelta(minutes=minutes))
    everything = [t["intent_id"] for t in client.get("/api/trades").json()["rows"]]
    seen: list[str] = []
    before = ""
    while True:
        page = client.get(f"/api/trades?limit=2{before}").json()
        seen += [t["intent_id"] for t in page["rows"]]
        if page["next"] is None:
            break
        before = f"&before={page['next']}"
    assert seen == everything
    assert len(set(seen)) == 7


def test_pages_of_trades_stay_whole_while_new_trades_arrive(ctx: Context, client: TestClient):
    known = [intent(ctx.db, NOW - timedelta(minutes=minute)) for minute in range(10)]
    seen, before = [], ""
    while before is not None:
        page = client.get(f"/api/trades?limit=3{before}").json()
        seen += [t["intent_id"] for t in page["rows"]]
        intent(ctx.db, NOW + timedelta(hours=len(seen)))
        before = page["next"] and f"&before={page['next']}"
    assert seen == known


def test_thousands_of_trades_can_be_read_to_the_last_one(ctx: Context, client: TestClient):
    equity(ctx.db, NOW - timedelta(days=400), 1000)
    names = [intent(ctx.db, NOW - timedelta(minutes=150 * i), net=0.5, r=0.2) for i in range(3000)]
    seen, before = [], ""
    while before is not None:
        page = client.get(f"/api/trades?limit=500{before}").json()
        seen += [t["intent_id"] for t in page["rows"]]
        before = page["next"] and f"&before={page['next']}"
    assert seen == names
    months = client.get("/api/monthly").json()["rows"]
    assert sum(m["trades"] for m in months) == 3000


def test_a_number_beyond_all_bounds_is_unknown_and_does_not_break_the_list(ctx: Context, client: TestClient):
    fields = (
        "sl", "tp", "risk_money", "requested_price", "fill_price", "fill_volume", "close_price", "gross",
        "costs", "net", "r_multiple",
    )  # fmt: skip
    intent(ctx.db, NOW, **dict.fromkeys(fields, math.inf))
    intent(ctx.db, state="UNKNOWN", volume=-math.inf)
    (trade,) = client.get("/api/trades").json()["rows"]
    assert trade["volume"] == 0.01
    unknown = ("sl", "tp", "risk", "slippage", "entry", "exit", "gross", "costs", "net", "r")
    assert [trade[name] for name in unknown] == [None] * len(unknown)
    assert len(client.get("/api/positions").json()["unsettled"]) == 1


def test_a_page_after_an_unknown_trade_is_refused(ctx: Context, client: TestClient):
    # an empty page would look like the end of the history
    intent(ctx.db, NOW)
    running = intent(ctx.db)
    for before in ("nie-ma", running):
        answer = client.get(f"/api/trades?before={before}")
        assert answer.status_code == 404
        assert "transakcji" in answer.json()["error"]


def test_the_history_of_the_other_mode_stays_readable(ctx: Context, client: TestClient):
    simulated = intent(ctx.db, NOW)
    demo = intent(ctx.db, NOW, mode="DEMO")
    equity(ctx.db, NOW, 1000)
    equity(ctx.db, NOW, 5000, mode="DEMO")
    switches.set_mode(ctx.db, Mode.DEMO, actor="cli", now=NOW, reason="test")
    assert [t["intent_id"] for t in client.get("/api/trades").json()["rows"]] == [demo]
    data = client.get("/api/trades?mode=DRY_RUN").json()
    assert [t["intent_id"] for t in data["rows"]] == [simulated]
    assert data["origin"]["source"] == "paper"
    assert client.get("/api/equity?mode=DRY_RUN").json()["points"][0]["equity"] == 1000
    assert client.get("/api/daily?mode=DRY_RUN").json()["rows"][-1]["trades"] == 1
    assert client.get("/api/monthly?mode=DRY_RUN").json()["origin"]["mode"] == "DRY_RUN"
    assert client.get("/api/strategies?mode=DRY_RUN").json()["origin"]["mode"] == "DRY_RUN"


# -- equity --------------------------------------------------------------------------------------


def readings(ctx: Context, moments: Iterable[datetime]) -> None:
    with ctx.db.write() as con:
        con.executemany(
            "INSERT INTO equity(mode, ts, balance, equity, open_risk) VALUES ('DRY_RUN', ?, 1000, 1000, 0)",
            [(iso(moment),) for moment in moments],
        )


def distances(data: dict[str, Any]) -> list[float]:
    times = [datetime.fromisoformat(p["time"]) for p in data["points"]]
    return [(later - earlier).total_seconds() for earlier, later in pairwise(times)]


@pytest.mark.parametrize("days", [1, 2, 30])
@pytest.mark.parametrize("lost", [0, 7])
def test_the_line_of_a_complete_history_has_no_breaks(ctx: Context, client: TestClient, days: int, lost: int):
    # the panel leaves a break between points that are further apart than step_seconds; a reading that
    # is lost now and then, while the trader waits for an order, is no pause either
    minutes = (m for m in range(days * 24 * 60) if not lost or m % lost)
    readings(ctx, (NOW - timedelta(minutes=m) for m in minutes))
    data = client.get(f"/api/equity?days={days}").json()
    assert len(data["points"]) > queries.POINTS / 2
    assert max(distances(data)) <= data["step_seconds"]


def test_a_pause_in_a_long_history_breaks_the_line_once(ctx: Context, client: TestClient):
    pause = range(9000, 9300)
    readings(ctx, (NOW - timedelta(minutes=m) for m in range(30 * 24 * 60) if m not in pause))
    data = client.get("/api/equity").json()
    (wide,) = [d for d in distances(data) if d > data["step_seconds"]]
    assert 300 * 60 <= wide <= 300 * 60 + data["step_seconds"]


def test_a_reading_that_is_not_a_number_is_left_out(ctx: Context, client: TestClient):
    for days, value in ((40, math.inf), (39, 1000), (2, 1100), (1, -math.inf), (0, 1200)):
        equity(ctx.db, NOW - timedelta(days=days), value)
    points = client.get("/api/equity?days=60").json()["points"]
    assert [p["equity"] for p in points] == [1000, 1100, 1200]
    first = client.get("/api/monthly").json()["rows"][0]
    assert (first["month"], first["start_equity"], first["growth"]) == ("2026-11", None, None)


def test_a_short_history_of_equity_is_shown_reading_by_reading(ctx: Context, client: TestClient):
    for minute, value in enumerate((1000, 1001.5, 999)):
        equity(ctx.db, NOW - timedelta(minutes=2 - minute), value)
    data = client.get("/api/equity").json()
    assert [p["equity"] for p in data["points"]] == [1000, 1001.5, 999]
    assert data["points"][0] == {
        "time": "2027-01-05T14:58:00Z", "balance": 1000, "equity": 1000, "low": 1000, "high": 1000,
        "open_risk": 0.0,
    }  # fmt: skip
    assert data["step_seconds"] == 60


def test_a_long_history_is_thinned_but_keeps_the_worst_moment_and_the_last_reading(
    ctx: Context, client: TestClient
):
    start = NOW - timedelta(days=30)
    with ctx.db.write() as con:
        for i in range(0, 30 * 24 * 60, 5):
            moment = start + timedelta(minutes=i + 5)
            value = 700.0 if i == 20_000 else 1300.0 if i == 30_000 else 1000 + i / 1000
            row = {"mode": "DRY_RUN", "ts": iso(moment), "balance": 1000.0, "equity": value, "open_risk": 1.0}
            insert(con, "equity", row)
    data = client.get("/api/equity?days=40").json()
    points = data["points"]
    assert len(points) <= queries.POINTS + 1
    assert len(points) > queries.POINTS / 2
    assert min(p["low"] for p in points) == 700.0
    assert max(p["high"] for p in points) == 1300.0
    assert points[-1]["time"] == "2027-01-05T15:00:00Z"
    times = [datetime.fromisoformat(p["time"]) for p in points]
    assert times == sorted(times)
    assert max(b - a for a, b in pairwise(times)).total_seconds() <= 2 * data["step_seconds"]


def test_a_pause_stays_a_pause(ctx: Context, client: TestClient):
    for hours in (0, 1, 49, 50):  # a weekend between the second and the third reading
        equity(ctx.db, NOW - timedelta(hours=50 - hours), 1000 + hours)
    data = client.get("/api/equity").json()
    assert len(data["points"]) == 4
    assert data["step_seconds"] < 3600


def test_only_the_asked_days_are_shown(ctx: Context, client: TestClient):
    for days in (0, 5, 50):
        equity(ctx.db, NOW - timedelta(days=days), 1000 + days)
    assert [p["equity"] for p in client.get("/api/equity?days=10").json()["points"]] == [1005, 1000]
    assert client.get("/api/equity?days=1").json()["points"][0]["equity"] == 1000


def test_no_equity_means_no_points(client: TestClient):
    assert client.get("/api/equity").json()["points"] == []


# -- sessions and months -------------------------------------------------------------------------


def test_sessions_without_trades_are_shown_as_zero(ctx: Context, client: TestClient):
    equity(ctx.db, datetime(2026, 12, 30, 15, tzinfo=UTC), 1000)
    intent(ctx.db, datetime(2026, 12, 30, 19, tzinfo=UTC), net=4.0, r=1.6)
    intent(ctx.db, datetime(2027, 1, 4, 19, tzinfo=UTC), net=-2.5, r=-1.0)
    rows = client.get("/api/daily").json()["rows"]
    assert [(r["day"], r["net"], r["r"], r["trades"], r["finished"]) for r in rows] == [
        ("2026-12-30", 4.0, 1.6, 1, True),
        ("2026-12-31", 0.0, 0.0, 0, True),
        ("2027-01-04", -2.5, -1.0, 1, True),
        ("2027-01-05", 0.0, 0.0, 0, False),
    ]
    assert {r["mean_20"] for r in rows} == {None}


def test_the_running_average_needs_a_full_window_and_a_finished_session(ctx: Context, client: TestClient):
    equity(ctx.db, datetime(2026, 9, 1, 15, tzinfo=UTC), 1000)
    for number in range(90):
        moment = datetime(2026, 9, 1, 19, tzinfo=UTC) + timedelta(days=number)
        if moment.weekday() < 5:
            intent(ctx.db, moment, net=1.0 + number)
    whole = client.get("/api/daily?sessions=500").json()["rows"]
    assert [r["mean_20"] is None for r in whole[:20]] == [True] * 19 + [False]
    assert [r["mean_60"] is None for r in whole[58:60]] == [True, False]
    nets = [r["net"] for r in whole]
    assert whole[40]["mean_20"] == pytest.approx(sum(nets[21:41]) / 20)
    assert whole[70]["mean_60"] == pytest.approx(sum(nets[11:71]) / 60)
    assert (whole[-1]["finished"], whole[-1]["mean_20"]) == (False, None)
    # a short list shows the same averages although the sessions behind them are not on it
    assert client.get("/api/daily?sessions=5").json()["rows"] == whole[-5:]


def test_the_numbers_are_exactly_those_of_the_desk(ctx: Context, client: TestClient):
    luck = random.Random(7)
    equity(ctx.db, datetime(2026, 9, 1, 15, tzinfo=UTC), 1000)
    for day in performance.sessions(date(2026, 9, 1), date(2027, 1, 5)):
        for hour in range(luck.randrange(4)):
            net = luck.gauss(0.03, 2.0)
            intent(ctx.db, datetime(day.year, day.month, day.day, 8 + hour, tzinfo=UTC), net=net, r=net / 2.5)
    history = performance.days(ctx.db, Mode.DRY_RUN, trading_day(NOW), 1000)
    finished = [d for d in history if flat_deadline(d.day) <= NOW]
    assert len(finished) == len(history) - 1 > 80

    data = client.get("/api/overview").json()
    assert data["last_20"] == asdict(performance.metrics(finished[-20:]))
    assert data["last_60"] == asdict(performance.metrics(finished[-60:]))
    assert data["total"] == asdict(performance.metrics(finished))
    assert (data["today"]["net"], data["today"]["trades"]) == (history[-1].net, history[-1].trades)

    rows = client.get("/api/daily?sessions=500").json()["rows"]
    assert [(r["net"], r["trades"]) for r in rows] == [(d.net, d.trades) for d in history]
    for window in performance.WINDOWS:
        means = [
            performance.metrics(finished[end - window : end]).daily_mean if end >= window else None
            for end in range(1, len(finished) + 1)
        ]
        assert [r[f"mean_{window}"] for r in rows] == [*means, None]

    for month in client.get("/api/monthly").json()["rows"]:
        figures = asdict(performance.metrics([d for d in history if f"{d.day:%Y-%m}" == month["month"]]))
        assert {name: month[name] for name in figures} == figures


def test_a_desk_without_history_has_no_sessions_and_no_months(client: TestClient):
    assert client.get("/api/daily").json()["rows"] == []
    assert client.get("/api/monthly").json()["rows"] == []


def test_months_follow_the_trading_day(ctx: Context, client: TestClient):
    equity(ctx.db, datetime(2026, 11, 30, 15, tzinfo=UTC), 1000)
    equity(ctx.db, datetime(2026, 11, 30, 23, tzinfo=UTC), 1010)  # 18:00 in New York: already December
    equity(ctx.db, datetime(2026, 12, 15, 15, tzinfo=UTC), 1200)
    intent(ctx.db, datetime(2026, 11, 30, 19, tzinfo=UTC), net=10.0, r=4.0)
    intent(ctx.db, datetime(2026, 11, 30, 23, 30, tzinfo=UTC), net=30.3, r=12.0)
    intent(ctx.db, datetime(2026, 12, 15, 19, tzinfo=UTC), net=-10.1, r=-4.0)
    rows = client.get("/api/monthly").json()["rows"]
    assert [r["month"] for r in rows] == ["2026-11", "2026-12", "2027-01"]
    november, december, january = rows
    assert (november["net"], november["trades"], november["sessions"]) == (10.0, 1, 1)
    assert (december["trades"], december["best_day"], december["worst_day"]) == (2, 30.3, -10.1)
    assert (december["start_equity"], december["growth"]) == (1010, pytest.approx(0.02))
    # nobody measured the equity in January yet
    assert (january["start_equity"], january["growth"], january["win_rate"]) == (None, None, None)


def paid(ctx: Context, closed: datetime, spread: float, **more: Any) -> None:
    """A trade in gold whose study had reckoned with a spread of 0.20; 1 USD of the price is 0.25 USD."""
    context = dumps({"quote_spread": spread, "study_spread": 0.20})
    intent(ctx.db, closed, context=context, **more)


def test_the_panel_lays_the_costs_of_the_broker_beside_those_of_the_study(ctx: Context, client: TestClient):
    equity(ctx.db, NOW - timedelta(days=60), 1000.0)
    paid(ctx, NOW - timedelta(days=50), 9.0)  # more than 20 sessions ago
    for hours in range(1, 6):
        paid(ctx, NOW - timedelta(hours=hours), 0.40, fill_price=3600.04)
    paid(ctx, NOW - timedelta(hours=1), 0.20, mode="DEMO", fill_price=3600.0)
    data = client.get("/api/costs").json()
    assert data["origin"]["mode"] == "DRY_RUN"
    assert data["costs"] == {
        "trades": 5, "spread": pytest.approx(0.10), "rest": pytest.approx(0.01),
        "studied_spread": pytest.approx(0.05), "studied_rest": pytest.approx(0.0125), "dear": "all",
    }  # fmt: skip
    data = client.get("/api/costs?mode=DEMO").json()
    assert (data["costs"]["trades"], data["costs"]["dear"]) == (1, None)


def test_without_trades_there_are_no_costs(ctx: Context, client: TestClient):
    assert client.get("/api/costs").json()["costs"] is None
    intent(ctx.db, NOW - timedelta(hours=1))  # nobody knew then what the study had paid
    assert client.get("/api/costs").json()["costs"] is None


def test_a_month_with_two_amounts_has_no_growth(ctx: Context, client: TestClient):
    """The desk begins with the whole account; later its owner lets it play with a part."""
    looks = {
        datetime(2026, 11, 16, 15, tzinfo=UTC): None,
        datetime(2026, 12, 15, 15, tzinfo=UTC): None,
        datetime(2026, 12, 16, 15, tzinfo=UTC): 1000.0,
        datetime(2027, 1, 4, 15, tzinfo=UTC): 1000.0,
    }
    for when, capital in looks.items():
        book = RiskBook(ctx.db, RiskLimits(capital=capital), Mode.DRY_RUN)
        book.update(50_000, 50_000, when, account="konto")
    rows = client.get("/api/monthly").json()["rows"]
    assert [(r["month"], r["start_equity"], r["growth"]) for r in rows] == [
        ("2026-11", 50_000, 0.0),
        ("2026-12", 50_000, None),
        ("2027-01", 1000, 0.0),
    ]


# -- strategies ----------------------------------------------------------------------------------


def register(ctx: Context, name: str, **more: object) -> None:
    row = {
        "id": name, "family": name.split("-")[0], "version": 1, "params": '{"anchor":"NY","band":1.5}',
        "fingerprint": "f" * 16, "symbols": '["XAUUSD"]', "status": "EXPERIMENT", "reason": "brak dowodu",
        "evidence": "", "updated": iso(NOW),
    }  # fmt: skip
    ctx.db.insert("strategies", row | more)


def test_strategies_come_with_their_live_results(ctx: Context, client: TestClient):
    register(ctx, "noise-abc123")
    register(ctx, "fix-000001", status="APPROVED", reason="przeszla testy")
    equity(ctx.db, NOW - timedelta(days=5), 1000)
    intent(ctx.db, NOW - timedelta(days=1), net=5.0, r=2.0)
    intent(ctx.db, NOW - timedelta(minutes=1), net=-2.5, r=-1.0)
    data = client.get("/api/strategies").json()
    rows = {r["id"]: r for r in data["rows"]}
    noise = rows["noise-abc123"]
    assert (noise["family"], noise["status"], noise["symbols"]) == ("noise", "EXPERIMENT", ["XAUUSD"])
    assert noise["params"] == {"anchor": "NY", "band": 1.5}
    assert (noise["live"]["trades"], noise["live"]["net"]) == (2, 2.5)
    assert noise["live"]["profit_factor"] == 2.0
    assert noise["last_trade"] == "2027-01-05T14:59:00Z"
    idle = rows["fix-000001"]
    assert (idle["live"]["trades"], idle["live"]["win_rate"], idle["last_trade"]) == (0, None, None)
    assert data["former"] == []
    assert data["experiments"] is False


def test_the_register_is_read_as_the_registry_writes_it(ctx: Context, client: TestClient):
    first, second = trials()[:2]
    registry.sync(ctx.db, study({first: "EXPERIMENT", second: "EXPERIMENT"}), now=NOW)
    registry.suspend(ctx.db, second.id, actor="cli", now=NOW, reason="slabe wyniki")
    rows = {r["id"]: r for r in client.get("/api/strategies").json()["rows"]}
    assert rows[first.id]["symbols"] == ["XAUUSD"]
    assert rows[first.id]["params"] == dict(first.params)
    assert [(rows[t.id]["status"], rows[t.id]["verdict"]) for t in (first, second)] == [
        ("EXPERIMENT", "EXPERIMENT"),
        ("SUSPENDED", "EXPERIMENT"),  # what it returns to when the suspension is lifted
    ]
    assert rows[second.id]["reason"] == "slabe wyniki"
    assert rows[first.id]["current"] is True


def test_a_suspended_strategy_that_a_new_study_rejects_is_shown_so(ctx: Context, client: TestClient):
    first, second = trials()[:2]
    registry.sync(ctx.db, study({first: "EXPERIMENT", second: "EXPERIMENT"}), now=NOW)
    registry.suspend(ctx.db, second.id, actor="cli", now=NOW, reason="slabe wyniki")
    registry.sync(ctx.db, study({first: "EXPERIMENT", second: "REJECTED"}), now=NOW)
    rows = {r["id"]: r for r in client.get("/api/strategies").json()["rows"]}
    assert (rows[second.id]["status"], rows[second.id]["verdict"]) == ("SUSPENDED", "REJECTED")


def test_a_strategy_whose_code_changed_after_the_research_is_marked(ctx: Context, client: TestClient):
    register(ctx, "noise-abc123", fingerprint="stary kod")
    assert client.get("/api/strategies").json()["rows"][0]["current"] is False


def test_a_strategy_with_a_market_that_was_not_studied_is_marked(ctx: Context, client: TestClient):
    registry.sync(ctx.db, study({trials()[0]: "EXPERIMENT"}), now=NOW)
    with ctx.db.write() as con:
        con.execute("UPDATE strategies SET symbols = '[]'")
    assert client.get("/api/strategies").json()["rows"][0]["current"] is False


def test_the_experiment_switch_is_shown(ctx: Context, client: TestClient):
    switches.set_experiments(ctx.db, True, actor="cli", now=NOW)
    assert client.get("/api/strategies").json()["experiments"] is True


def test_results_of_a_strategy_outside_the_register_are_not_hidden(ctx: Context, client: TestClient):
    equity(ctx.db, NOW - timedelta(days=5), 1000)
    intent(ctx.db, NOW - timedelta(days=1), net=5.0, r=2.0, strategy_id="old-1")
    data = client.get("/api/strategies").json()
    assert data["rows"] == []
    assert [(f["id"], f["live"]["net"]) for f in data["former"]] == [("old-1", 5.0)]


def test_a_strategy_row_of_another_version_does_not_break_the_page(ctx: Context, client: TestClient):
    register(ctx, "a-1", params="band=1.5", symbols="XAUUSD, EURUSD", evidence="raport z grudnia")
    register(ctx, "b-1", params="[1]", symbols="", evidence='{"verdict": "SUPER"}')
    register(ctx, "c-1", params='{"band": NaN}', symbols='{"XAUUSD": 1}', evidence='["APPROVED"]')
    rows = client.get("/api/strategies").json()["rows"]
    assert [(r["id"], r["params"], r["symbols"]) for r in rows] == [
        ("a-1", {}, ["XAUUSD", "EURUSD"]),
        ("b-1", {}, []),
        ("c-1", {"band": None}, ["XAUUSD"]),
    ]
    assert {r["verdict"] for r in rows} == {None}


# -- the lab -------------------------------------------------------------------------------------


def test_the_report_of_the_lab_is_passed_on_unchanged(ctx: Context, client: TestClient):
    published = lab_report(trials()[0].id)
    publish(ctx, published)
    data = client.get("/api/lab").json()
    assert data["problem"] is None
    assert LabReport.model_validate(data["report"]) == published


def test_a_report_that_the_desk_refuses_is_not_shown_as_its_study(ctx: Context, client: TestClient):
    published = study({trials()[0]: "EXPERIMENT"})
    publish(ctx, published)
    assert client.get("/api/lab").json()["problem"] is None
    changed = published.trials[0].model_copy(update={"verdict": "APPROVED"})
    publish(ctx, published.model_copy(update={"trials": [changed]}))
    data = client.get("/api/lab").json()
    assert data["report"] is None
    assert "nie wynika z liczb" in data["problem"]
    unknown = published.trials[0].model_copy(update={"id": "noise-ffff-gold"})  # of another version
    publish(ctx, published.model_copy(update={"trials": [*published.trials, unknown]}))
    data = client.get("/api/lab").json()
    assert data["report"] is None
    assert "noise-ffff-gold" in data["problem"]
    assert "zostaje przy poprzednich wynikach" in data["problem"]


def test_a_report_that_does_not_exist_yet_is_not_a_failure(client: TestClient):
    data = client.get("/api/lab").json()
    assert (data["report"], data["problem"]) == (None, None)


@pytest.mark.parametrize(
    "content", [b"{", b"{}", b"\xff\xfe\x00", json.dumps({"created": "dzisiaj"}).encode()]
)
def test_a_damaged_report_is_reported(ctx: Context, client: TestClient, content: bytes):
    path = ctx.settings.home / "research" / "results.json"
    path.parent.mkdir()
    path.write_bytes(content)
    data = client.get("/api/lab").json()
    assert data["report"] is None
    assert "results.json" in data["problem"]
