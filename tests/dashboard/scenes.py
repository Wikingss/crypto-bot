"""Fills a temporary desk through the real modules and serves the real panel from it, for the eye.

    .venv/bin/python -m tests.dashboard.scenes normal --port 8123

Every figure in here is made up. The clock stands still, so the same scene always looks the same. The
state is gone when the server stops.
"""

from __future__ import annotations

import argparse
import math
import os
import random
import re
import shutil
import signal
import tempfile
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from desk import board, calendar_feed, registry, scanner, switches
from desk.ai import auditor, researcher, scientist
from desk.ai.budget import Budget, Usage
from desk.ai.client import Answer, RoleContext
from desk.api import app
from desk.clock import NEW_YORK, flat_deadline, is_market_open, trading_day
from desk.config import OPUS, Secrets
from desk.context import Context, open_context
from desk.domain import Mode
from desk.lab import report
from desk.performance import sessions
from desk.quant.regime import Regime
from desk.reports import discreet
from desk.store.db import dumps, iso
from tests.factories import intent

ROOT = Path(__file__).parents[2]
SAMPLES = ROOT / "tests" / "samples"
#: A Tuesday, 10:07 in New York and 16:07 in Warsaw.
NOW = datetime(2027, 1, 5, 15, 7, 12, tzinfo=UTC)
PRICES = {
    "XAUUSD": 3600.0, "XAGUSD": 41.2, "SPXUSD": 7105.0, "NSXUSD": 26040.0, "GRXEUR": 25210.0,
    "EURUSD": 1.1723, "GBPUSD": 1.3411, "AUDUSD": 0.6632, "USDJPY": 151.42, "USDCAD": 1.3874,
    "USDCHF": 0.8021, "EURJPY": 177.51, "GBPJPY": 203.07,
}  # fmt: skip
SYMBOLS = {"XAUUSD": "GOLD.pro", "SPXUSD": "US500.pro", "NSXUSD": "USTEC.pro", "GRXEUR": "DE40.pro"}
STRATEGIES = {
    "noise-136f-indices": ("SPXUSD", "NSXUSD", "GRXEUR"),
    "breakout-8c92-indices": ("SPXUSD", "NSXUSD", "GRXEUR"),
    "pullback-ac22-indices": ("NSXUSD", "GRXEUR"),
    "trend-8366-gold": ("XAUUSD",),
}
CONDITIONS = {
    "kill": "wylacznik awaryjny nie jest wcisniety",
    "demo_account": "DRY RUN, zlecenia nie opuszczaja programu",
    "connection": "terminal ma polaczenie z brokerem",
    "trading_allowed": "DRY RUN nie potrzebuje zgody na handel",
    "books": "zapisy zgadzaja sie z pozycjami u brokera",
    "calendar": "kalendarz jest pelny",
    "halt": "brak blokady",
    "strategy": "strategia bez dowodu, eksperymenty wlaczone",
    "signal": "sygnal sprzed 2 s",
    "quote": "notowanie 7105.2 / 7105.6 sprzed 0 s",
    "spread": "spread 0.4, dozwolony 1.2",
    "symbol_open": "tryb handlu instrumentem: 4",
    "time_left": "pozycje w tym rynku zamykane sa o 20:55 UTC",
    "release": "brak waznych publikacji",
    "stop_distance": "stop 28.4 od ceny, broker wymaga co najmniej 0.4",
    "numbers": "saldo 1018.70, kapital 1031.20, stop 28.4",
    "volume": "0.08 lota za 2.27",
    "open_risk": "razem 4.52, limit 5.09",
    "daily_loss": "strata dnia najwyzej 3.91, limit 10.00",
    "drawdown": "obsuniecie najwyzej 14.20, limit 52.00",
    "symbol_free": "brak innej pozycji",
    "same_bet": "brak takiego samego zakladu",
    "positions": "otwarte 1 z 4",
    "trades_today": "dzisiaj 2 z 12",
    "money": "strata przy stopie wedlug brokera 2.27, wedlug specyfikacji 2.27",
    "margin": "depozyt 28.42, dozwolony 495.00",
}
REFUSALS = {
    "spread": "spread 2.9, dozwolony 1.2",
    "release": "przerwa z powodu publikacji: NFP",
    "same_bet": "ten sam zaklad co US500.pro: indeksy w gore",
    "volume": "najmniejsza pozycja ryzykuje 4.10, wolno 2.55",
    "daily_loss": "strata dnia najwyzej 11.20, limit 10.00",
}


class StoppedClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def now(self) -> datetime:
        return self.moment

    def sleep(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


@dataclass
class Past:
    """What the desk did in earlier sessions, and how much money it has after them."""

    balance: float
    peak: float
    day_start: float


def _at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, NEW_YORK).astimezone(UTC)


def trade(
    ctx: Context, mode: Mode, rng: random.Random, opened: datetime, minutes: int, r: float, risk: float
) -> tuple[str, float]:
    """One finished trade together with the decision and the orders behind it."""
    strategy = rng.choice(list(STRATEGIES))
    market = rng.choice(STRATEGIES[strategy])
    side, price = rng.choice((1, -1)), PRICES[market] * rng.uniform(0.985, 1.01)
    stop, digits = price * rng.uniform(0.003, 0.006), 5 if price < 10 else 2
    costs = round(-rng.uniform(0.0, 0.12) * risk, 2)
    net = round(r * risk, 2)
    closed = opened + timedelta(minutes=minutes)
    slip = rng.choice((0, 0, 0.02)) * stop
    reason = "STOP" if r <= -0.95 else rng.choice(("TIME", "TARGET", "END_OF_DAY", "SIGNAL", "TARGET"))
    name = intent(
        ctx.db, closed, net=net, r=r, mode=mode.value, opened=opened, strategy_id=strategy, market=market,
        symbol=SYMBOLS[market], side=side, volume=round(risk / stop, 2) or 0.01, stop_distance=stop,
        fill_volume=round(risk / stop, 2) or 0.01, sl=round(price - side * stop, digits),
        tp=round(price + side * 2 * stop, digits) if rng.random() < 0.5 else 0.0, risk_money=risk,
        signal_time=iso(opened - timedelta(seconds=2)), requested_price=round(price - side * slip, digits),
        fill_price=round(price, digits), fill_time=iso(opened), exit_reason=reason,
        close_price=round(price + side * stop * r, digits), gross=round(net - costs, 2), costs=costs,
        context=dumps({"quote_spread": 0.02 * stop, "study_spread": 0.018 * stop}),
    )  # fmt: skip
    return name, net


def decide(ctx: Context, name: str, moment: datetime, *, failed: str = "", **more: Any) -> None:
    """The answer of the gate as the trader writes it. `failed` is the last check that was made."""
    names = list(CONDITIONS)
    checks = [
        {"name": n, "ok": n != failed, "detail": REFUSALS.get(n, "?") if n == failed else CONDITIONS[n]}
        for n in (names[: names.index("money")] if failed else names)
    ]
    payload = {
        "intent": name, "strategy": "noise-136f-indices", "market": "SPXUSD", "symbol": "US500.pro",
        "side": 1, "signal_time": iso(moment - timedelta(seconds=2)), "ok": not failed,
        "volume": 0.0 if failed else 0.08, "risk": 0.0 if failed else 2.27, "checks": checks,
    }  # fmt: skip
    ctx.db.log("bramka", "gate", payload | more, now=moment, ref=name)


def order(ctx: Context, name: str, moment: datetime, **more: Any) -> None:
    payload = {
        "action": "open", "intent": name, "outcome": "FILLED", "code": 10009, "message": "Request executed",
        "price": 7105.6, "volume": 0.08,
    }  # fmt: skip
    ctx.db.log("egzekucja", "order", payload | more, now=moment, ref=name)


