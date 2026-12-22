"""The first page: whose money it is, may the desk trade, is everybody alive, and how old is all this."""

import math
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from desk import board, performance, switches
from desk.context import Context
from desk.domain import Mode
from desk.store.db import Database, iso, parse
from tests.api.conftest import NOW, StoppedClock
from tests.factories import equity, intent

ACCOUNT = board.AccountView(
    source="mt5", server="Broker-Demo", login="***45", currency="USD", balance=1000, equity=998.5,
    margin_free=900, beyond=49_000, is_demo=True, hedging=True,
)  # fmt: skip
TERMINAL = board.TerminalView(connected=True, trade_allowed=True, build=6431, ping_ms=12.5)
GATE = board.GateView(mode="DRY_RUN", open=False, blocked_by=["notowanie sprzed 90 s"])
RISK = board.RiskView(
    halted="", over="", per_trade=2.5, open_risk=2.4, open_limit=5.0, day_start=1000, day_worst=3.9,
    day_limit=10, peak=1003, drawdown_worst=6.9, drawdown_limit=50.15, trades_today=1, trades_limit=12,
    positions=1, positions_limit=4,
)  # fmt: skip
POSITION = board.PositionView(
    intent_id="t000001", strategy_id="noise-abc123", market="XAUUSD", symbol="GOLD.pro", side=-1, volume=0.01,
    entry=3600.1, sl=3610.1, tp=0.0, price=3601.6, profit=-1.5, r=-0.6, risk=2.5, opened=NOW,
    hold_until=NOW + timedelta(hours=4),
)  # fmt: skip
QUOTE = board.SymbolView(
    market="XAUUSD", symbol="GOLD.pro", bid=3600.1, ask=3600.4, quote_time=NOW, spread=0.3,
    usual_spread=0.28, state="", next_release=None,
)  # fmt: skip


def post_all(ctx: Context, moment: datetime = NOW) -> None:
    views = (
        ACCOUNT, TERMINAL, GATE, RISK, board.PositionsView(rows=[POSITION]), board.SymbolsView(rows=[QUOTE])
    )  # fmt: skip
    for view in views:
        board.post(ctx.db, view, moment)


def beat_all(ctx: Context, moment: datetime = NOW) -> None:
    for name in board.SILENCE:
        board.beat(ctx.db, name, moment, pid=100)


# -- nothing is invented -------------------------------------------------------------------------


def test_a_new_desk_shows_that_it_knows_nothing_yet(client: TestClient):
    data = client.get("/api/overview").json()
    assert data["now"] == "2027-01-05T15:00:00Z"
    assert data["origin"] == {"mode": "DRY_RUN", "source": "paper", "currency": None}
    assert (data["account"], data["risk"], data["gate"], data["terminal"]) == (None, None, None, None)
    assert data["kill"] == {"engaged": False, "reason": None, "since": None, "actor": None}
    for period in ("last_20", "last_60", "total"):
        assert data[period]["sessions"] == 0
        assert data[period]["daily_mean"] is None
    assert data["today"] == {
        "day": "2027-01-05", "session": True, "market_open": True, "flat_by": "2027-01-05T21:45:00Z",
        "net": 0.0, "trades": 0, "open_profit": None,
    }  # fmt: skip


def test_positions_that_nobody_reported_are_unknown_and_not_empty(ctx: Context, client: TestClient):
    assert client.get("/api/positions").json()["table"] is None
    board.post(ctx.db, board.PositionsView(rows=[]), NOW)
    assert client.get("/api/positions").json()["table"]["rows"] == []


# -- what the trader posted ----------------------------------------------------------------------


def test_posted_views_come_with_their_time(ctx: Context, client: TestClient, clock: StoppedClock):
    post_all(ctx)
    clock.sleep(4)
    data = client.get("/api/overview").json()
    seen = {"as_of": "2027-01-05T15:00:00Z", "age_seconds": 4.0, "stale": False}
    assert data["account"] == seen | ACCOUNT.model_dump()
    assert data["terminal"] == seen | TERMINAL.model_dump()
    assert data["gate"] == seen | GATE.model_dump()
    assert data["risk"] == seen | RISK.model_dump()
    assert data["today"]["open_profit"] == -1.5


