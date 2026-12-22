"""Answers for the panel, computed from the database, the board and the published report of the lab.

Nothing here writes. The records come from other processes, some of them from older versions of this
program, so what cannot be understood is passed on as unknown and the rest of the page still works.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any, Literal, cast

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from desk import board, calendar_feed, performance, releases, scanner, switches
from desk.ai.budget import RESERVED, Budget
from desk.api import models
from desk.clock import flat_deadline, is_market_open, is_session, trading_day
from desk.context import Context
from desk.domain import Mode
from desk.lab import report
from desk.lab.universe import trials
from desk.lab.verdict import contradicted
from desk.markets import MARKETS
from desk.quant.regime import Regime
from desk.reports import AHEAD, alive, describe, discreet, private
from desk.store.db import Database, Event, dumps, iso, parse

#: The trader posts its views at every step; anything older means that it stopped or hangs.
FRESH = board.SILENCE["trader"]
#: The scanner runs every hour while the market is open.
SCAN_FRESH = timedelta(hours=2)
#: Most points of one chart.
POINTS = 1000
#: How far ahead the calendar is shown (the Fed meets every six or seven weeks), and how far back.
CALENDAR, YESTERDAY = timedelta(days=60), timedelta(days=1)
PROPOSALS = 50
REPORTS = 14
#: Records of this program are three levels deep; what is nested far deeper would overwhelm the reader.
DEPTH = 100
#: What is shorter is a placeholder and no secret; taking it out would eat the letters of every text.
SECRET = 5
#: Their names in the journal, see `desk.ai.runner`, which would bring in the whole client of the models.
AGENTS: tuple[models.Agent, ...] = ("auditor", "researcher", "scientist")
_EVERYTHING = 1_000_000  # sessions

LABELS: dict[models.ProcessName, str] = {
    "trader": "handel",
    "collector": "zbieranie notowań",
    "agents": "agenci AI",
    "api": "panel",
    "supervisor": "nadzorca",
}
#: What the trade gate examines. A condition that is missing here appears under its own name.
CONDITIONS = {
    "kill": "Wyłącznik awaryjny",
    "demo_account": "Rachunek demo",
    "connection": "Połączenie z brokerem",
    "trading_allowed": "Zgoda na handel automatyczny",
    "books": "Zapisy zgodne z brokerem",
    "calendar": "Pełny kalendarz publikacji",
    "halt": "Blokada handlu",
    "day": "Koniec dnia po stracie",
    "strategy": "Dopuszczona strategia",
    "signal": "Świeży sygnał",
    "quote": "Świeże notowanie",
    "spread": "Spread",
    "symbol_open": "Handel tym instrumentem",
    "time_left": "Czas do końca dnia",
    "release": "Przerwa wokół publikacji",
    "stop_distance": "Odległość stop lossa",
    "numbers": "Stan rachunku i stop loss",
    "volume": "Wielkość pozycji",
    "open_risk": "Łączne otwarte ryzyko",
    "daily_loss": "Limit straty dnia",
    "drawdown": "Limit obsunięcia",
    "symbol_free": "Jedna pozycja na instrument",
    "same_bet": "Jedna pozycja na ten sam zakład",
    "positions": "Limit otwartych pozycji",
    "trades_today": "Limit transakcji dziennie",
    "broker": "Kalkulator brokera",
    "money": "Strata według brokera",
    "margin": "Depozyt",
}


class NotFound(LookupError):
    """The question refers to something that does not exist. The text is meant for the owner."""


# -- overview ------------------------------------------------------------------------------------


def overview(ctx: Context) -> models.Overview:
    views = _views(ctx.db)
    now = _now(ctx, views)
    origin = _origin(ctx)
    history = _history(ctx.db, origin.mode, now)
    finished = [d for d in history if _finished(d.day, now)]
    short, long = performance.WINDOWS
    gate = _posted(views, board.GateView)
    account = _posted(views, board.AccountView)
    risk = _posted(views, board.RiskView)
    terminal = _posted(views, board.TerminalView)
    processes = _processes(ctx)
    return models.Overview(
        now=now,
        origin=origin,
        kill=kill(ctx),
        gate=gate and models.TradeGate(**_seen(gate.time, now), **_fields(gate.value, models.TradeGate)),
        account=account and _account(account, now),
        risk=risk and models.Risk(**_seen(risk.time, now), **_fields(risk.value, models.Risk)),
        terminal=terminal
        and models.Terminal(**_seen(terminal.time, now), **_fields(terminal.value, models.Terminal)),
        processes=processes,
        today=_today(views, now, history),
        last_20=_figures(finished[-short:]),
        last_60=_figures(finished[-long:]),
        total=_figures(finished),
        problems=_problems(views, processes, now),
    )


def health(ctx: Context) -> models.Health:
    views = _views(ctx.db)
    now = _now(ctx, views)
    problems = _problems(views, _processes(ctx), now)
    return models.Health(now=now, ok=not problems, problems=problems)


def kill(ctx: Context) -> models.Kill:
    reason = switches.killed(ctx.db, ctx.state_dir)
    # somebody may use the switch between the two questions; the answer keeps to the first one
    control = ctx.db.control("kill") if reason else None
    if control is not None and control.value == "off":
        control = None
    return models.Kill(
        engaged=bool(reason),
        # without the introduction that names the switch and the person: the panel shows both itself
        reason=reason.partition(": ")[2] or reason or None,
        since=control and control.ts,
        actor=control and control.actor,
    )


def _account(posted: board.Posted[board.AccountView], now: datetime) -> models.Account:
    fields = _fields(posted.value, models.Account)
    return models.Account(**_seen(posted.time, now), **fields | {"login": f"***{posted.value.login[-2:]}"})


def _today(views: _Views, now: datetime, history: Sequence[performance.Day]) -> models.Today:
    day = trading_day(now)
    session = is_session(day)
    closed = history[-1] if history and history[-1].day == day else performance.Day(day)
    posted = _posted(views, board.PositionsView)
    fresh = posted.value.rows if posted is not None and not _stale(posted.time, now) else None
    return models.Today(
        day=day,
        session=session,
        market_open=session and is_market_open(now),
        flat_by=flat_deadline(day) if session else None,
        net=closed.net,
        trades=closed.trades,
        open_profit=None if fresh is None else sum((p.profit for p in fresh), 0.0),
    )


def _processes(ctx: Context) -> list[models.Process]:
    """Whether a program runs is a question about the present, for a replay as well."""
    now, beats = ctx.clock.now(), board.beats(ctx.db)
    found = []
    for name, label in LABELS.items():
        beat = beats.get(name)
        found.append(
            models.Process(
                name=name,
                label=label,
                alive=beat is not None and alive(beat, now),
                status=None if beat is None else _known(_STATUS, beat.status),
                detail="" if beat is None else beat.detail,
                as_of=None if beat is None else beat.time,
                age_seconds=None if beat is None else _age(beat.time, now),
                pid=None if beat is None else beat.pid,
            )
        )
    return found


def _problems(views: _Views, processes: Sequence[models.Process], now: datetime) -> list[str]:
    found = []
    for p in processes:
        if p.age_seconds is None:
            found.append(f"Proces „{p.label}” jeszcze się nie zgłosił.")
        elif not p.alive:
            found.append(f"Proces „{p.label}” milczy od {_span(p.age_seconds)}.")
        elif p.status == "error":
            found.append(f"Proces „{p.label}” zgłasza błąd: {p.detail}")
    if not any(p.name == "trader" and p.alive for p in processes):
        return found  # that its data is old follows from this
    account = _posted(views, board.AccountView)
    if account is not None and account.value.source == "mt5" and not account.value.is_demo:
        found.append("Zalogowany rachunek nie jest rachunkiem demo. System nie wyśle żadnego zlecenia.")
    expected = {
        "rachunek": account,
        "MetaTrader": _posted(views, board.TerminalView),
        "bramka zleceń": _posted(views, board.GateView),
        "limity ryzyka": _posted(views, board.RiskView),
        "pozycje": _posted(views, board.PositionsView),
        "notowania": _posted(views, board.SymbolsView),
    }
    for label, posted in expected.items():
        if posted is None:
            found.append(f"Program handlowy nie podał danych: {label}.")
        elif _stale(posted.time, now):
            found.append(f"Dane „{label}” są sprzed {_span(_age(posted.time, now))}.")
    return found


# -- positions and results -----------------------------------------------------------------------


def positions(ctx: Context) -> models.Positions:
    views = _views(ctx.db)
    now, posted = _now(ctx, views), _posted(views, board.PositionsView)
    table = posted and models.PositionTable(
        **_seen(posted.time, now),
        rows=[
            models.Position(**_fields(p, models.Position) | {"sl": p.sl or None, "tp": p.tp or None})
            for p in posted.value.rows
        ],
    )
    orders = ctx.db.query(
        "SELECT * FROM intents WHERE state IN ('PENDING', 'SENT', 'UNKNOWN', 'CLOSING')"
        " ORDER BY updated DESC, id DESC"
    )
    return models.Positions(
        now=now,
        origin=_origin(ctx),
        table=table,
        unsettled=[
            models.Unsettled(
                intent_id=r["id"],
                strategy_id=r["strategy_id"],
                market=_text(r["market"]),
                symbol=r["symbol"],
                side=r["side"],
                volume=_number(r["volume"]) or 0.0,
                mode=r["mode"],
                state=r["state"],
                updated=parse(r["updated"]),
                message=_text(r["message"]),
            )
            for r in orders
        ],
    )


def trades(ctx: Context, mode: models.Mode | None, before: str | None, limit: int) -> models.Trades:
    origin = _origin(ctx, mode)
    closed = "COALESCE(close_time, updated)"
    if before is not None and not ctx.db.query(
        "SELECT 1 FROM intents WHERE id = ? AND mode = ? AND state = 'CLOSED'", (before, origin.mode)
    ):
        raise NotFound("Nie ma takiej zamkniętej transakcji.")
    rows = ctx.db.query(
        f"SELECT *, {closed} AS closed FROM intents WHERE mode = :mode AND state = 'CLOSED'"  # noqa: S608
        f" AND (:before IS NULL OR ({closed}, id) < (SELECT {closed}, id FROM intents WHERE id = :before))"
        " ORDER BY closed DESC, id DESC LIMIT :limit",
        {"mode": origin.mode, "before": before, "limit": limit + 1},
    )
    page = [_trade(r) for r in rows[:limit]]
    return models.Trades(
        now=_now(ctx),
        origin=origin,
        rows=page,
        next=page[-1].intent_id if len(rows) > limit else None,
    )


def _trade(row: sqlite3.Row) -> models.Trade:
    wanted, filled = _number(row["requested_price"]), _number(row["fill_price"])
    # zero for a position that the program found without a stop loss
    risk = _number(row["risk_money"]) or None
    return models.Trade(
        intent_id=row["id"],
        strategy_id=row["strategy_id"],
        market=_text(row["market"]),
        symbol=row["symbol"],
        side=row["side"],
        volume=_number(row["fill_volume"]) or _number(row["volume"]) or 0.0,
        opened=_moment(row["fill_time"]),
        closed=parse(row["closed"]),
        entry=filled,
        exit=_number(row["close_price"]),
        sl=_number(row["sl"]) or None,
        tp=_number(row["tp"]) or None,
        exit_reason=_known(_EXIT_REASON, row["exit_reason"]),
        risk=risk,
        slippage=None if wanted is None or filled is None else _number(row["side"] * (filled - wanted)),
        gross=_number(row["gross"]),
        costs=_number(row["costs"]),
        net=_number(row["net"]),
        r=_number(row["r_multiple"]) if risk is not None else None,
    )


_READING = ("balance", "equity", "low", "high", "open_risk")


def equity(ctx: Context, mode: models.Mode | None, days: int) -> models.Equity:
    now = _now(ctx)
    origin = _origin(ctx, mode)
    asked = {"mode": origin.mode, "since": iso(now - timedelta(days=days))}
    ends = ctx.db.query(
        "SELECT ts FROM equity WHERE mode = :mode AND ts >= :since ORDER BY ts LIMIT 1", asked
    )
    ends += ctx.db.query("SELECT ts FROM equity WHERE mode = :mode ORDER BY ts DESC LIMIT 1", asked)
    span = parse(ends[-1]["ts"]) - parse(ends[0]["ts"]) if ends else timedelta(0)
    # there is one reading in every minute, so only whole minutes give intervals of equal contents
    step = 60 * max(1, math.ceil(span / timedelta(minutes=POINTS)))
    rows = ctx.db.query(
        "WITH part AS (SELECT MAX(ts) AS ts, MIN(equity) AS low, MAX(equity) AS high FROM equity"
        " WHERE mode = :mode AND ts >= :since GROUP BY CAST(strftime('%s', ts) AS INTEGER) / :step)"
        # CROSS JOIN fixes the order of the tables; in the other one SQLite needs minutes instead of moments
        " SELECT e.*, part.low, part.high FROM part"
        " CROSS JOIN equity AS e ON e.mode = :mode AND e.ts = part.ts ORDER BY part.ts",
        asked | {"step": step},
    )
    return models.Equity(
        now=now,
        origin=origin,
        # from the first minute of one interval to the last minute of the next
        step_seconds=2 * step - 60,
        points=[
            models.EquityPoint(time=parse(r["ts"]), **{name: r[name] for name in _READING})
            for r in rows
            if all(_number(r[name]) is not None for name in _READING)
        ],
    )


def daily(ctx: Context, mode: models.Mode | None, sessions: int) -> models.Daily:
    now = _now(ctx)
    origin = _origin(ctx, mode)
    short, long = performance.WINDOWS
    # the averages of the first rows reach further back than the list itself
    history = _history(ctx.db, origin.mode, now, sessions + long - 1)

    def mean(last: int, window: int) -> float | None:
        if last + 1 < window or not _finished(history[last].day, now):
            return None
        return performance.metrics(history[last + 1 - window : last + 1]).daily_mean

    return models.Daily(
        now=now,
        origin=origin,
        rows=[
            models.DayResult(
                day=d.day,
                finished=_finished(d.day, now),
                net=d.net,
                r=sum(r.r for r in d.results),
                trades=d.trades,
                mean_20=mean(i, short),
                mean_60=mean(i, long),
            )
            for i, d in list(enumerate(history))[-sessions:]
        ],
    )


def costs(ctx: Context, mode: models.Mode | None) -> models.CostCheck:
    now = _now(ctx)
    origin = _origin(ctx, mode)
    found = performance.costs(ctx.db, Mode(origin.mode), trading_day(now), performance.WINDOWS[0])
    return models.CostCheck(
        now=now, origin=origin, costs=found and models.Costs(**asdict(found), dear=found.dear)
    )


def monthly(ctx: Context, mode: models.Mode | None) -> models.Monthly:
    now = _now(ctx)
    origin = _origin(ctx, mode)
    history = _history(ctx.db, origin.mode, now)
    switched = ctx.db.query("SELECT ts FROM events WHERE kind = 'risk' AND ref = ?", (f"part:{origin.mode}",))
    mixed = {trading_day(parse(e["ts"])).replace(day=1) for e in switched}  # two amounts in one month
    rows = []
    for (year, month), group in groupby(history, key=lambda d: (d.day.year, d.day.month)):
        begin, end = date(year, month, 1), date(year + month // 12, month % 12 + 1, 1)
        first = ctx.db.one(
            "SELECT equity FROM equity WHERE mode = ? AND ts >= ? AND ts < ? ORDER BY ts LIMIT 1",
            (origin.mode, iso(performance.opening(begin)), iso(performance.opening(end))),
        )
        start = None if first is None else _number(first["equity"])
        figures = performance.metrics(list(group))
        rows.append(
            models.Month(
                **asdict(figures),
                month=f"{begin:%Y-%m}",
                start_equity=start,
                growth=figures.net / start if start and start > 0 and begin not in mixed else None,
            )
        )
    return models.Monthly(now=now, origin=origin, rows=rows)


# -- strategies and research ---------------------------------------------------------------------


def strategies(ctx: Context, mode: models.Mode | None) -> models.Strategies:
    now = _now(ctx)
    origin = _origin(ctx, mode)
    history = _history(ctx.db, origin.mode, now)
    last = {
        r["strategy_id"]: _moment(r["closed"])
        for r in ctx.db.query(
            "SELECT strategy_id, MAX(close_time) AS closed FROM intents"
            " WHERE mode = ? AND state = 'CLOSED' GROUP BY strategy_id",
            (origin.mode,),
        )
    }

    def live(name: str) -> models.Figures:
        return _figures(
            [performance.Day(d.day, tuple(r for r in d.results if r.strategy_id == name)) for d in history]
        )

    listed = ctx.db.query("SELECT * FROM strategies ORDER BY id")
    known = {r["id"] for r in listed}
    tested = {t.id: t for t in trials()}
    return models.Strategies(
        now=now,
        origin=origin,
        experiments=switches.experiments(ctx.db),
        rows=[
            models.Strategy(
                id=r["id"],
                family=r["family"],
                version=r["version"],
                params=_object(r["params"]),
                fingerprint=r["fingerprint"],
                current=r["id"] in tested
                and tested[r["id"]].unchanged(r["fingerprint"], _names(r["symbols"])),
                symbols=_names(r["symbols"]),
                status=r["status"],
                reason=r["reason"],
                verdict=_known(_VERDICT, _object(r["evidence"]).get("verdict")),
                updated=parse(r["updated"]),
                live=live(r["id"]),
                last_trade=last.get(r["id"]),
            )
            for r in listed
        ],
        former=[
            models.FormerStrategy(id=name, live=live(name), last_trade=closed)
            for name, closed in sorted(last.items())
            if name not in known
        ],
    )


def lab(ctx: Context) -> models.Lab:
    path = ctx.settings.home / "research" / "results.json"
    found, problem, name = None, None, "Raport z badań (research/results.json)"
    try:
        found = report.load(path)
    except (OSError, ValueError):
        problem = f"{name} jest uszkodzony albo pochodzi z innej wersji programu."
    if found and contradicted(found):
        found = None
        problem = (
            f"{name} jest sprzeczny: ocena strategii nie wynika z liczb, które stoją obok niej. "
            "System go nie przyjmuje i zostaje przy poprzednich wynikach."
        )
    return models.Lab(now=ctx.clock.now(), report=found, problem=problem)


# -- decisions and alerts ------------------------------------------------------------------------


#: SQLite ends the whole query at one damaged payload. The 2 lets in the NaN that Python writes.
_READABLE = "CASE WHEN json_valid(payload, 2) THEN payload END"


def decisions(
    ctx: Context, before: int | None, limit: int, only: Literal["refused", "accepted"] | None
) -> models.Decisions:
    rows = ctx.db.query(
        "SELECT id, ts, payload FROM events WHERE kind = 'gate' AND (:before IS NULL OR id < :before)"  # noqa: S608
        f" AND (:ok IS NULL OR json_type({_READABLE}, '$.ok') = :ok) ORDER BY id DESC LIMIT :limit",
        {"before": before, "ok": only and {"refused": "false", "accepted": "true"}[only], "limit": limit + 1},
    )
    page = [(r["id"], parse(r["ts"]), _object(r["payload"])) for r in rows[:limit]]
    names = {name for _, _, payload in page if (name := _text(payload.get("intent")))}
    orders = _orders(ctx.db, names, after=page[-1][0] if page else 0)
    states = {
        r["id"]: r["state"]
        for r in ctx.db.query(
            "SELECT id, state FROM intents WHERE id IN (SELECT value FROM json_each(?))",
            (dumps(sorted(names)),),
        )
    }
    changes = ctx.db.query(
        "SELECT id, payload FROM events WHERE kind = 'control' AND ref = 'mode' ORDER BY id"
    )
    switched = [r["id"] for r in changes]

    def mode(event: int) -> models.Mode:
        """The rule of `switches.mode`, applied to the last change before the decision."""
        past = bisect_right(switched, event)
        demo = past > 0 and _object(changes[past - 1]["payload"]).get("value") == Mode.DEMO
        return "DEMO" if demo else "DRY_RUN"

    return models.Decisions(
        now=_now(ctx),
        rows=[
            models.Decision(
                id=number,
                time=time,
                mode=mode(number),
                ok=_known(_BOOL, p.get("ok")),
                intent_id=(name := _text(p.get("intent"))),
                strategy_id=_text(p.get("strategy")),
                market=_text(p.get("market")),
                symbol=_text(p.get("symbol")),
                side=_known(_SIDE, p.get("side")),
                signal_time=_moment(p.get("signal_time")),
                volume=_number(p.get("volume")),
                risk=_number(p.get("risk")),
                checks=_checks(p.get("checks")),
                state=states.get(name),
                orders=orders.get(name or "", []),
            )
            for number, time, p in page
        ],
        next=page[-1][0] if len(rows) > limit else None,
    )


def _checks(value: object) -> list[models.DecisionCheck]:
    return [
        models.DecisionCheck(
            name=(name := _text(c.get("name")) or ""),
            label=CONDITIONS.get(name, name),
            ok=_known(_BOOL, c.get("ok")),
            detail=_text(c.get("detail")) or "",
        )
        for c in _records(value)
    ]


def _orders(db: Database, names: set[str], after: int) -> dict[str, list[models.OrderStep]]:
    """Answers of the broker for these intents. An order is always younger than the decision behind it."""
    found: dict[str, list[models.OrderStep]] = {}
    if not names:
        return found
    rows = db.query(
        "SELECT ts, payload FROM events WHERE kind = 'order' AND id > ?"  # noqa: S608
        f" AND json_extract({_READABLE}, '$.intent') IN (SELECT value FROM json_each(?)) ORDER BY id",
        (after, dumps(sorted(names))),
    )
    for r in rows:
        p = _object(r["payload"])
        step = models.OrderStep(
            time=parse(r["ts"]),
            action=_known(_ACTION, p.get("action")),
            outcome=_known(_OUTCOME, p.get("outcome")),
            code=_known(_INT, p.get("code")),
            message=_text(p.get("message")) or "",
            price=_number(p.get("price")) or None,
            volume=_number(p.get("volume")) or None,
        )
        found.setdefault(str(p.get("intent")), []).append(step)
    return found


def alerts(ctx: Context, before: int | None, limit: int) -> models.Alerts:
    rows = ctx.db.query(
        "SELECT * FROM events WHERE severity IN ('warning', 'critical') AND (:before IS NULL OR id < :before)"
        " ORDER BY id DESC LIMIT :limit",
        {"before": before, "limit": limit + 1},
    )
    page, hide = [_event(r) for r in rows[:limit]], private(ctx)

    def clean(text: str) -> str:
        return discreet(text, hide)

    return models.Alerts(
        now=_now(ctx),
        rows=[
            models.Alert(
                id=e.id,
                time=e.ts,
                severity="critical" if e.severity == "critical" else "warning",
                kind=e.kind,
                actor=e.actor,
                ref=e.ref,
                text=clean(describe(e)),
                payload={k: _plain(v, clean) for k, v in e.payload.items()},
            )
            for e in page
        ],
        next=page[-1].id if len(rows) > limit else None,
    )


# -- markets and calendar ------------------------------------------------------------------------


_REGIMES = {float(kind): kind.name for kind in Regime if kind is not Regime.UNKNOWN}


def markets(ctx: Context) -> models.Markets:
    views = _views(ctx.db)
    now, posted = _now(ctx, views), _posted(views, board.SymbolsView)
    scan = None
    if (time := scanner.scanned_at(ctx.db)) is not None:
        # nobody scans while the market sleeps, so the last scan of Friday stays the newest there can be
        old = _last_open(now) - time > SCAN_FRESH or time - now > AHEAD
        seen = _seen(time, now) | {"stale": old}
        rows = [
            models.ScanRow(
                market=r.market,
                symbol=r.symbol,
                eligible=r.eligible,
                score=_number(r.score) or 0.0,
                reasons=list(r.reasons),
                metrics=_measured(r.metrics),
            )
            for r in scanner.latest(ctx.db)
        ]
        scan = models.Scan(**seen, rows=rows)
    quotes = posted and models.MarketTable(
        **_seen(posted.time, now), rows=[_quote(view) for view in posted.value.rows]
    )
    return models.Markets(now=now, quotes=quotes, scan=scan)


def _measured(metrics: Mapping[str, float]) -> models.ScanMetrics:
    found: dict[str, Any] = {name: _number(metrics.get(name)) for name in models.ScanMetrics.model_fields}
    found["regime"] = _REGIMES.get(found["regime"])
    return models.ScanMetrics(**found)


def _quote(view: board.SymbolView) -> models.MarketQuote:
    known = MARKETS.get(view.market)
    fields = _fields(view, models.MarketQuote)
    if view.quote_time is None:
        fields |= {"bid": None, "ask": None, "spread": None}
    return models.MarketQuote(**fields, group=known and _known(_GROUP, known.group.value))


def calendar(ctx: Context) -> models.Calendar:
    now = _now(ctx)
    events = calendar_feed.upcoming(ctx.db, now - YESTERDAY, YESTERDAY + CALENDAR)
    blackouts = ctx.db.query("SELECT * FROM blackouts WHERE stop > ? ORDER BY start, id", (iso(now),))
    return models.Calendar(
        now=now,
        sources=[_source(ctx.db, s.name, s.label) for s in (calendar_feed.FOREXFACTORY, calendar_feed.FED)],
        events=[models.CalendarEvent(**asdict(e)) for e in events],
        blackouts=[
            models.Blackout(
                id=r["id"],
                start=parse(r["start"]),
                stop=parse(r["stop"]),
                symbols=_names(r["symbols"]),
                reason=r["reason"],
                source=r["source"],
                active=parse(r["start"]) <= now,
            )
            for r in blackouts
        ],
        missing=releases.missing(releases.official(), now),
    )


def _source(db: Database, name: str, label: str) -> models.CalendarSource:
    """Attempts to download are in the journal: `info` when it went well, `warning` when not."""
    good = db.one(
        "SELECT MAX(ts) AS ts FROM events WHERE kind = 'calendar' AND ref = ? AND severity = 'info'", (name,)
    )
    last = db.one(
        "SELECT * FROM events WHERE kind = 'calendar' AND ref = ? ORDER BY id DESC LIMIT 1", (name,)
    )
    return models.CalendarSource(
        name=name,
        label=label,
        as_of=_moment(good["ts"]) if good is not None else None,
        problem=describe(_event(last)) if last is not None and last["severity"] != "info" else None,
    )


# -- AI ------------------------------------------------------------------------------------------


def ai(ctx: Context) -> models.Ai:
    now, limits = ctx.clock.now(), ctx.settings.ai
    budget = Budget(ctx.db, limits, ctx.clock)
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    usage = ctx.db.query(
        "SELECT role, model, COUNT(*) AS calls, SUM(status NOT IN ('ok', :reserved)) AS failed,"
        " SUM(input_tokens + cache_read_tokens + cache_write_tokens) AS input_tokens,"
        " SUM(output_tokens) AS output_tokens, SUM(COALESCE(cost_usd, reserved_usd)) AS cost"
        " FROM ai_calls WHERE ts >= :month GROUP BY role, model ORDER BY role, model",
        {"month": iso(month), "reserved": RESERVED},
    )
    runs = ctx.db.query(
        "SELECT * FROM events WHERE id IN (SELECT MAX(id) FROM events WHERE kind = 'ai'"
        " AND ref IN (SELECT value FROM json_each(?)) GROUP BY ref) ORDER BY ref",
        (dumps(AGENTS),),
    )
    proposals = ctx.db.query("SELECT * FROM proposals ORDER BY id DESC LIMIT ?", (PROPOSALS,))
    return models.Ai(
        now=now,
        enabled=limits.enabled,
        key_present=bool(ctx.secrets.anthropic_api_key),
        spending=models.AiSpending(
            today=budget.spent_today(),
            today_limit=limits.daily_usd,
            month=budget.spent_month(),
            month_limit=limits.monthly_usd,
        ),
        usage=[models.AiUsage(**dict(r)) for r in usage],
        runs=[
            models.AiRun(
                role=e.ref,
                time=e.ts,
                ok=_known(_BOOL, e.payload.get("ok")),
                text=discreet(describe(e), private(ctx)),
            )
            for e in map(_event, runs)
        ],
        reports=[r for role in AGENTS for r in _reports(ctx, role, 1)],
        proposals=[
            models.Proposal(
                id=r["id"],
                time=parse(r["ts"]),
                source=r["source"],
                kind=r["kind"],
                hypothesis=next(iter(_all(models.AiHypothesis, [payload := _object(r["payload"])])), None),
                payload=payload,
                status=r["status"],
                decided_at=_moment(r["decided_at"]),
                decided_by=_text(r["decided_by"]),
                note=r["note"],
            )
            for r in proposals
        ],
    )


def reports(ctx: Context, role: models.Agent) -> models.AiReports:
    return models.AiReports(now=ctx.clock.now(), rows=_reports(ctx, role, REPORTS))


def _reports(ctx: Context, role: models.Agent, count: int) -> list[models.AiReport]:
    rows = ctx.db.query(
        "SELECT r.*, COALESCE(c.cost_usd, c.reserved_usd) AS cost FROM ai_reports AS r"
        " LEFT JOIN ai_calls AS c ON c.id = r.call_id WHERE r.role = ? ORDER BY r.id DESC LIMIT ?",
        (role, count),
    )
    return [_report(ctx, r) for r in rows]


def _report(ctx: Context, row: sqlite3.Row) -> models.AiReport:
    content = _object(row["content"])
    items = {i.id: i for i in _all(models.AiItem, _records(_json(row["sources"])))}

    def quoted(name: str) -> list[dict[str, Any]]:
        """The records with the announcement itself in place of its number."""
        return [r | {"item": items.get(str(r.get("item_id")))} for r in _records(content.get(name))]

    findings = [r | {"events": _entries(ctx, r.get("events"))} for r in _records(content.get("findings"))]
    dropped = [_known(_INT, n) for name, n in content.items() if name.startswith("dropped_")]
    return models.AiReport(
        id=row["id"],
        time=parse(row["ts"]),
        role=row["role"],
        model=row["model"],
        cost=row["cost"],
        session=_day(content.get("session")),
        summary=_text(content.get("summary")),
        claims=_all(models.AiClaim, quoted("claims")),
        blackouts=_all(models.AiBlackout, quoted("windows")),
        findings=_all(models.AiFinding, findings),
        hypotheses=_all(models.AiHypothesis, _records(content.get("hypotheses"))),
        caveat=_text(content.get("caveat")),
        discarded=sum(n or 0 for n in dropped),
        items=list(items.values()),
        content=content,
    )


def _entries(ctx: Context, numbers: object) -> list[models.JournalEntry]:
    rows = ctx.db.query(
        "SELECT * FROM events WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id", (dumps(numbers),)
    )
    return [
        models.JournalEntry(
            id=e.id,
            time=e.ts,
            kind=e.kind,
            text=discreet(_in_words(e.payload) if e.kind == "gate" else describe(e), private(ctx)),
        )
        for e in map(_event, rows)
    ]


def _event(row: sqlite3.Row) -> Event:
    payload = _object(row["payload"])
    return Event(row["id"], parse(row["ts"]), row["actor"], row["kind"], row["severity"], row["ref"], payload)


def _in_words(decision: Mapping[str, Any]) -> str:
    """The gate writes down conditions and no sentence."""
    said = {True: "sygnał przyjęty", False: "sygnał odrzucony", None: "decyzja bramki"}
    against = [c.detail or c.label for c in _checks(decision.get("checks")) if c.ok is False]
    return ": ".join(filter(None, (said[_known(_BOOL, decision.get("ok"))], "; ".join(against))))


# -- whose money, how old ------------------------------------------------------------------------


type _Views = Mapping[str, sqlite3.Row]


def _views(db: Database) -> _Views:
    """Everything that the trader has posted, read at once. One by one the views of an answer could come from
    two of its steps, and in a replay those are minutes apart."""
    return {r["name"]: r for r in db.query("SELECT name, ts, payload FROM board")}


def _now(ctx: Context, views: _Views | None = None) -> datetime:
    """The moment that an answer about the desk's work is about. For a replay it is the one that the replay
    has reached: on the clock of the server its last sessions would be months of nothing."""
    account = _posted(_views(ctx.db) if views is None else views, board.AccountView)
    if account is not None and account.value.source == "replay":
        return account.time
    return ctx.clock.now()


def _origin(ctx: Context, mode: models.Mode | None = None) -> models.Origin:
    """A replay has a database of its own, so what the trader says about it holds for every row here."""
    chosen = mode or ("DEMO" if switches.mode(ctx.db) is Mode.DEMO else "DRY_RUN")
    account = _posted(_views(ctx.db), board.AccountView)
    source: models.Source = "mt5" if chosen == "DEMO" else "paper"
    if account is not None and account.value.source == "replay":
        source = "replay"
    same = account is not None and account.value.source == source
    return models.Origin(
        mode=chosen, source=source, currency=account.value.currency if account is not None and same else None
    )


def _posted[
    V: (
        board.AccountView,
        board.GateView,
        board.PositionsView,
        board.RiskView,
        board.SymbolsView,
        board.TerminalView,
    )
](views: _Views, view: type[V]) -> board.Posted[V] | None:
    """The last view of this kind. One that another version of the program wrote counts as not posted."""
    row = views.get(view.__name__)
    if row is None:
        return None
    try:
        return board.Posted(view.model_validate_json(row["payload"]), parse(row["ts"]))
    except ValidationError:
        return None


def _seen(time: datetime, now: datetime) -> dict[str, Any]:
    return {"as_of": time, "age_seconds": _age(time, now), "stale": _stale(time, now)}


def _age(time: datetime, now: datetime) -> float:
    return max((now - time).total_seconds(), 0.0)


def _stale(time: datetime, now: datetime, limit: timedelta = FRESH) -> bool:
    return not -AHEAD <= now - time <= limit


def _span(seconds: float) -> str:
    for size, unit in ((86400, "dni"), (3600, "godz."), (60, "min")):
        if seconds >= 2 * size:
            return f"{int(seconds // size)} {unit}"
    return f"{int(seconds)} s"


def _last_open(now: datetime) -> datetime:
    """The last moment at which the market was open. It opens and closes on the hour."""
    if is_market_open(now):
        return now
    hour, end = timedelta(hours=1), now.replace(minute=0, second=0, microsecond=0)
    while not is_market_open(end - hour):
        end -= hour
    return end


def _finished(day: date, now: datetime) -> bool:
    """By then every position is closed and nothing new is opened until the next session."""
    return flat_deadline(day) <= now


def _history(
    db: Database, mode: models.Mode, now: datetime, sessions: int = _EVERYTHING
) -> list[performance.Day]:
    """The last sessions. A trade without a result is no part of any sum; the list of trades shows it."""
    return [
        performance.Day(d.day, tuple(r for r in d.results if None not in (_number(r.net), _number(r.r))))
        for d in performance.days(db, Mode(mode), trading_day(now), sessions)
    ]


def _figures(period: Sequence[performance.Day]) -> models.Figures:
    return models.Figures(**asdict(performance.metrics(period)))


# -- reading what others wrote -------------------------------------------------------------------

_BOOL = TypeAdapter[bool](bool)
_INT = TypeAdapter[int](int)
_SIDE = TypeAdapter[models.Side](models.Side)
_EXIT_REASON = TypeAdapter[models.ExitReason](models.ExitReason)
_OUTCOME = TypeAdapter[models.Outcome](models.Outcome)
_ACTION = TypeAdapter[Literal["open", "close"]](Literal["open", "close"])
_STATUS = TypeAdapter[models.ProcessStatus](models.ProcessStatus)
_GROUP = TypeAdapter[models.Group](models.Group)
_VERDICT = TypeAdapter[report.Verdict](report.Verdict)


def _known[T](kind: TypeAdapter[T], value: object) -> T | None:
    """The value, if this version of the program knows it."""
    try:
        return kind.validate_python(value, strict=True)
    except ValidationError:
        return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _moment(value: object) -> datetime | None:
    try:
        moment = parse(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return moment if moment is not None and moment.tzinfo is not None else None


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _records(value: object) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict) and v] if isinstance(value, list) else []


def _all[M: BaseModel](kind: type[M], records: Sequence[Mapping[str, Any]]) -> list[M]:
    """The records that have the expected fields. An empty text means that something is not known."""
    found = []
    for record in records:
        fields = {name: record.get(name) for name in kind.model_fields}
        with suppress(ValidationError):
            found.append(kind.model_validate({k: None if v == "" else v for k, v in fields.items()}))
    return found


def _fields(source: BaseModel, target: type[BaseModel]) -> dict[str, Any]:
    """The fields that both models have; a new field of the trader must not break the panel."""
    return source.model_dump(include=set(target.model_fields))


def _json(text: str) -> JsonValue:
    try:
        return _plain(json.loads(text))
    except (ValueError, RecursionError):
        return None


def _object(text: str) -> dict[str, JsonValue]:
    value = _json(text)
    return value if isinstance(value, dict) else {}


def _names(text: str) -> list[str]:
    """Names of markets, as JSON or separated by commas."""
    value = _json(text)
    return [str(v) for v in value] if isinstance(value, list | dict) else text.replace(",", " ").split()


def _whole(text: str) -> str:
    """JSON can hold half of a character, such as an emoji that was cut in two; no answer can."""
    return text.encode(errors="replace").decode()


def _plain(value: Any, say: Callable[[str], str] = _whole, depth: int = 0) -> JsonValue:
    """JSON as browsers read it: Python also writes NaN and Infinity, which they refuse."""
    if depth > DEPTH:
        raise RecursionError
    if isinstance(value, dict):
        return {say(str(k)): _plain(v, say, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v, say, depth + 1) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return say(value) if isinstance(value, str) else value


# -- what must not leave the server --------------------------------------------------------------


def hushed[T](answer: T, hide: Sequence[str]) -> T:
    """The answer without the secrets and without the full number of the account. Texts of the broker, of the
    models and of failed programs are stored as they come, and most fields pass them on."""
    marks = [
        rf"(?<!\w){text}(?!\w)" if text.isdigit() else re.escape(text) for text in hide if len(text) >= SECRET
    ]
    known = re.compile("|".join(marks))

    def masked(text: str) -> str:
        return known.sub(lambda found: f"***{found[0][-2:]}" if found[0].isdigit() else "***", text)

    def walk(value: Any) -> Any:
        if isinstance(value, BaseModel):
            # its own numbers are amounts and ids; in a field of JSON a number can be anything
            texts = {name: walk(part) for name, part in value if not isinstance(part, int | float)}
            return value.model_copy(update=texts)
        if isinstance(value, dict):
            return {walk(name): walk(part) for name, part in value.items()}
        if isinstance(value, list):
            return [walk(part) for part in value]
        if isinstance(value, str) or (isinstance(value, int) and str(value) in hide):
            return masked(str(value))
        return value

    return cast("T", walk(answer)) if marks else answer