def history(
    ctx: Context, count: int, *, mode: Mode = Mode.DRY_RUN, start: float = 1000.0, edge: float = 0.12,
    busy: Sequence[int] = (0, 1, 1, 2, 2, 3), seed: int = 5, risk: float = 0.0025, now: datetime = NOW,
) -> Past:  # fmt: skip
    """`count` sessions that end with the one that is running, with the account read every five minutes."""
    rng, today = random.Random(seed), trading_day(now)
    days = sessions(today - timedelta(days=2 * count + 30), today)[-count:]
    balance = peak = day_start = start
    rows: list[tuple[str, str, float, float, float]] = []
    for day in days:
        day_start, moment = balance, _at(day - timedelta(days=1), time(18, 0))
        last = min(flat_deadline(day), now)
        plan = sorted(rng.sample(range(60, 380, 8), rng.choice(busy)))
        trades: list[tuple[datetime, datetime, float]] = []
        for after in plan:
            opened, minutes = _at(day, time(8, 0)) + timedelta(minutes=after), rng.randint(9, 110)
            closed = opened + timedelta(minutes=minutes)
            if closed >= last:
                continue
            win = rng.random() < 0.38 + edge / 3
            r = round(rng.uniform(0.2, 3.1) if win else rng.choice((-1.0, -1.02, rng.uniform(-0.9, -0.1))), 2)
            name, net = trade(ctx, mode, rng, opened, minutes, r, round(risk * balance, 2))
            trades.append((opened, closed, net))
            if day >= today - timedelta(days=5):
                decide(ctx, name, opened)
                order(ctx, name, opened + timedelta(seconds=1))
                order(ctx, name, closed, action="close")
        booked = 0.0
        # the desk was off for a few hours once in a while: no reading, no line
        dark = _at(day, time(3, 0)) if rng.random() < 0.06 else None
        while moment <= last:
            booked = sum(net for _, closed, net in trades if closed <= moment)
            live = 0.0
            for opened, closed, net in trades:
                if opened < moment < closed:
                    share = (moment - opened) / (closed - opened)
                    live += net * share + rng.gauss(0, 0.35 * risk * balance) * math.sin(math.pi * share)
            if dark is None or not dark <= moment < dark + timedelta(hours=5):
                money = balance + booked
                rows.append((mode.value, iso(moment), money, money + live, risk * balance if live else 0.0))
            moment += timedelta(minutes=5)
        balance += sum(net for _, _, net in trades)
        peak = max(peak, balance)
    with ctx.db.write() as con:
        con.executemany(
            "INSERT INTO equity(mode, ts, balance, equity, open_risk) VALUES (?, ?, ?, ?, ?)", rows
        )
    return Past(round(balance, 2), round(peak, 2), round(day_start, 2))


# -- what the trader posts -----------------------------------------------------------------------------


def hold(
    ctx: Context, market: str, side: int, r: float, *, risk: float = 2.27, **more: Any
) -> board.PositionView:
    """An open position, in the books and on the board."""
    price, name = PRICES[market], more.pop("strategy_id", "noise-136f-indices")
    stop, digits = price * 0.004, 5 if price < 10 else 2
    opened = NOW - timedelta(minutes=37)
    symbol = more.pop("symbol", SYMBOLS.get(market, market))
    sl = round(price - side * stop, digits)
    number = intent(
        ctx.db, None, opened=opened, strategy_id=name, market=market, symbol=symbol, side=side, sl=sl,
        risk_money=risk, fill_price=price, fill_time=iso(opened), mode=switches.mode(ctx.db).value,
        signal_time=iso(opened - timedelta(seconds=2)),
    )  # fmt: skip
    view = board.PositionView(
        intent_id=number, strategy_id=name, market=market, symbol=symbol, side=side, volume=0.02,
        entry=price, sl=sl, tp=0.0, price=round(price + side * stop * r, digits), profit=round(r * risk, 2),
        r=r, risk=risk, opened=opened, hold_until=flat_deadline(trading_day(NOW)),
    )  # fmt: skip
    return view.model_copy(update=more)


def last_open(now: datetime) -> datetime:
    while not is_market_open(now):
        now -= timedelta(minutes=1)
    return now


def quotes(now: datetime) -> board.SymbolsView:
    rng, traded = random.Random(3), {market for markets in STRATEGIES.values() for market in markets}
    last, rows = last_open(now) - timedelta(seconds=1), []
    waited = round((now - last).total_seconds() / 60)
    asleep = f"brak nowych notowan od {waited} min" if waited > 1 else ""
    for market, price in PRICES.items():
        spread = price * 0.00006 * rng.uniform(0.8, 1.9)
        release = datetime(2027, 1, 8, 13, 30, tzinfo=UTC)
        rows.append(
            board.SymbolView(
                market=market, symbol=SYMBOLS.get(market, market), bid=price, ask=price + spread,
                quote_time=last, spread=spread, next_release=release,
                usual_spread=price * 0.00007 if market in traded else None,
                state=asleep if market in traded else "zadna strategia nie handluje na tym rynku",
            )
        )  # fmt: skip
    rows[4] = rows[4].model_copy(update={"state": asleep or "koniec handlu na dzisiaj"})
    rows[1] = rows[1].model_copy(update={"bid": 0.0, "ask": 0.0, "spread": 0.0, "quote_time": None,
                                         "state": "broker nie podaje notowania"})  # fmt: skip
    return board.SymbolsView(rows=rows)