def test_old_views_look_old(ctx: Context, client: TestClient, clock: StoppedClock):
    post_all(ctx)
    clock.sleep(61)
    data = client.get("/api/overview").json()
    assert [data[name]["stale"] for name in ("account", "terminal", "gate", "risk")] == [True] * 4
    assert client.get("/api/positions").json()["table"]["stale"] is True
    assert client.get("/api/markets").json()["quotes"]["stale"] is True
    # this number stands among those of today and has no mark of its own, so an old one is left out
    assert data["today"]["open_profit"] is None


def test_a_view_from_the_future_is_not_trusted(ctx: Context, client: TestClient):
    # the clock of the computer was moved back: such a row would look fresh for hours
    post_all(ctx, NOW + timedelta(hours=1))
    account = client.get("/api/overview").json()["account"]
    assert account["stale"] is True
    assert account["age_seconds"] == 0


def test_a_view_of_another_version_of_the_program_counts_as_unknown(ctx: Context, client: TestClient):
    post_all(ctx)
    beat_all(ctx)
    with ctx.db.write() as con:
        con.execute("UPDATE board SET payload = '{\"saldo\": 5}' WHERE name = 'AccountView'")
        con.execute("UPDATE board SET payload = '[]' WHERE name = 'PositionsView'")
    data = client.get("/api/overview").json()
    assert data["account"] is None
    assert data["risk"] is not None
    assert data["today"]["open_profit"] is None
    assert any("rachunek" in p for p in data["problems"])
    assert client.get("/api/positions").json()["table"] is None


def test_the_account_number_is_masked_even_if_the_trader_forgot(ctx: Context, client: TestClient):
    board.post(ctx.db, ACCOUNT.model_copy(update={"login": "10012345"}), NOW)
    answer = client.get("/api/overview")
    assert answer.json()["account"]["login"] == "***45"
    assert "1001234" not in answer.text


def test_positions_are_shown_with_missing_stops_as_missing(ctx: Context, client: TestClient):
    post_all(ctx)
    (row,) = client.get("/api/positions").json()["table"]["rows"]
    assert row["side"] == -1
    assert row["sl"] == 3610.1
    assert row["tp"] is None
    assert row["hold_until"] == "2027-01-05T19:00:00Z"


def test_a_price_that_the_trader_does_not_know_is_not_made_up(ctx: Context, client: TestClient):
    board.post(ctx.db, board.PositionsView(rows=[POSITION.model_copy(update={"price": None})]), NOW)
    (row,) = client.get("/api/positions").json()["table"]["rows"]
    assert (row["entry"], row["price"]) == (3600.1, None)


def test_orders_whose_fate_is_open_are_listed(ctx: Context, client: TestClient):
    intent(ctx.db)
    intent(ctx.db, NOW)
    unknown = intent(ctx.db, state="UNKNOWN", message="brak odpowiedzi", updated=iso(NOW), market="")
    closing = intent(ctx.db, state="CLOSING", symbol="DZIWNA.NAZWA", updated=iso(NOW - timedelta(minutes=1)))
    intent(ctx.db, state="REJECTED")
    rows = client.get("/api/positions").json()["unsettled"]
    assert [(r["intent_id"], r["state"]) for r in rows] == [(unknown, "UNKNOWN"), (closing, "CLOSING")]
    assert rows[0]["message"] == "brak odpowiedzi"
    assert [r["market"] for r in rows] == [None, "XAUUSD"]


def test_an_open_question_at_the_broker_does_not_vanish_with_a_change_of_mode(
    ctx: Context, client: TestClient
):
    intent(ctx.db, state="UNKNOWN", mode="DEMO")
    data = client.get("/api/positions").json()
    assert data["origin"]["mode"] == "DRY_RUN"
    assert [r["mode"] for r in data["unsettled"]] == ["DEMO"]


