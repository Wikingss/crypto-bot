"""The simulated account of DRY_RUN: live prices, no orders.

It fills like the lab does, so its results can be compared with the study: an entry pays a quarter
of the spread on top, a stop half of it, and a minute that touches both levels counts as a stop. Minute
bars decide about stops, so nothing is missed between two looks or while the desk was off.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

import polars as pl

from desk.broker.base import BrokerError, Market
from desk.clock import Clock
from desk.domain import (
    Account,
    Deal,
    OrderRequest,
    OrderResult,
    Outcome,
    Position,
    Quote,
    Side,
    SymbolSpec,
    Terminal,
)
from desk.lab.simulate import FillModel
from desk.store.db import Database, insert, iso, parse

SERVER = "symulacja"
#: Nothing is filled at a price older than this.
_OLDEST_PRICE = timedelta(seconds=60)
# answers with the numbers that MetaTrader uses for the same thing
DONE, INVALID, INVALID_VOLUME, INVALID_STOPS, CLOSED = 10009, 10013, 10014, 10016, 10018
NO_MONEY, POSITION_CLOSED = 10019, 10036


class PaperBroker:
    def __init__(
        self,
        market: Market,
        db: Database,
        clock: Clock,
        *,
        balance: float,
        currency: str,
        commission_bp: Mapping[str, float],
    ) -> None:
        """`commission_bp` is the round-trip commission by symbol, in basis points of the price."""
        self._market, self._db, self._clock = market, db, clock
        self._start, self._currency, self._commission = balance, currency, commission_bp
        self._fills = FillModel()

    # -- prices come from the market itself ----------------------------------------------------

    def connect(self) -> None:
        self._market.connect()

    def close(self) -> None:
        self._market.close()

    def terminal(self) -> Terminal:
        return self._market.terminal()

    def symbols(self) -> Sequence[str]:
        return self._market.symbols()

    def spec(self, symbol: str) -> SymbolSpec:
        return self._market.spec(symbol)

    def quote(self, symbol: str) -> Quote:
        return self._market.quote(symbol)

    def minutes(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        return self._market.minutes(symbol, start, end)

    def loss(self, symbol: str, side: Side, volume: float, entry: float, stop: float) -> float:
        return self._market.loss(symbol, side, volume, entry, stop)

    def margin(self, symbol: str, side: Side, volume: float, price: float) -> float:
        return self._market.margin(symbol, side, volume, price)

    # -- the account ---------------------------------------------------------------------------

    def account(self) -> Account:
        held = self.positions()
        booked = self._db.one("SELECT TOTAL(profit + costs) AS s FROM paper WHERE time_close IS NOT NULL")
        balance = self._start + (booked["s"] if booked else 0.0)
        equity = balance + sum(p.profit for p in held)
        blocked = sum(self.margin(p.symbol, p.side, p.volume, p.price_open) for p in held)
        return Account(
            login=0,
            server=SERVER,
            is_demo=False,  # it is no account at any broker, so nothing may take it for one
            currency=self._currency,
            balance=balance,
            equity=equity,
            margin_free=equity - blocked,
            hedging=True,
            trade_allowed=True,
        )

    def positions(self) -> list[Position]:
        return [
            Position(
                ticket=r["identifier"],
                identifier=r["identifier"],
                symbol=r["symbol"],
                side=Side(r["side"]),
                volume=r["volume"],
                price_open=r["price_open"],
                sl=r["sl"],
                tp=r["tp"],
                time_open=parse(r["time_open"]),
                magic=r["magic"],
                comment=r["comment"],
                profit=self._result(r, self.quote(r["symbol"]).exit_price(Side(r["side"]))),
            )
            for r in self._open()
        ]

    def deals(self, start: datetime, end: datetime) -> list[Deal]:
        self._open()
        found = []
        for r in self._db.query("SELECT * FROM paper ORDER BY identifier"):
            side = Side(r["side"])
            entry = Deal(
                ticket=2 * r["identifier"],
                order=r["identifier"],
                position_id=r["identifier"],
                symbol=r["symbol"],
                side=side,
                is_entry=True,
                volume=r["volume"],
                price=r["price_open"],
                profit=0.0,
                costs=0.0,
                time=parse(r["time_open"]),
                magic=r["magic"],
                comment=r["comment"],
                reason="EXPERT",
            )
            found.append(entry)
            if r["time_close"]:
                found.append(
                    Deal(
                        ticket=entry.ticket + 1,
                        order=entry.order,
                        position_id=entry.position_id,
                        symbol=entry.symbol,
                        side=side.opposite,
                        is_entry=False,
                        volume=entry.volume,
                        price=r["price_close"],
                        profit=r["profit"],
                        costs=r["costs"],
                        time=parse(r["time_close"]),
                        magic=entry.magic,
                        comment=entry.comment,
                        reason=r["reason"],
                    )
                )
        return sorted((d for d in found if start <= d.time < end), key=lambda d: (d.time, d.ticket))

    # -- orders --------------------------------------------------------------------------------

    def check(self, request: OrderRequest) -> OrderResult:
        try:
            return self._examine(request)
        except BrokerError as exc:
            return OrderResult(Outcome.REJECTED, exc.code or INVALID, str(exc))

    def send(self, request: OrderRequest) -> OrderResult:
        answer = self.check(request)
        if answer.outcome is not Outcome.FILLED:
            return answer
        return self._leave(request, answer) if request.close_ticket else self._enter(request, answer)

    def _examine(self, request: OrderRequest) -> OrderResult:
        def no(code: int, why: str) -> OrderResult:
            return OrderResult(Outcome.REJECTED, code, why)

        side, spec, quote = request.side, self.spec(request.symbol), self.quote(request.symbol)
        age = quote.age(self._clock.now())
        if age > _OLDEST_PRICE:
            return no(CLOSED, f"notowanie sprzed {age.total_seconds():.0f} s, rynek zamkniety")
        if request.close_ticket:
            held = {r["identifier"]: r for r in self._open()}
            if request.close_ticket not in held:
                return no(POSITION_CLOSED, "pozycja jest juz zamknieta")
            if side == held[request.close_ticket]["side"]:
                return no(INVALID, "zamkniecie musi miec przeciwny kierunek")
            return OrderResult(Outcome.FILLED, 0, "", price=quote.entry_price(side), volume=request.volume)

        steps = request.volume / spec.volume_step
        if not spec.volume_min <= request.volume <= spec.volume_max or abs(steps - round(steps)) > 1e-6:
            return no(INVALID_VOLUME, f"niedozwolona wielkosc {request.volume:g}")
        price = quote.entry_price(side) + side * self._fills.entry_slippage * quote.spread
        if request.sl <= 0 or (quote.exit_price(side) - request.sl) * side <= 0:
            return no(INVALID_STOPS, f"stop {request.sl:g} po zlej stronie ceny {price:g}")
        if request.tp and (request.tp - price) * side <= 0:
            return no(INVALID_STOPS, f"cel {request.tp:g} po zlej stronie ceny {price:g}")
        margin, free = self.margin(request.symbol, side, request.volume, price), self.account().margin_free
        if margin > free:
            return no(NO_MONEY, f"depozyt {margin:.2f}, wolne srodki {free:.2f}")
        return OrderResult(Outcome.FILLED, 0, "", price=price, volume=request.volume)

    def _enter(self, request: OrderRequest, answer: OrderResult) -> OrderResult:
        now = self._clock.now()
        with self._db.write() as con:
            identifier = insert(
                con,
                "paper",
                {
                    "symbol": request.symbol,
                    "side": int(request.side),
                    "volume": request.volume,
                    "price_open": answer.price,
                    "sl": request.sl,
                    "tp": request.tp,
                    "time_open": iso(now),
                    "magic": request.magic,
                    "comment": request.intent_id,
                    "checked": iso(now),
                },
            )
        return OrderResult(
            Outcome.FILLED, DONE, "symulacja", identifier, 2 * identifier, answer.price, request.volume
        )

    def _leave(self, request: OrderRequest, answer: OrderResult) -> OrderResult:
        [row] = [r for r in self._open() if r["identifier"] == request.close_ticket]
        self._finish(row, answer.price, self._clock.now(), "EXPERT")
        ticket = row["identifier"]
        return OrderResult(
            Outcome.FILLED, DONE, "symulacja", ticket, 2 * ticket + 1, answer.price, row["volume"]
        )

    # -- stops and targets -----------------------------------------------------------------------

    def _open(self) -> list[sqlite3.Row]:
        """Open positions, after all minutes since the last look were compared with their levels."""
        now, still = self._clock.now(), []
        for row in self._db.query("SELECT * FROM paper WHERE time_close IS NULL ORDER BY identifier"):
            # the running minute is read again next time, it may still reach a level
            bars = self.minutes(row["symbol"], parse(row["checked"]).replace(second=0, microsecond=0), now)
            if not self._hit(row, bars):
                still.append(row)
                if bars.height:
                    with self._db.write() as con:
                        con.execute(
                            "UPDATE paper SET checked = ? WHERE identifier = ?",
                            (iso(bars["t"][-1]), row["identifier"]),
                        )
        return still

    def _hit(self, row: sqlite3.Row, bars: pl.DataFrame) -> bool:
        """Close the position in the first minute that touches a level. The stop comes first."""
        side, sl, tp = Side(row["side"]), row["sl"], row["tp"]
        opened = parse(row["time_open"])
        for bar in bars.iter_rows(named=True):
            spread = max(bar["sp"], bar["ao"] - bar["bo"], bar["ah"] - bar["bh"])
            shift = 0.0 if side is Side.LONG else spread  # a short is closed at the ask
            start, high, low = (bar[k] + shift for k in ("bo", "bh", "bl"))
            worst, best = (low, high) if side is Side.LONG else (high, low)
            if (worst - sl) * side <= 0:
                jumped = bar["t"] > opened and (start - sl) * side < 0
                out = (start if jumped else sl) - side * self._fills.stop_slippage * spread
                self._finish(row, out, bar["t"], "SL")
                return True
            if tp and (best - tp) * side >= 0:
                self._finish(row, tp, bar["t"], "TP")
                return True
        return False

    def _finish(self, row: sqlite3.Row, price: float, moment: datetime, reason: str) -> None:
        opened = parse(row["time_open"])
        commission = self._commission.get(row["symbol"], 0.0) * 1e-4 * row["price_open"]
        costs = self.spec(row["symbol"]).loss_per_lot(commission) * row["volume"] if commission else 0.0
        with self._db.write() as con:
            con.execute(
                "UPDATE paper SET time_close = ?, price_close = ?, profit = ?, costs = ?, reason = ?"
                " WHERE identifier = ? AND time_close IS NULL",
                (
                    iso(max(moment, opened)),
                    price,
                    self._result(row, price),
                    -costs,
                    reason,
                    row["identifier"],
                ),
            )

    def _result(self, row: sqlite3.Row, price: float) -> float:
        move = (price - row["price_open"]) * row["side"]
        if not move:
            return 0.0
        money: float = self.spec(row["symbol"]).loss_per_lot(abs(move)) * row["volume"]
        return money if move > 0 else -money