def post(
    ctx: Context, past: Past, positions: Sequence[board.PositionView] = (), *, source: str = "paper",
    moment: datetime = NOW - timedelta(seconds=3), halted: str = "", over: str = "",
    blocked: Sequence[str] = (), beyond: float = 0.0,
) -> None:  # fmt: skip
    session = _at(trading_day(moment) - timedelta(days=1), time(17)), moment
    opened = ctx.db.query(
        "SELECT COUNT(*) FROM intents WHERE mode = ? AND fill_time BETWEEN ? AND ?",
        (switches.mode(ctx.db).value, *map(iso, session)),
    )[0][0]
    profit, risk = sum(p.profit for p in positions), sum(p.risk for p in positions)
    broker = source == "mt5"
    equity = past.balance + profit
    views = (
        board.AccountView(
            source=source, server="Broker-Demo" if broker else "symulacja", login="***45" if broker else "",
            currency="USD", balance=past.balance, equity=equity, margin_free=equity * 0.94, beyond=beyond,
            is_demo=broker, hedging=True,
        ),
        board.TerminalView(connected=True, trade_allowed=True, build=5430, ping_ms=23.7),
        board.GateView(
            mode=switches.mode(ctx.db).value, open=not blocked and not halted, blocked_by=list(blocked)
        ),
        board.RiskView(
            halted=halted, over=over, per_trade=0.0025 * past.balance, open_risk=risk,
            open_limit=0.005 * past.balance, day_start=past.day_start,
            day_worst=past.day_start - past.balance + risk,
            day_limit=0.01 * past.day_start, peak=past.peak, drawdown_worst=past.peak - past.balance + risk,
            drawdown_limit=0.05 * past.peak, trades_today=opened, trades_limit=12,
            positions=len(positions), positions_limit=4,
        ),
        board.PositionsView(rows=list(positions)),
        quotes(moment),
    )  # fmt: skip
    for view in views:
        board.post(ctx.db, view, moment)


def beats(ctx: Context, moment: datetime = NOW - timedelta(seconds=4), **of: datetime | None) -> None:
    for name in board.SILENCE:
        when = of.get(name, moment)
        if when is not None:
            board.beat(ctx.db, name, when, pid=4000 + len(name))


# -- everything around it ------------------------------------------------------------------------------


def lab(ctx: Context) -> None:
    """The real report of the lab, as it was published in this repository."""
    target = ctx.settings.home / "research" / "results.json"
    target.parent.mkdir(exist_ok=True)
    shutil.copy(ROOT / "research" / "results.json", target)
    found = report.load(target)
    assert found is not None
    registry.sync(ctx.db, found, now=NOW - timedelta(days=9))


def scan(ctx: Context, now: datetime = NOW) -> None:
    rng, rows = random.Random(8), []
    for i, (market, price) in enumerate(PRICES.items()):
        cost, budget = rng.uniform(0.02, 0.13), 2.55
        least = rng.uniform(0.3, 4.2)
        reasons = [f"koszt {cost:.3f} R, dozwolony 0.100 R"] if cost > 0.1 else []
        reasons += [f"najmniejsza pozycja ryzykuje {least:.2f}, wolno {budget:.2f}"] if least > budget else []
        ratio = rng.uniform(0.8, 1.9)
        metrics = {
            "days": 312.0, "spread": price * 6e-5 * ratio, "usual_spread": price * 6e-5,
            "spread_ratio": ratio, "cost_r": cost, "stop": price * 0.004, "range_pct": rng.uniform(0.4, 2.2),
            "range_rank": rng.random(), "regime": float(rng.choice(list(Regime)[1:])), "min_risk": least,
            "budget": budget,
        }  # fmt: skip
        if i == 1:
            metrics, reasons = {"days": 0.0}, ["brak notowania", "za malo historii: 0 dni, potrzeba 60"]
        score = 0.0 if i == 1 else 60 * max(0.0, 1 - cost / 0.1) + 40 * metrics["range_rank"]
        rows.append(
            scanner.Row(market, SYMBOLS.get(market, market), not reasons, score, metrics, tuple(reasons))
        )
    # nobody scans while the market sleeps
    scanned = last_open(now) - timedelta(minutes=22)
    scanner.store(ctx.db, sorted(rows, key=lambda r: (not r.eligible, -r.score)), scanned)


FEED = """<rss version="2.0"><channel>
<item><title>Federal Reserve Board announces approval of an application</title>
<link>https://www.federalreserve.gov/newsevents/pressreleases/orders20270105a.htm</link>
<description>Released for immediate publication.</description>
<pubDate>Tue, 05 Jan 2027 12:00:00 GMT</pubDate></item>
<item><title>Speech by the Chair on the economic outlook</title>
<link>https://www.federalreserve.gov/newsevents/speech/chair20270106a.htm</link>
<description>The Chair will speak on January 6, 2027 at 2:00 p.m. in Washington.</description>
<pubDate>Mon, 04 Jan 2027 20:00:00 GMT</pubDate></item></channel></rss>"""