# -- whose money ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "posted", "source", "currency"),
    [
        (Mode.DRY_RUN, "paper", "paper", "USD"),
        (Mode.DEMO, "mt5", "mt5", "USD"),
        (Mode.DRY_RUN, "replay", "replay", "USD"),
        (Mode.DEMO, "replay", "replay", "USD"),
        # the trader has not noticed the new mode yet: the label follows the money, not the switch
        (Mode.DEMO, "paper", "mt5", None),
        (Mode.DRY_RUN, "mt5", "paper", None),
    ],
)
def test_results_say_whose_money_they_are(
    ctx: Context, client: TestClient, mode: Mode, posted: str, source: str, currency: str | None
):
    switches.set_mode(ctx.db, mode, actor="cli", now=NOW, reason="test")
    board.post(ctx.db, ACCOUNT.model_copy(update={"source": posted}), NOW)
    for page in ("overview", "positions", "trades", "equity", "daily", "monthly", "strategies"):
        origin = client.get(f"/api/{page}").json()["origin"]
        assert origin == {"mode": mode.value, "source": source, "currency": currency}, page


# -- kill switch ---------------------------------------------------------------------------------


def test_the_kill_switch_shows_who_and_why(ctx: Context, client: TestClient):
    switches.kill(ctx.db, ctx.state_dir, actor="cli", now=NOW, reason="przeglad")
    kill = client.get("/api/overview").json()["kill"]
    assert kill == {
        "engaged": True, "reason": "przeglad", "since": "2027-01-05T15:00:00Z", "actor": "cli",
    }  # fmt: skip


def test_the_file_alone_shows_as_engaged(ctx: Context, client: TestClient):
    (ctx.state_dir / switches.KILL_FILE).touch()
    kill = client.get("/api/overview").json()["kill"]
    assert kill == {"engaged": True, "reason": "istnieje plik KILL", "since": None, "actor": None}


def test_a_released_switch_leaves_no_old_reason_behind(ctx: Context, client: TestClient):
    switches.kill(ctx.db, ctx.state_dir, actor="cli", now=NOW, reason="przeglad")
    switches.release(ctx.db, ctx.state_dir, actor="cli", now=NOW, reason="gotowe")
    assert client.get("/api/overview").json()["kill"] == {
        "engaged": False, "reason": None, "since": None, "actor": None,
    }  # fmt: skip


