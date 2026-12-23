"""The simulated account of DRY_RUN: live prices, no orders.

It fills like the lab does, so its results can be compared with the study: an entry pays a quarter
of the spread on top, a stop half of it, and a minute that touches both levels counts as a stop. Minute
bars decide about stops, so nothing is missed between two looks or while the desk was off.

The money to start with is part of the account's name. Whoever starts with another amount has another
account: it knows nothing of the results of the first one and gets only what is still open there.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import datetime, timedelta
from functools import partial

import polars as pl

from desk.broker.base import BrokerError, Market, fresh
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

#: No position is closed at a price older than this.
_OLDEST_PRICE = timedelta(seconds=60)
#: How often an entry is asked about again when there was no answer, and the seconds in between.
_TRIES, _TRY_PAUSE = 4, 0.5
# answers with the numbers that MetaTrader uses for the same thing
DONE, INVALID, INVALID_VOLUME, INVALID_STOPS, CLOSED = 10009, 10013, 10014, 10016, 10018
NO_MONEY, POSITION_CLOSED = 10019, 10036
_GONE = "pozycja jest juz zamknieta"


class PaperBroker:
    hedging = True

    def __init__(
        self,
        market: Market,
        db: Database,
        clock: Clock,
        *,
        start: float,
        currency: str,
        commission_bp: Mapping[str, float],
    ) -> None:
        """`commission_bp` is the round-trip commission by symbol, in basis points of the price."""
        self._market, self._db, self._clock = market, db, clock
        self._start, self._currency, self._commission = start, currency, commission_bp
        self._name = f"symulacja {start:.2f} {currency}"
        self._fills = FillModel()
        self._last: dict[tuple[str, int], float] = {}
        """Profit and margin of a position while its symbol had a price."""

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
        sql = "SELECT TOTAL(profit + costs) AS net FROM paper WHERE account = ?"
        [booked] = self._db.query(sql, (self._name,))
        balance = self._start + booked["net"]
        equity = balance + sum(p.profit for p in held)
        blocked = sum(
            self._latest(
                "margin", p.identifier, partial(self.margin, p.symbol, p.side, p.volume, p.price_open)
            )
            for p in held
        )
        return Account(
            login=0,
            server=self._name,
            is_demo=False,  # it is no account at any broker, so nothing may take it for one
            currency=self._currency,
            balance=balance,
            equity=equity,
            margin_free=equity - blocked,
            hedging=self.hedging,
            trade_allowed=True,
        )

    def positions(self, *, to_close: bool = False) -> list[Position]:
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
                profit=self._latest("profit", r["identifier"], partial(self._worth, r)),
            )
            for r in self._open()
        ]

    def _worth(self, row: sqlite3.Row) -> float:
        return self._result(row, self.quote(row["symbol"]).exit_price(Side(row["side"])))

    def _latest(self, what: str, position: int, ask: Callable[[], float]) -> float:
        """A symbol without a price keeps its last value, as in a terminal, and holds up nothing else."""
        with suppress(BrokerError):
            self._last[what, position] = ask()
        return self._last.get((what, position), 0.0)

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
        for _ in range(_TRIES if request.expires else 0):
            if answer.code >= 0 or (request.expires and self._clock.now() > request.expires):
                break
            self._clock.sleep(_TRY_PAUSE)
            answer = self.check(request)
        if answer.outcome is not Outcome.FILLED:
            return self._write_off(request) or answer
        return self._leave(request, answer) if request.close_ticket else self._enter(request, answer)

    def _write_off(self, request: OrderRequest) -> OrderResult | None:
        """End a position whose symbol the broker does not offer any more, without a result."""
        with suppress(BrokerError):
            row = next((r for r in self._open() if r["identifier"] == request.close_ticket), None)
            if row is not None and row["symbol"] not in self.symbols():
                self._finish(row, row["price_open"], self._clock.now(), "EXPERT")
                text = f"broker nie ma juz instrumentu {row['symbol']}, wynik symulacji liczy sie jako zero"
                ticket = row["identifier"]
                return OrderResult(
                    Outcome.FILLED, DONE, text, ticket, 2 * ticket + 1, row["price_open"], row["volume"]
                )
        return None

    def _examine(self, request: OrderRequest) -> OrderResult:
        def no(code: int, why: str) -> OrderResult:
            return OrderResult(Outcome.REJECTED, code, why)

        side, spec, quote = request.side, self.spec(request.symbol), self.quote(request.symbol)
        if request.close_ticket:
            age = quote.age(self._clock.now())
            if age > _OLDEST_PRICE:
                return no(CLOSED, f"notowanie sprzed {age.total_seconds():.0f} s, rynek zamkniety")
            held = {r["identifier"]: r for r in self._open()}
            if request.close_ticket not in held:
                return no(POSITION_CLOSED, _GONE)
            if side == held[request.close_ticket]["side"]:
                return no(INVALID, "zamkniecie musi miec przeciwny kierunek")
            return OrderResult(Outcome.FILLED, 0, "", price=quote.entry_price(side), volume=request.volume)

        fresh(quote, self._clock.now())
        if why := request.outdated(quote.entry_price(side), spec.point, self._clock.now()):
            return no(0, why)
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
        now, side, volume = self._clock.now(), request.side, request.volume
        commission = self._commission.get(request.symbol, 0.0) * 1e-4 * answer.price
        costs = self.spec(request.symbol).loss_per_lot(commission) * volume if commission else 0.0
        minute = now.replace(second=0, microsecond=0)
        if not _reaching(self.minutes(request.symbol, minute, now), side, request.sl, request.tp).is_empty():
            # it was there before the entry, and later nobody can tell whether it has come back
            minute += timedelta(minutes=1)
        with self._db.write() as con:
            identifier = insert(
                con,
                "paper",
                {
                    "symbol": request.symbol,
                    "side": int(side),
                    "volume": volume,
                    "price_open": answer.price,
                    "sl": request.sl,
                    "tp": request.tp,
                    "time_open": iso(now),
                    "magic": request.magic,
                    "comment": request.intent_id,
                    "since": iso(minute),
                    "costs": -costs,
                },
            )
        return OrderResult(
            Outcome.FILLED, DONE, "symulacja", identifier, 2 * identifier, answer.price, volume
        )

    def _leave(self, request: OrderRequest, answer: OrderResult) -> OrderResult:
        row = next((r for r in self._open() if r["identifier"] == request.close_ticket), None)
        if row is None:  # a level was reached in this very moment
            return OrderResult(Outcome.REJECTED, POSITION_CLOSED, _GONE)
        self._finish(row, answer.price, self._clock.now(), "EXPERT")
        ticket = row["identifier"]
        return OrderResult(
            Outcome.FILLED, DONE, "symulacja", ticket, 2 * ticket + 1, answer.price, row["volume"]
        )

    # -- stops and targets -----------------------------------------------------------------------

    def _open(self) -> list[sqlite3.Row]:
        """Open positions, after every minute since the entry was compared with their levels.

        Every one at each look: after a break the terminal can have the latest minutes before the missing.
        """
        now = self._clock.now()
        rows, still = self._db.query("SELECT * FROM paper WHERE time_close IS NULL ORDER BY identifier"), []
        for row in rows:
            ended = False
            with suppress(BrokerError):  # asked again with the next look, and the others do not wait for it
                ended = self._hit(row, now)
            if not ended:
                still.append(row)
        return still

    def _hit(self, row: sqlite3.Row, now: datetime) -> bool:
        """Close the position in the first minute that touches a level. The stop comes first."""
        side, sl, tp = Side(row["side"]), row["sl"], row["tp"]
        found = _reaching(self.minutes(row["symbol"], parse(row["since"]), now), side, sl, tp)
        if found.is_empty():
            return False
        bar = found.row(0, named=True)
        if bar["stopped"]:
            jumped = bar["t"] > parse(row["time_open"]) and (bar["first"] - sl) * side < 0
            out = (bar["first"] if jumped else sl) - side * self._fills.stop_slippage * bar["spread"]
            self._finish(row, out, bar["t"], "SL")
        else:
            self._finish(row, tp, bar["t"], "TP")
        return True

    def _finish(self, row: sqlite3.Row, price: float, moment: datetime, reason: str) -> None:
        closed, profit = max(moment, parse(row["time_open"])), self._result(row, price)
        with self._db.write() as con:
            con.execute(
                "UPDATE paper SET account = ?, time_close = ?, price_close = ?, profit = ?, reason = ?"
                " WHERE identifier = ? AND time_close IS NULL",
                (self._name, iso(closed), price, profit, reason, row["identifier"]),
            )

    def _result(self, row: sqlite3.Row, price: float) -> float:
        move = (price - row["price_open"]) * row["side"]
        if not move:
            return 0.0
        money: float = self.spec(row["symbol"]).loss_per_lot(abs(move)) * row["volume"]
        return money if move > 0 else -money


def _reaching(bars: pl.DataFrame, side: Side, sl: float, tp: float) -> pl.DataFrame:
    """The minutes that touch the stop or the target, in the prices at which the position is closed."""
    spread = pl.max_horizontal("sp", pl.col("ao") - pl.col("bo"), pl.col("ah") - pl.col("bh"))
    shift = spread if side is Side.SHORT else pl.lit(0.0)  # a short is closed at the ask
    worst, best = ("bl", "bh") if side is Side.LONG else ("bh", "bl")
    seen = bars.select(
        "t",
        spread=spread,
        first=pl.col("bo") + shift,
        stopped=(pl.col(worst) + shift - sl) * int(side) <= 0,
        gained=(pl.col(best) + shift - tp) * int(side) >= 0 if tp else pl.lit(False),
    )
    return seen.filter(pl.col("stopped") | pl.col("gained"))