def _web(request: httpx.Request) -> httpx.Response:
    """The internet as the agents and the calendar see it."""
    recorded = {"nfs.faireconomy.media": "forexfactory_week.json"}
    if request.url.path == "/feeds/press_all.xml":
        return httpx.Response(200, stream=httpx.ByteStream(FEED.encode()))
    if name := recorded.get(request.url.host):
        return httpx.Response(200, stream=httpx.ByteStream((SAMPLES / name).read_bytes()))
    if request.url.path.endswith("fomccalendars.htm"):
        return httpx.Response(503)
    return httpx.Response(404)


class Told:
    """A model that is told what to answer."""

    def __init__(self, ctx: Context, answer: Callable[[str], dict[str, Any]]) -> None:
        self._budget, self._answer = Budget(ctx.db, ctx.settings.ai, ctx.clock), answer

    def ask[M: BaseModel](self, role: str, system: str, content: str, schema: type[M], **_: Any) -> Answer[M]:
        call = self._budget.reserve(role, OPUS, 0.12, "")
        cost = self._budget.settle(call, [Usage(OPUS, input=len(content) // 3, output=1400)], "ok")
        return Answer(schema.model_validate(self._answer(content)), OPUS, call, cost)


def agents(ctx: Context, now: datetime = NOW - timedelta(minutes=70)) -> None:
    with httpx.Client(transport=httpx.MockTransport(_web)) as http:
        calendar_feed.refresh(ctx.db, http, now - timedelta(minutes=30))
        role = RoleContext(ctx.settings, ctx.db, http, discreet)

        def briefing(question: str) -> dict[str, Any]:
            speech = re.findall(r'<item id="([^"]+)"[^\n]*\n<title>Speech', question)[0]
            quote = "The Chair will speak on January 6, 2027 at 2:00 p.m."
            return {
                "summary": "Spokojny początek tygodnia. Jutro o 20:00 przemawia szef Fed, a w piątek o 14:30 "
                "wychodzi raport z rynku pracy w USA.",
                "claims": [
                    {"text": "Szef Fed przemawia 6 stycznia o 20:00.", "quote": quote, "item_id": speech},
                    {"text": "Stopy spadną.", "quote": "rates will certainly fall", "item_id": speech},
                ],
                "windows": [
                    {
                        "reason": "przemówienie szefa Fed", "quote": quote, "item_id": speech,
                        "start": "2027-01-06T18:45:00+00:00", "stop": "2027-01-06T20:30:00+00:00",
                    }
                ],
            }  # fmt: skip

        def audit(question: str) -> dict[str, Any]:
            shown = [int(n) for n in re.findall(r"events (\d+)", question)][:2]
            findings = [
                {
                    "text": "Strażnik odrzucił kilka sygnałów na US500.pro z powodu zbyt szerokiego spreadu. "
                    "Sprawdź, czy broker nie zmienił warunków.",
                    "severity": "medium", "events": shown,
                }
            ]  # fmt: skip
            return {
                "summary": "Zwykła sesja, bez błędów w zleceniach.",
                "findings": findings if shown else [],
            }

        def ideas(_: str) -> dict[str, Any]:
            return {
                "summary": "Najlepiej wypadają strategie na indeksach, ale przewaga jest mała i niepewna. "
                "Na walutach koszty zjadają cały wynik.",
                "hypotheses": [
                    {
                        "family": "noise", "params": [{"name": "band", "value": "1.35"}],
                        "reason": "Silniejszy ruch przed południem w Nowym Jorku częściej trwa do "
                        "zamknięcia, bo fundusze dokupują pod koniec dnia. Zaprzeczy temu wynik poniżej "
                        "zera na DE40.",
                    }
                ],
            }  # fmt: skip

        for session in sessions(trading_day(now) - timedelta(days=8), trading_day(now))[:-2]:
            then = auditor.due(session)
            auditor.run(role, Told(replace(ctx, clock=StoppedClock(then)), audit), then)
        for work, answer, name in (
            (researcher.run, briefing, researcher.ROLE),
            (auditor.run, audit, auditor.ROLE),
            (scientist.run, ideas, scientist.ROLE),
        ):
            done = work(role, Told(ctx, answer), now)
            text = f"{name}: raport {done}" if isinstance(done, int) else f"{name}: {done}"
            ctx.db.log("agents", "ai", {"message": text, "ok": True}, now=now, ref=name)


def alerts(ctx: Context) -> None:
    said = [
        (76, "ryzyko", "risk", "warning", "zostalo 20% dziennego limitu straty"),
        (
            52,
            "supervisor",
            "process",
            "warning",
            "program handlowy nie odpowiadal 74 s, uruchomiony ponownie",
        ),
        (50, "supervisor", "process", "critical", "program handlowy zawiesil sie trzeci raz w ciagu godziny"),
        (5, "collector", "error", "warning", "brak notowan DE40.pro od 12 min"),
        (2, "egzekucja", "order", "warning", "broker odrzucil zlecenie US500.pro: Requote"),
    ]
    for hours, actor, kind, severity, text in said:
        moment = NOW - timedelta(hours=hours)
        ctx.db.log(actor, kind, {"message": text}, now=moment, ref="", severity=severity)


def refusals(ctx: Context, count: int = 9) -> None:
    rng = random.Random(4)
    for i in range(count):
        moment = NOW - timedelta(minutes=6 + 31 * (count - i))
        strategy = rng.choice(list(STRATEGIES))
        market = rng.choice(STRATEGIES[strategy])
        failed = rng.choice(list(REFUSALS))
        decide(ctx, f"r{i:05d}", moment, failed=failed, strategy=strategy, market=market,
               symbol=SYMBOLS[market], side=rng.choice((1, -1)))  # fmt: skip


def surroundings(ctx: Context) -> None:
    lab(ctx)
    scan(ctx)
    agents(ctx)


# -- scenes --------------------------------------------------------------------------------------------


def normal(ctx: Context) -> None:
    """A simulated account after four months, two open positions, nothing wrong."""
    past = history(ctx, 87)
    _, net = trade(ctx, Mode.DRY_RUN, random.Random(1), NOW - timedelta(minutes=96), 58, 1.84, 2.6)
    past.balance += net
    refusals(ctx)
    alerts(ctx)
    surroundings(ctx)
    held = [hold(ctx, "NSXUSD", 1, 1.31), hold(ctx, "XAUUSD", -1, -0.42, strategy_id="trend-8366-gold")]
    post(ctx, past, held)
    beats(ctx)


def risky(ctx: Context) -> None:
    """The mode of the owner in which a third of the account may be lost in a day."""
    normal(ctx)
    seen = board.read(ctx.db, board.RiskView)
    assert seen is not None
    shares = {"per_trade": 0.10, "open_limit": 0.30, "day_limit": 0.30, "drawdown_limit": 1.0}
    amounts = {name: share * seen.value.day_start for name, share in shares.items()}
    board.post(ctx.db, seen.value.model_copy(update={**amounts, "risky": True}), seen.time)


def empty(ctx: Context) -> None:
    """A desk that was just installed: only the panel runs."""
    beats(ctx, trader=None, collector=None, agents=None, supervisor=None)


def started(ctx: Context) -> None:
    """The first minutes of a desk: everything runs, nothing has happened yet."""
    post(ctx, Past(1000.0, 1000.0, 1000.0))
    beats(ctx)


def silent(ctx: Context) -> None:
    """The trader stopped three hours ago with a position open."""
    normal(ctx)
    old = NOW - timedelta(hours=3, minutes=12)
    held = [hold(ctx, "SPXUSD", 1, 0.84)]
    post(ctx, Past(1031.4, 1040.0, 1020.0), held, moment=old)
    beats(ctx, trader=old)


def killed(ctx: Context) -> None:
    normal(ctx)
    moment = NOW - timedelta(minutes=41)
    reason = "Spready dziwnie skaczą od rana, chcę to najpierw sprawdzić"
    switches.kill(ctx.db, ctx.state_dir, actor="panel", now=moment, reason=reason)
    post(ctx, Past(1031.4, 1040.0, 1020.0), blocked=[f"wylacznik awaryjny (panel): {reason}"])


def replay(ctx: Context) -> None:
    """The books of a replay of October, opened today. Its trader reports with the time that it plays."""
    then = datetime(2026, 10, 30, 19, 0, tzinfo=UTC)
    past = history(ctx, 20, now=then, seed=11)
    lab(ctx)
    post(ctx, past, source="replay", moment=then)
    beats(ctx, trader=then, collector=None, agents=None, supervisor=None)


def losing(ctx: Context) -> None:
    """A demo account at the broker that lost until the desk stopped itself."""
    _demo(ctx)
    past = history(ctx, 44, mode=Mode.DEMO, edge=-0.62, busy=(1, 2, 3, 3), seed=2)
    refusals(ctx)
    alerts(ctx)
    surroundings(ctx)
    halted = f"obsuniecie {past.peak - past.balance:.2f} od szczytu {past.peak:.2f}, limit 5.0%"
    ctx.db.log("ryzyko", "risk", {"halted": halted, "message": f"handel zatrzymany: {halted}"},
               now=NOW - timedelta(minutes=55), ref="DEMO", severity="critical")  # fmt: skip
    post(ctx, past, source="mt5", halted=halted, blocked=[halted])
    beats(ctx)


def lost_day(ctx: Context) -> None:
    """One trade after the other went wrong today, and the desk has ended the day by itself."""
    past, rng, minutes = history(ctx, 44, seed=2), random.Random(2), 300
    while (lost := past.day_start - past.balance) < 0.01 * past.day_start:
        past.balance += trade(ctx, Mode.DRY_RUN, rng, NOW - timedelta(minutes=minutes), 40, -1.0, 2.6)[1]
        minutes -= 45
    over = f"strata dnia {lost:.2f} przekroczyla dzienny limit {0.01 * past.day_start:.2f}"
    ctx.db.log("ryzyko", "risk", {"message": f"{over}, dzis nic juz nie otworze"}, severity="warning",
               now=NOW - timedelta(minutes=minutes - 5), ref="phone:day:DRY_RUN:2027-01-05")  # fmt: skip
    surroundings(ctx)
    post(ctx, past, over=over, blocked=[over])
    beats(ctx)


LONG = (
    "Bardzo długi powód, którego nikt nie skrócił, bo opisuje po kolei wszystko, co się stało od rana: "
    "najpierw przestały przychodzić notowania, potem broker odrzucił trzy zlecenia z rzędu, a na koniec "
    "terminal rozłączył się i połączył ponownie, więc nie wiadomo, które z zapisów są jeszcze prawdziwe. "
)


def extreme(ctx: Context) -> None:
    """Hundreds of trades, large amounts, very long texts and orders whose fate is unknown."""
    past = history(ctx, 420, start=1_250_000.0, busy=(1, 2, 2, 3, 4), seed=9, edge=0.2)
    refusals(ctx, 140)
    alerts(ctx)
    surroundings(ctx)
    odd = "XAUUSD.very-long-suffix-of-a-broker_ecn.raw+"
    name = "strategia-o-bardzo-dlugiej-nazwie-ktorej-nikt-nie-skrocil-00000000"
    several = (("NSXUSD", 1, 12.31), ("SPXUSD", -1, -0.99), ("EURUSD", 1, 0.0), ("USDJPY", -1, 0.4))
    held = [hold(ctx, market, side, r, risk=3120.55, volume=41.25) for market, side, r in several]
    held.append(hold(ctx, "XAUUSD", 1, -1.4, risk=98_120.55, symbol=odd, strategy_id=name, sl=0.0))
    for i, (state, text) in enumerate((("UNKNOWN", LONG), ("CLOSING", None), ("PENDING", ""))):
        intent(ctx.db, state=state, symbol=odd, message=text, strategy_id=name, mode="DEMO", volume=120.5,
               signal_time=iso(NOW - timedelta(seconds=i)))  # fmt: skip
    ctx.db.log("supervisor", "error", {"message": LONG * 3, "key": "a" * 180}, now=NOW - timedelta(minutes=2),
               ref="x" * 90, severity="critical")  # fmt: skip
    ctx.db.log("trader", "gate", {"ok": False, "checks": [{"name": "nieznany_warunek", "detail": LONG}]},
               now=NOW - timedelta(minutes=1))  # fmt: skip
    reasons = [LONG, "terminal nie ma polaczenia z brokerem", "b" * 120]
    post(ctx, past, held, blocked=reasons, beyond=48_750_000.0)
    # what `Runner._write_down` leaves of a work that failed
    trouble = "scientist: przekroczony czas oczekiwania na model: 3 proby, koszt 0.120 USD"
    ctx.db.log("agents", "ai", {"message": trouble, "ok": False, "reason": "timeout"},
               now=NOW - timedelta(hours=31), ref="scientist", severity="warning")  # fmt: skip
    beats(ctx, agents=NOW - timedelta(hours=30))
    board.beat(ctx.db, "collector", NOW, status="error", detail=LONG, pid=1)


def weekend(ctx: Context) -> None:
    normal(ctx)


def evening(ctx: Context) -> None:
    """Twenty past eleven in Warsaw: the session of tomorrow has begun, the calendar still says today."""
    normal(ctx)


def starting(ctx: Context) -> None:
    """The first start ever: the trader waits for the terminal and has not read the account yet."""
    beats(ctx, trader=None)
    board.beat(ctx.db, "trader", NOW - timedelta(seconds=20), status="busy", detail="laczenie z terminalem")


def cut_off(ctx: Context) -> None:
    """The terminal lost the broker 25 minutes ago, while a position was open on the demo account."""
    _demo(ctx)
    past, trouble = history(ctx, 44, mode=Mode.DEMO, seed=2), "terminal nie ma polaczenia z serwerem brokera"
    surroundings(ctx)
    post(ctx, past, [hold(ctx, "NSXUSD", 1, 0.61)], source="mt5", moment=NOW - timedelta(minutes=25))
    # what `Trader._post_trouble` writes: the account and the positions stay as they were
    nothing = board.TerminalView(connected=False, trade_allowed=False, build=0, ping_ms=0.0)
    for view in (nothing, board.GateView(mode="DEMO", open=False, blocked_by=[trouble])):
        board.post(ctx.db, view, NOW - timedelta(seconds=3))
    beats(ctx)
    board.beat(ctx.db, "trader", NOW - timedelta(seconds=3), status="degraded", detail=trouble, pid=4006)
    text = f"od 2 min nie ma polaczenia z brokerem: {trouble}. Otwarte pozycje: USTEC.pro"
    ctx.db.log("trader", "error", {"message": text}, now=NOW - timedelta(minutes=23), ref="link",
               severity="critical")  # fmt: skip


def to_demo(ctx: Context) -> None:
    """The mode has just been changed, and the simulated account still holds a position."""
    past = history(ctx, 44)
    held = [hold(ctx, "NSXUSD", 1, 1.31)]
    post(ctx, past, held)
    _demo(ctx, NOW - timedelta(seconds=2))
    beats(ctx)


def from_demo(ctx: Context) -> None:
    """The same the other way round: the position is a real one at the broker."""
    _demo(ctx)
    past = history(ctx, 44, mode=Mode.DEMO, seed=2)
    post(ctx, past, [hold(ctx, "NSXUSD", 1, -0.7)], source="mt5")
    switches.set_mode(ctx.db, Mode.DRY_RUN, actor="cli", now=NOW - timedelta(seconds=2), reason="wracam")
    beats(ctx)


def _demo(ctx: Context, moment: datetime = NOW - timedelta(days=200)) -> None:
    switches.set_mode(ctx.db, Mode.DEMO, actor="cli", now=moment, reason="po kontroli")


SCENES = {
    f.__name__: f
    for f in (
        *(normal, empty, starting, started, silent, cut_off, killed, replay, losing, lost_day),
        *(extreme, weekend, evening, to_demo, from_demo, risky),
    )
}
#: Scenes that do not take place at `NOW`.
MOMENTS = {
    "weekend": datetime(2027, 1, 9, 11, 20, tzinfo=UTC),
    "evening": datetime(2027, 1, 5, 22, 20, tzinfo=UTC),
}


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("scene", choices=SCENES)
    parser.add_argument("--port", type=int, default=8123)
    args = parser.parse_args(arguments)
    # any end of the server is an end of this block, so that the folder goes with it
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    for field in fields(Secrets):  # the developer's own keys have no business here
        os.environ.pop(field.metadata["env"], None)
    with tempfile.TemporaryDirectory(prefix="desk-scene-") as folder:
        config = Path(folder) / "config" / "desk.toml"
        config.parent.mkdir()
        config.write_text(f"[api]\nport = {args.port}\n", encoding="utf-8")
        clock = StoppedClock(NOW)
        with open_context(config, clock=clock) as ctx, suppress(KeyboardInterrupt):
            ctx = replace(
                ctx,
                secrets=replace(ctx.secrets, anthropic_api_key="made-up" if args.scene != "empty" else ""),
            )
            SCENES[args.scene](ctx)
            if moment := MOMENTS.get(args.scene):
                clock.moment = moment
                scan(ctx, moment)
                beats(ctx, moment - timedelta(seconds=4))
                post(ctx, Past(1052.1, 1052.1, 1052.1), moment=moment - timedelta(seconds=3))
            print(f"http://127.0.0.1:{args.port}/ {args.scene}", flush=True)
            app.run(ctx)


if __name__ == "__main__":
    main()