def test_a_stop_in_the_middle_of_an_answer_does_not_contradict_itself(
    ctx: Context, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    original = switches.killed

    def slow(*args: Any) -> str:
        answer = original(*args)
        switches.kill(ctx.db, ctx.state_dir, actor="cli", now=NOW, reason="przeglad")
        return answer

    monkeypatch.setattr(switches, "killed", slow)
    assert client.get("/api/overview").json()["kill"] == {
        "engaged": False, "reason": None, "since": None, "actor": None,
    }  # fmt: skip


# -- who is alive --------------------------------------------------------------------------------


def test_every_process_is_listed_also_one_that_never_reported(ctx: Context, client: TestClient):
    board.beat(ctx.db, "trader", NOW, status="busy", detail="wysylanie zlecenia", pid=42)
    processes = {p["name"]: p for p in client.get("/api/overview").json()["processes"]}
    assert list(processes) == ["trader", "collector", "agents", "api", "supervisor"]
    assert processes["trader"] == {
        "name": "trader", "label": "handel", "alive": True, "status": "busy", "detail": "wysylanie zlecenia",
        "as_of": "2027-01-05T15:00:00Z", "age_seconds": 0.0, "pid": 42,
    }  # fmt: skip
    assert processes["agents"] == {
        "name": "agents", "label": "agenci AI", "alive": False, "status": None, "detail": "", "as_of": None,
        "age_seconds": None, "pid": None,
    }  # fmt: skip


def test_a_silent_process_is_dead(ctx: Context, client: TestClient, clock: StoppedClock):
    beat_all(ctx)
    clock.sleep(90)
    alive = {p["name"]: p["alive"] for p in client.get("/api/overview").json()["processes"]}
    assert alive == {"trader": False, "collector": True, "agents": True, "api": True, "supervisor": True}


def test_a_sign_of_life_from_the_future_does_not_count(ctx: Context, client: TestClient):
    beat_all(ctx, NOW + timedelta(hours=2))
    assert not any(p["alive"] for p in client.get("/api/overview").json()["processes"])


def test_all_is_well_only_when_everybody_lives_and_the_data_is_fresh(
    ctx: Context, client: TestClient, clock: StoppedClock
):
    post_all(ctx)
    beat_all(ctx)
    assert client.get("/api/health").json() == {"now": "2027-01-05T15:00:00Z", "ok": True, "problems": []}
    assert client.get("/api/overview").json()["problems"] == []

    clock.sleep(65)
    board.beat(ctx.db, "trader", clock.now(), status="busy")
    problems = client.get("/api/health").json()["problems"]
    assert "Dane „rachunek” są sprzed 65 s." in problems
    assert len(problems) == 6


def test_a_dead_trader_is_one_problem_and_not_seven(ctx: Context, client: TestClient, clock: StoppedClock):
    post_all(ctx)
    beat_all(ctx)
    clock.sleep(200)
    data = client.get("/api/health").json()
    assert data["ok"] is False
    assert data["problems"] == [
        "Proces „handel” milczy od 3 min.",
        "Proces „panel” milczy od 3 min.",
        "Proces „nadzorca” milczy od 3 min.",
    ]


def test_a_new_desk_says_who_has_not_started(client: TestClient):
    problems = client.get("/api/health").json()["problems"]
    assert "Proces „handel” jeszcze się nie zgłosił." in problems
    assert len(problems) == 5


def test_an_error_reported_by_a_living_process_is_a_problem_but_less_functions_are_not(
    ctx: Context, client: TestClient
):
    post_all(ctx)
    beat_all(ctx)
    board.beat(ctx.db, "collector", NOW, status="error", detail="brak polaczenia")
    board.beat(ctx.db, "agents", NOW, status="degraded", detail="brak klucza")  # the owner's choice
    assert client.get("/api/health").json()["problems"] == [
        "Proces „zbieranie notowań” zgłasza błąd: brak polaczenia"
    ]


@pytest.mark.parametrize(("source", "problems"), [("mt5", 1), ("paper", 0)])
def test_an_account_that_is_not_a_demo_account_is_a_problem(
    ctx: Context, client: TestClient, source: str, problems: int
):
    post_all(ctx)
    beat_all(ctx)
    board.post(ctx.db, ACCOUNT.model_copy(update={"source": source, "is_demo": False}), NOW)
    found = client.get("/api/health").json()["problems"]
    assert len(found) == problems
    assert all("nie jest rachunkiem demo" in p for p in found)


# -- key figures ---------------------------------------------------------------------------------


def test_key_figures_count_finished_sessions_and_today_stands_apart(ctx: Context, client: TestClient):
    equity(ctx.db, datetime(2026, 9, 1, 15, tzinfo=UTC), 1000)
    for day in performance.sessions(date(2026, 9, 1), date(2027, 1, 4)):
        intent(ctx.db, datetime(day.year, day.month, day.day, 19, tzinfo=UTC), net=2.0, r=0.8)
    intent(ctx.db, NOW - timedelta(minutes=5), net=-50.0, r=-1.0)
    data = client.get("/api/overview").json()
    assert (data["last_20"]["sessions"], data["last_60"]["sessions"]) == (20, 60)
    assert data["last_20"]["daily_mean"] == pytest.approx(2.0)
    assert data["total"]["sessions"] == data["total"]["trades"] > 80
    assert (data["today"]["net"], data["today"]["trades"]) == (-50.0, 1)


def test_the_running_session_counts_from_the_hour_at_which_everything_is_closed(
    ctx: Context, client: TestClient, clock: StoppedClock
):
    equity(ctx.db, NOW, 1000)
    intent(ctx.db, NOW - timedelta(minutes=5), net=3.0, r=1.0)
    clock.moment = datetime(2027, 1, 5, 21, 44, tzinfo=UTC)
    assert client.get("/api/overview").json()["last_20"]["sessions"] == 0
    clock.moment = datetime(2027, 1, 5, 21, 45, tzinfo=UTC)  # 16:45 in New York
    data = client.get("/api/overview").json()
    assert (data["last_20"]["sessions"], data["last_20"]["net"]) == (1, 3.0)
    assert data["today"]["net"] == 3.0


@pytest.mark.parametrize(
    "hole",
    [{"net": None}, {"r_multiple": None}, {"net": math.inf}, {"r_multiple": -math.inf}, {"close_time": None}],
)
def test_a_closed_trade_without_a_result_is_left_out_of_every_sum(
    ctx: Context, client: TestClient, hole: dict[str, Any]
):
    # one damaged record must not take the page with the kill switch away, nor pass for a zero
    equity(ctx.db, NOW - timedelta(days=5), 1000)
    intent(ctx.db, NOW - timedelta(days=1), net=4.0, r=1.6)
    intent(ctx.db, NOW - timedelta(days=1), **{"net": 5.0, "r": 2.0} | hole)
    total = client.get("/api/overview").json()["total"]
    assert (total["trades"], total["net"], total["win_rate"]) == (1, 4.0, 1.0)
    assert sum(d["trades"] for d in client.get("/api/daily").json()["rows"]) == 1
    assert sum(m["trades"] for m in client.get("/api/monthly").json()["rows"]) == 1
    assert client.get("/api/strategies").json()["former"][0]["live"]["net"] == 4.0
    assert len(client.get("/api/trades").json()["rows"]) == 2


def test_a_replay_is_shown_at_the_moment_that_it_has_reached(ctx: Context, client: TestClient):
    # five sessions of March, looked at in January: by the clock of the server the last 20 are all empty
    for day in range(2, 7):
        equity(ctx.db, datetime(2026, 3, day, 15, tzinfo=UTC), 1000)
        intent(ctx.db, datetime(2026, 3, day, 19, tzinfo=UTC), net=3.0, r=1.2)
    end = datetime(2026, 3, 6, 21, 59, tzinfo=UTC)
    post_all(ctx, end)
    board.post(ctx.db, ACCOUNT.model_copy(update={"source": "replay"}), end)
    board.beat(ctx.db, "trader", end, status="ok")
    board.beat(ctx.db, "api", NOW, status="ok")
    data = client.get("/api/overview").json()
    assert data["now"] == data["account"]["as_of"] == "2026-03-06T21:59:00Z"
    for name in ("last_20", "last_60", "total"):
        assert (data[name]["sessions"], data[name]["trades"], data[name]["daily_mean"]) == (5, 5, 3.0)
    assert (data["today"]["day"], data["today"]["net"]) == ("2026-03-06", 3.0)
    assert data["account"]["stale"] is False
    # whether the programs run is a question about the present
    assert {p["name"]: p["alive"] for p in data["processes"] if p["as_of"]} == {"trader": False, "api": True}
    assert len(client.get("/api/daily").json()["rows"]) == 5
    assert len(client.get("/api/equity").json()["points"]) == 5
    assert [m["month"] for m in client.get("/api/monthly").json()["rows"]] == ["2026-03"]
    # the research and the money for the models are not part of what is played
    for page in ("lab", "ai"):
        assert parse(client.get(f"/api/{page}").json()["now"]) == NOW


def test_an_answer_does_not_mix_two_steps_of_a_replay(
    ctx: Context, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    # each of its steps is a minute further, and a view from the future would count as old
    moment = datetime(2026, 3, 6, 15, tzinfo=UTC)
    views = (
        ACCOUNT.model_copy(update={"source": "replay"}), TERMINAL, GATE, RISK,
        board.PositionsView(rows=[POSITION]), board.SymbolsView(rows=[QUOTE]),
    )  # fmt: skip
    board.post_all(ctx.db, views, moment)

    def restless(read: Callable[..., Any]) -> Callable[..., Any]:
        def reading(db: Database, sql: str, *args: Any) -> Any:
            nonlocal moment
            found = read(db, sql, *args)
            if "FROM board" in sql:
                moment += timedelta(minutes=1)
                board.post_all(db, views, moment)
            return found

        return reading

    for name in ("one", "query"):
        monkeypatch.setattr(Database, name, restless(getattr(Database, name)))
    data = client.get("/api/overview").json()
    seen = {name: data[name] for name in ("account", "terminal", "gate", "risk")}
    seen["positions"] = client.get("/api/positions").json()["table"]
    seen["quotes"] = client.get("/api/markets").json()["quotes"]
    assert {name: (view["stale"], view["age_seconds"]) for name, view in seen.items()} == dict.fromkeys(
        seen, (False, 0.0)
    )
    assert {view["as_of"] for view in list(seen.values())[:4]} == {data["now"]}
    assert data["today"]["open_profit"] == POSITION.profit


@pytest.mark.parametrize(
    ("rollover", "ended", "begun"),
    [
        # 17:00 in New York is 22:00 UTC in winter and 21:00 in summer
        (datetime(2027, 1, 5, 22, tzinfo=UTC), "2027-01-05", "2027-01-06"),
        (datetime(2027, 3, 12, 22, tzinfo=UTC), "2027-03-12", "2027-03-13"),
        (datetime(2027, 3, 15, 21, tzinfo=UTC), "2027-03-15", "2027-03-16"),
        (datetime(2027, 3, 31, 21, tzinfo=UTC), "2027-03-31", "2027-04-01"),
    ],
)
def test_the_day_changes_at_the_rollover_to_the_second(
    ctx: Context, client: TestClient, clock: StoppedClock, rollover: datetime, ended: str, begun: str
):
    equity(ctx.db, datetime(2026, 12, 1, tzinfo=UTC), 1000)
    second = timedelta(seconds=1)
    intent(ctx.db, rollover - second, net=1.0, r=0.4)
    clock.moment = rollover - second
    today = client.get("/api/overview").json()["today"]
    assert (today["day"], today["net"], today["trades"]) == (ended, 1.0, 1)
    clock.moment = rollover
    today = client.get("/api/overview").json()["today"]
    assert (today["day"], today["net"], today["trades"]) == (begun, 0.0, 0)
    last = client.get("/api/monthly").json()["rows"][-1]
    assert last["month"] == (begun if date.fromisoformat(begun).weekday() < 5 else ended)[:7]


@pytest.mark.parametrize(
    ("moment", "day", "session", "market_open", "flat_by"),
    [
        # Saturday noon; Sunday 18:30 in New York already belongs to Monday; the pause after five o'clock
        # belongs to the next day; Christmas Eve ends early
        (datetime(2027, 1, 9, 17, tzinfo=UTC), "2027-01-09", False, False, None),
        (datetime(2027, 1, 10, 23, 30, tzinfo=UTC), "2027-01-11", True, True, "2027-01-11T21:45:00Z"),
        (datetime(2027, 1, 11, 22, 30, tzinfo=UTC), "2027-01-12", True, False, "2027-01-12T21:45:00Z"),
        (datetime(2026, 12, 24, 15, tzinfo=UTC), "2026-12-24", True, True, "2026-12-24T17:45:00Z"),
        (datetime(2026, 12, 25, 15, tzinfo=UTC), "2026-12-25", False, True, None),
    ],
)
def test_today_follows_the_market_and_not_the_calendar(
    ctx: Context, client: TestClient, clock: StoppedClock,
    moment: datetime, day: str, session: bool, market_open: bool, flat_by: str | None,
):  # fmt: skip
    equity(ctx.db, datetime(2026, 12, 1, tzinfo=UTC), 1000)
    clock.moment = moment
    today = client.get("/api/overview").json()["today"]
    assert (today["day"], today["session"]) == (day, session)
    assert (today["market_open"], today["flat_by"]) == (market_open and session, flat_by)
    assert today["trades"] == 0


def test_results_of_the_other_mode_do_not_mix_in(ctx: Context, client: TestClient):
    equity(ctx.db, NOW - timedelta(days=3), 1000)
    intent(ctx.db, NOW - timedelta(days=1), net=7.0, r=1.0, mode="DEMO")
    assert client.get("/api/overview").json()["total"]["trades"] == 0
