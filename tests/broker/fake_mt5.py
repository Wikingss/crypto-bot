"""A stand-in for the `MetaTrader5` package, with a small broker behind it.

It answers like the package 5.0.6231: `None` and `last_error()` instead of exceptions, named tuples with
the package's field names, the server's wall clock written as if it were UTC, silence about unknown keys
and refusal of arguments of the wrong type. The desk's own adapter runs on it unchanged:

    clock = ManualClock(datetime(2026, 11, 10, 15, 0, tzinfo=UTC))
    api = FakeMt5(clock)                            # a hedging demo account; gold at 3600.00 / 3600.18
    broker = Mt5Broker(CHOSEN, clock, api)          # the settings of an owner who has chosen this account
    broker.connect()

What a test can do to the world outside:

    api.price("XAUUSD", 3590.0)                     a new quote; stops and targets it touches are executed
    clock.advance(minutes=30)                       time passes, quotes keep coming while the market is open
    api.freeze()   /  api.thaw()                    quotes stop, so the last ones grow old  /  come again
    api.script(retcode=10012, fills_after=1800)     next order: "timeout", and it fills half an hour later
    api.script(retcode=10010, volume=0.01)          next order: only this much of it is filled
    api.script(error=-10002, fills_after=0)         next order: filled at once, but the answer is lost
    api.script(raises=OSError("pipe"))              next order: the package itself breaks, nothing is filled
    api.lag = 2.0                                   the lists show positions and deals as they were 2 s ago
    api.disconnect()  /  api.reconnect()            the terminal loses  /  finds the broker's server
    api.kill()                                      the terminal is gone until the next initialize()
    api.add("EURUSD", 1.08, digits=5, contract=100_000, spread=8)
    api.history("XAUUSD", frame)                    minute bars in BAR_SCHEMA instead of generated ones
    api.account["trade_mode"] = api.ACCOUNT_TRADE_MODE_REAL
    api.symbols["XAUUSD"]["trade_tick_value_loss"] = 0.1
    api.broken["positions_get"] = -1                this function fails with this error from now on

Everything that reached the server is in `api.sent`. An order without a script is judged like a broker
would: closed market, trade mode, volume step, filling mode, stops, margin, and then filled at the quote.
"""

from __future__ import annotations

import json
from collections import deque, namedtuple
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from desk.clock import SERVER_ZONES, ServerZone, is_market_open
from desk.config import BrokerSettings

#: Numbers of the real package, taken from its own source file (version 5.0.6231).
CONSTANTS: dict[str, int] = json.loads(
    Path(__file__).with_name("mt5_constants.json").read_text(encoding="utf-8")
)
ERRORS = {
    1: "Success",
    -1: "Terminal: Call failed",
    -2: "Invalid arguments",
    -3: "Terminal: Out of memory",
    -4: "Terminal: Not found",
    -5: "Terminal: Incompatible versions, please install the latest version of Terminal and Python module",
    -6: "Terminal: Authorization failed",
    -7: "Terminal: Unsupported function",
    -8: "Auto-Trading using Python API disabled in Terminal",
    -10000: "IPC call failed",
    -10001: "IPC send failed",
    -10002: "IPC recv failed",
    -10003: "IPC initialize failed, Process create failed 'C:/MT5/terminal64.exe'",
    -10004: "No IPC connection",
    -10005: "IPC timeout",
}
COMMENTS = {
    10009: "Request executed",
    10010: "Request executed partially",
    10014: "Invalid volume",
    10016: "Invalid stops",
    10017: "Trade disabled",
    10018: "Market closed",
    10019: "No money",
    10027: "AutoTrading disabled by client",
    10030: "Unsupported filling mode",
    10036: "Position doesn't exist",
}
#: Sides that may be opened in each trade mode, and the answer to the others.
MODES: dict[int, tuple[tuple[int, ...], int]] = {
    CONSTANTS["SYMBOL_TRADE_MODE_DISABLED"]: ((), 10017),
    CONSTANTS["SYMBOL_TRADE_MODE_LONGONLY"]: ((1,), 10042),
    CONSTANTS["SYMBOL_TRADE_MODE_SHORTONLY"]: ((-1,), 10043),
    CONSTANTS["SYMBOL_TRADE_MODE_CLOSEONLY"]: ((), 10044),
    CONSTANTS["SYMBOL_TRADE_MODE_FULL"]: ((1, -1), 0),
}

AccountInfo = namedtuple(
    "AccountInfo",
    "login trade_mode leverage limit_orders margin_so_mode trade_allowed trade_expert margin_mode"
    " currency_digits fifo_close balance credit profit equity margin margin_free margin_level"
    " margin_so_call margin_so_so margin_initial margin_maintenance assets liabilities"
    " commission_blocked name server currency company",
)
TerminalInfo = namedtuple(
    "TerminalInfo",
    "community_account community_connection connected dlls_allowed trade_allowed tradeapi_disabled"
    " email_enabled ftp_enabled notifications_enabled mqid build maxbars codepage ping_last"
    " community_balance retransmission company name language path data_path commondata_path",
)
#: The fields that describe a contract; the package has some sixty more.
SymbolInfo = namedtuple(
    "SymbolInfo",
    "custom select visible time digits spread spread_float trade_calc_mode trade_mode trade_stops_level"
    " trade_freeze_level trade_exemode filling_mode order_mode bid ask last point trade_tick_value"
    " trade_tick_value_profit trade_tick_value_loss trade_tick_size trade_contract_size volume_min"
    " volume_max volume_step volume_limit currency_base currency_profit currency_margin description name"
    " path",
)
Tick = namedtuple("Tick", "time bid ask last volume time_msc flags volume_real")
TradePosition = namedtuple(
    "TradePosition",
    "ticket time time_msc time_update time_update_msc type magic identifier reason volume price_open"
    " sl tp price_current swap profit symbol comment external_id",
)
TradeDeal = namedtuple(
    "TradeDeal",
    "ticket order time time_msc type entry magic position_id reason volume price commission swap profit"
    " fee symbol comment external_id",
)
TradeRequest = namedtuple(
    "TradeRequest",
    "action magic order symbol volume price stoplimit sl tp deviation type type_filling type_time"
    " expiration comment position position_by",
)
OrderSendResult = namedtuple(
    "OrderSendResult",
    "retcode deal order volume price bid ask comment request_id retcode_external request",
)
OrderCheckResult = namedtuple(
    "OrderCheckResult", "retcode balance equity profit margin margin_free margin_level comment request"
)
RATES = np.dtype(
    [
        ("time", "<i8"),
        ("open", "<f8"),
        ("high", "<f8"),
        ("low", "<f8"),
        ("close", "<f8"),
        ("tick_volume", "<u8"),
        ("spread", "<i4"),
        ("real_volume", "<u8"),
    ]
)
_BAR_FIELDS = ("open", "high", "low", "close", "tick_volume", "spread")
_FLOATS = {"volume", "price", "stoplimit", "sl", "tp"}
_TEXTS = {"symbol", "comment"}
_NOT_BELOW_ZERO = {"deviation", "magic", "position"}
_LONGEST_TEXT = 29


CHOSEN = BrokerSettings(login=5_012_345, server="Broker-Demo")


class ManualClock:
    """Time that moves only when a test moves it or the program sleeps."""

    def __init__(self, now: datetime) -> None:
        self.time = now

    def now(self) -> datetime:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.advance(seconds=seconds)

    def advance(self, **parts: float) -> None:
        """`advance(minutes=5)`; takes the arguments of `timedelta`."""
        self.time += timedelta(**parts)


@dataclass(frozen=True)
class _Script:
    retcode: int | None
    error: int | None
    raises: Exception | None
    volume: float | None
    fills_after: float | None


@dataclass
class _Open:
    ticket: int
    symbol: str
    side: int
    volume: float
    price: float
    sl: float
    tp: float
    magic: int
    comment: str
    time: datetime


class FakeMt5:
    __author__ = "MetaQuotes Ltd."
    __version__ = "5.0.6231"

    def __init__(
        self, clock: ManualClock, *, zone: ServerZone = SERVER_ZONES["NY+7"], hedging: bool = True
    ) -> None:
        for name, value in CONSTANTS.items():
            setattr(self, name, value)
        self.clock = clock
        self.zone = zone
        """The rule of the server's clock, for bars, deals and quotes."""
        self.skew = timedelta(0)
        """New quotes, deals and positions run ahead of that rule by this much, as if the broker had changed
        its clock. Less than nothing stands for a computer that is fast."""
        self.account: dict[str, Any] = dict.fromkeys(AccountInfo._fields, 0) | {
            "login": CHOSEN.login,
            "server": "Broker-Demo",
            "name": "Jan",
            "company": "Broker Ltd",
            "currency": "USD",
            "currency_digits": 2,
            "leverage": 20,
            "trade_mode": CONSTANTS["ACCOUNT_TRADE_MODE_DEMO"],
            "margin_mode": CONSTANTS[f"ACCOUNT_MARGIN_MODE_RETAIL_{'HEDGING' if hedging else 'NETTING'}"],
            "trade_allowed": True,
            "trade_expert": True,
            "fifo_close": False,
            "balance": 1000.0,
        }
        self.terminal: dict[str, Any] = dict.fromkeys(TerminalInfo._fields, 0) | {
            "connected": True,
            "trade_allowed": True,
            "tradeapi_disabled": False,
            "build": 6410,
            "maxbars": 1_000_000,
            "ping_last": 23_456,
            "name": "MetaTrader 5",
        }
        self.rates = {"USD": 1.0, "EUR": 1.1, "JPY": 0.0065}
        """Value of one unit of a profit currency in the account's currency."""
        self.commission = 0.0
        """Per lot and side."""
        self.first_bar = clock.now() - timedelta(days=800)
        """The broker has no older bars."""
        self.downloads: deque[int] = deque()
        """A history that is still arriving: the next answers hold only this many of the newest bars."""
        self.quote_delay = 0.0
        """Seconds between adding a symbol to the Market Watch and its first quote."""
        self.lag = 0.0
        """Seconds until the lists of positions and deals show what has happened at the server."""
        self.start_error: int | None = None
        """The next `initialize` calls fail with this error."""
        self.broken: dict[str, int] = {}
        self.initialized_with: dict[str, Any] = {}
        self.sent: list[dict[str, Any]] = []
        self.symbols: dict[str, dict[str, Any]] = {}
        self._quotes: dict[str, tuple[float, float]] = {}
        self._stopped: dict[str, datetime] = {}
        self._awaited: dict[str, datetime] = {}
        self._history: dict[str, pl.DataFrame] = {}
        self._scripts: deque[_Script] = deque()
        self._late: list[tuple[datetime, dict[str, Any]]] = []
        self._open: list[_Open] = []
        self._deals: list[dict[str, Any]] = []
        self._past: list[tuple[datetime, list[_Open], int]] = []
        self._last_ticket = 9_000_000
        self._piped = self._met = False
        self._running = True
        self._error = (1, ERRORS[1])
        opened = clock.now() - timedelta(days=30)
        self._book(opened, type=CONSTANTS["DEAL_TYPE_BALANCE"], profit=1000.0)
        self.add("XAUUSD", 3600.0)
        self.add("EURUSD", 1.08, digits=5, contract=100_000.0, spread=8)

    # -- the world outside -------------------------------------------------------------------

    def add(
        self,
        name: str,
        bid: float,
        *,
        spread: int = 18,
        digits: int = 2,
        contract: float = 100.0,
        profit: str = "USD",
        **fields: Any,
    ) -> None:
        """Offer one more symbol. `fields` override whatever `symbol_info` says about it."""
        point = round(10.0**-digits, digits)
        value = point * contract * self.rates[profit]
        self.symbols[name] = dict.fromkeys(SymbolInfo._fields, 0) | {
            "name": name,
            "path": f"Demo\\{name}",
            "description": name,
            "select": True,
            "visible": True,
            "digits": digits,
            "point": point,
            "trade_tick_size": point,
            "trade_tick_value": value,
            "trade_tick_value_profit": value,
            "trade_tick_value_loss": value,
            "trade_contract_size": contract,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
            "trade_mode": CONSTANTS["SYMBOL_TRADE_MODE_FULL"],
            "trade_exemode": CONSTANTS["SYMBOL_TRADE_EXECUTION_MARKET"],
            "filling_mode": 1 | 2,
            "currency_base": name[:3],
            "currency_profit": profit,
            "currency_margin": name[:3],
            **fields,
        }
        self._quotes[name] = (bid, round(bid + spread * point, digits))

    def price(self, symbol: str, bid: float, ask: float | None = None) -> None:
        """A new quote now. Without `ask` the spread stays as it was."""
        self._settle()
        old_bid, old_ask = self._quotes[symbol]
        digits = self.symbols[symbol]["digits"]
        self._quotes[symbol] = (bid, round(bid + old_ask - old_bid, digits) if ask is None else ask)
        if symbol in self._stopped:
            self._stopped[symbol] = self.clock.now()
        self._touch(symbol)

    def freeze(self, *symbols: str) -> None:
        """No new quotes, for these symbols or for all of them."""
        for symbol in symbols or self.symbols:
            self._stopped.setdefault(symbol, self._quoted(symbol))

    def thaw(self) -> None:
        self._stopped.clear()

    def script(
        self,
        *,
        retcode: int | None = None,
        error: int | None = None,
        raises: Exception | None = None,
        volume: float | None = None,
        fills_after: float | None = None,
    ) -> None:
        """How the next order that has no script yet is answered: a code, no answer with an error, a crash.

        Codes 10009 and 10010 fill at once. With any other answer nothing is filled, unless `fills_after`
        says after how many seconds the server does it all the same.
        """
        if [retcode, error, raises].count(None) != 2:
            raise ValueError("exactly one of retcode, error and raises")
        self._scripts.append(_Script(retcode, error, raises, volume, fills_after))

    def disconnect(self) -> None:
        self.terminal["connected"] = False
        self.freeze()

    def reconnect(self) -> None:
        self.terminal["connected"] = True
        self.thaw()

    def kill(self) -> None:
        self._running = False

    def history(self, symbol: str, bars: pl.DataFrame) -> None:
        """Minute bars in UTC and `BAR_SCHEMA`. Those after the present moment stay hidden until then."""
        self._history[symbol] = bars

    # -- the package: connection -------------------------------------------------------------

    def initialize(self, *args: Any, **kwargs: Any) -> bool:
        self._error = (1, ERRORS[1])
        self._piped = False
        self.initialized_with = kwargs | ({"path": args[0]} if args else {})
        timeout = kwargs.get("timeout", 60_000)
        if not isinstance(self.initialized_with.get("path", ""), str) or not isinstance(timeout, int):
            self._fail(-2)
            return False
        if self.start_error is not None:
            self._fail(self.start_error)
            return False
        self._piped = self._met = self._running = True
        return True

    def shutdown(self) -> bool:
        self._error = (1, ERRORS[1])
        self._piped = False
        return True

    def last_error(self) -> tuple[int, str]:
        return self._error

    def version(self) -> tuple[int, int, str] | None:
        return (500, self.terminal["build"], "10 Dec 2026") if self._ready("version") else None

    # -- the package: questions --------------------------------------------------------------

    def terminal_info(self) -> Any:
        return TerminalInfo(**self.terminal) if self._ready("terminal_info") else None

    def account_info(self) -> Any:
        if not self._ready("account_info"):
            return None
        profit, margin = self._profit(), self._margin_used()
        equity = self.account["balance"] + self.account["credit"] + profit
        return AccountInfo(
            **self.account
            | {
                "balance": round(self.account["balance"], 2),
                "profit": round(profit, 2),
                "equity": round(equity, 2),
                "margin": round(margin, 2),
                "margin_free": round(equity - margin, 2),
                "margin_level": round(equity / margin * 100, 2) if margin else 0.0,
            }
        )

    def symbols_get(self, *args: Any, **kwargs: Any) -> Any:
        if not self._ready("symbols_get"):
            return None
        return tuple(self._info(name) for name in self.symbols)

    def symbol_info(self, *args: Any) -> Any:
        if not self._ready("symbol_info") or not self._knows(args):
            return None
        return self._info(args[0])

    def symbol_select(self, *args: Any) -> bool:
        if not self._ready("symbol_select") or not self._knows(args[:1]):
            return False
        info, enable = self.symbols[args[0]], bool((*args, True)[1])
        if enable and not info["select"]:
            self._awaited[args[0]] = self.clock.now() + timedelta(seconds=self.quote_delay)
        info["select"] = info["visible"] = enable
        return True

    def symbol_info_tick(self, *args: Any) -> Any:
        if not self._ready("symbol_info_tick") or not self._knows(args):
            return None
        if not self.symbols[args[0]]["select"]:
            return self._fail(-1)
        bid, ask = self._quote(args[0])
        if not bid:
            return Tick(0, 0.0, 0.0, 0.0, 0, 0, 0, 0.0)
        stamp = round(self._server(self._quoted(args[0]) + self.skew) * 1000)
        return Tick(stamp // 1000, bid, ask, 0.0, 0, stamp, 6, 0.0)

    def copy_rates_range(self, *args: Any) -> Any:
        if not self._ready("copy_rates_range"):
            return None
        if (
            len(args) != 4
            or not isinstance(args[0], str)
            or not isinstance(args[1], int)
            or not all(isinstance(x, int | float | datetime) for x in args[2:])
        ):
            return self._fail(-2)
        if args[0] not in self.symbols or not self.symbols[args[0]]["select"]:
            return self._fail(-1)
        since, until = (int(x.timestamp() if isinstance(x, datetime) else x) for x in args[2:])
        rates = self._bars(args[0], {1: 60, 16385: 3600}[args[1]], since, until)
        arrived = self.downloads.popleft() if self.downloads else len(rates)
        return rates[max(len(rates) - arrived, 0) :]

    def order_calc_profit(self, *args: Any) -> float | None:
        if not self._ready("order_calc_profit") or not self._calculable(args, 5):
            return None
        action, symbol, volume, opened, closed = args
        side = 1 if action == CONSTANTS["ORDER_TYPE_BUY"] else -1
        return round(self._result(symbol, side, volume, opened, closed), 2)

    def order_calc_margin(self, *args: Any) -> float | None:
        if not self._ready("order_calc_margin") or not self._calculable(args, 4):
            return None
        _, symbol, volume, price = args
        return round(self._blocked(symbol, volume, price), 2)

    def positions_get(self, *args: Any, **kwargs: Any) -> Any:
        if not self._ready("positions_get"):
            return None
        if args:
            return self._fail(-2, "Unnamed arguments not allowed")
        rows = [
            p
            for p in self._listed()[0]
            if kwargs.get("symbol") in (None, p.symbol) and kwargs.get("ticket") in (None, p.ticket)
        ]
        return tuple(self._position(p) for p in rows)

    def history_deals_get(self, *args: Any, **kwargs: Any) -> Any:
        if not self._ready("history_deals_get"):
            return None
        if len(args) != 2 or not all(isinstance(x, int | float | datetime) for x in args):
            return self._fail(-2)
        since, until = (int(x.timestamp() if isinstance(x, datetime) else x) for x in args)
        rows = (TradeDeal(**d) for d in self._listed()[1])
        return tuple(d for d in rows if since <= d.time <= until)

    # -- the package: orders -----------------------------------------------------------------

    def order_check(self, *args: Any, **kwargs: Any) -> Any:
        request = self._parse(args, kwargs)
        if request is None or not self._ready("order_check"):
            return None
        code = self._refusal(request, sending=False)
        info = self.account_info()
        margin = 0.0 if request["position"] else self._blocked(request["symbol"], request["volume"], 0.0)
        return OrderCheckResult(
            code,
            info.balance,
            info.equity,
            info.profit,
            margin,
            info.margin_free - margin,
            0.0,
            COMMENTS.get(code, "") if code else "Done",
            TradeRequest(**request),
        )

    def order_send(self, *args: Any, **kwargs: Any) -> Any:
        request = self._parse(args, kwargs)
        if request is None or not self._ready("order_send"):
            return None
        if self.terminal["tradeapi_disabled"]:
            return self._fail(-8)
        self.sent.append(request)
        script = self._scripts.popleft() if self._scripts else None
        if script is None:
            code = self._refusal(request, sending=True)
            return self._answer(request, code) if code else self._filled(request, 10009, request["volume"])
        if script.retcode in (10009, 10010) and script.fills_after is None:
            return self._filled(request, script.retcode, script.volume or request["volume"])
        if script.fills_after is not None:
            due = self.clock.now() + timedelta(seconds=script.fills_after)
            self._late.append((due, request | {"volume": script.volume or request["volume"]}))
            self._settle()
        if script.raises is not None:
            raise script.raises
        if script.error is not None:
            return self._fail(script.error)
        return self._answer(request, script.retcode or 0)

    # -- inside: calls -----------------------------------------------------------------------

    def _fail(self, code: int, text: str = "") -> None:
        self._error = (code, text or ERRORS.get(code, ""))

    def _ready(self, function: str) -> bool:
        """What happens before every call: late orders are filled, a dead terminal is noticed."""
        self._settle()
        self._error = (1, ERRORS[1])
        code = self.broken.get(function)
        if not self._piped:  # this question needs to know the build, which the first connection tells
            code = -5 if function == "symbols_get" and not self._met else -10004
        elif not self._running:
            code = -10001  # it holds on to the broken pipe until it is connected anew
        if code is not None:
            self._fail(code)
        return code is None

    def _knows(self, args: tuple[Any, ...]) -> bool:
        if len(args) != 1 or not isinstance(args[0], str) or len(args[0]) > _LONGEST_TEXT:
            self._fail(-2)
        elif args[0] not in self.symbols:
            self._fail(-4)
        return self._error[0] == 1

    def _calculable(self, args: tuple[Any, ...], count: int) -> bool:
        if len(args) != count or not isinstance(args[1], str):
            self._fail(-2)
        elif args[1] not in self.symbols or not self.symbols[args[1]]["select"]:
            self._fail(-1)
        return self._error[0] == 1

    def _parse(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any] | None:
        """The package's own reading of a request: strict about types, blind to unknown keys."""
        self._error = (1, ERRORS[1])
        if args and kwargs:
            return self._fail(-2, "Unnamed arguments not allowed")
        if not kwargs and len(args) != 1:
            return self._fail(-2, "Invalid number of arguments")
        given = kwargs or args[0]
        if not isinstance(given, dict):
            return self._fail(-2)
        request: dict[str, Any] = {}
        for name in TradeRequest._fields:
            default: Any = "" if name in _TEXTS else 0.0 if name in _FLOATS else 0
            value = given.get(name, default)
            kind = str if name in _TEXTS else float if name in _FLOATS else int
            if not isinstance(value, kind) or (name in _TEXTS and len(value) > _LONGEST_TEXT):
                return self._fail(-2, f'Invalid "{name}" argument')
            if name in _NOT_BELOW_ZERO and value < 0:
                raise SystemError("<built-in function order_send> returned a result with an exception set")
            request[name] = value
        return request

    # -- inside: time, quotes and bars -------------------------------------------------------

    def _server(self, moment: datetime) -> float:
        return float(self.zone.from_utc([moment.timestamp()])[0])

    def _quoted(self, symbol: str) -> datetime:
        """When the last quote was made: now, unless the market is closed or the quotes were stopped."""
        return self._stopped.get(symbol) or _last_open(self.clock.now())

    def _quote(self, name: str) -> tuple[float, float]:
        """Zeros, as in the package, while the terminal has no quote of the symbol."""
        arrived = name not in self._awaited or self.clock.now() >= self._awaited[name]
        return self._quotes[name] if self.symbols[name]["select"] and arrived else (0.0, 0.0)

    def _info(self, name: str) -> Any:
        bid, ask = self._quote(name)
        live = {"bid": bid, "ask": ask, "spread": round((ask - bid) * 10 ** self.symbols[name]["digits"])}
        return SymbolInfo(**self.symbols[name] | live | {"time": int(self._server(self._quoted(name)))})

    def _bars(self, symbol: str, step: int, since: int, until: int) -> np.ndarray[Any, np.dtype[np.void]]:
        """Bars that opened between two server times, both included, up to the unfinished one."""
        first = max(self.first_bar, datetime.fromtimestamp(since - 15 * 3600, UTC))
        last = min(self.clock.now(), datetime.fromtimestamp(until + 15 * 3600, UTC))
        if symbol in self._history:
            frame = self._history[symbol].filter(pl.col("t") >= first, pl.col("t") <= last)
            point = self.symbols[symbol]["point"]
            stamps = frame["t"].dt.epoch("s").to_numpy()
            frame = frame.select("bo", "bh", "bl", "bc", "n", (pl.col("sp") / point).round())
            columns = [frame[c].to_numpy() for c in frame.columns]
        else:
            stamps = _open_times(first.date(), last.date(), step)
            stamps = stamps[(stamps >= first.timestamp()) & (stamps <= last.timestamp())]
            columns = self._wave(symbol, stamps, step)
        out = np.zeros(stamps.size, dtype=RATES)
        out["time"] = self.zone.from_utc(stamps)
        for name, column in zip(_BAR_FIELDS, columns, strict=True):
            out[name] = column
        if step > 60 and symbol in self._history and out.size:
            out = _hourly(out)
        return out[(out["time"] >= since) & (out["time"] <= until)]

    def _wave(self, symbol: str, stamps: np.ndarray, step: int) -> list[Any]:
        """Made-up prices around the present quote that swing by one percent a day."""
        bid, ask = self._quotes[symbol]
        digits, point = self.symbols[symbol]["digits"], self.symbols[symbol]["point"]
        ends = np.array([stamps, stamps + step]) / 86400 * 2 * np.pi
        opened, closed = np.round(bid * (1 + 0.005 * np.sin(ends)), digits)
        ticks, spread = np.full(stamps.size, step), np.full(stamps.size, round((ask - bid) / point))
        return [opened, np.maximum(opened, closed), np.minimum(opened, closed), closed, ticks, spread]

    # -- inside: money -----------------------------------------------------------------------

    def _result(self, symbol: str, side: int, volume: float, opened: float, closed: float) -> float:
        info = self.symbols[symbol]
        rate = self.rates[info["currency_profit"]]
        return float((closed - opened) * side * volume * info["trade_contract_size"] * rate)

    def _exit_price(self, symbol: str, side: int) -> float:
        bid, ask = self._quotes[symbol]
        return bid if side > 0 else ask

    def _profit(self) -> float:
        return sum(
            self._result(p.symbol, p.side, p.volume, p.price, self._exit_price(p.symbol, p.side))
            for p in self._open
        )

    def _blocked(self, symbol: str, volume: float, price: float) -> float:
        info = self.symbols[symbol]
        value = volume * info["trade_contract_size"] * (price or self._quotes[symbol][1])
        return float(value * self.rates[info["currency_profit"]] / self.account["leverage"])

    def _margin_used(self) -> float:
        return sum(self._blocked(p.symbol, p.volume, p.price) for p in self._open)

    # -- inside: the broker's desk -----------------------------------------------------------

    def _listed(self) -> tuple[list[_Open], list[dict[str, Any]]]:
        """Positions and deals as the terminal knows them, which is how they were `lag` seconds ago."""
        if not self.lag:
            return self._open, self._deals
        seen = self.clock.now() - timedelta(seconds=self.lag)
        positions, deals = next(((p, n) for moment, p, n in reversed(self._past) if moment <= seen), ([], 0))
        return positions, self._deals[:deals]

    @property
    def _hedging(self) -> bool:
        return bool(self.account["margin_mode"] == CONSTANTS["ACCOUNT_MARGIN_MODE_RETAIL_HEDGING"])

    def _target(self, request: dict[str, Any]) -> _Open | None:
        """The position that an order changes, if there is one.

        A hedging account finds it by the ticket. On a netting account a position "is identified by the
        symbol name", as the documentation puts it, so the ticket is not looked at.
        """
        if self._hedging:
            return next((p for p in self._open if p.ticket == request["position"]), None)
        return next((p for p in self._open if p.symbol == request["symbol"]), None)

    def _refusal(self, request: dict[str, Any], *, sending: bool) -> int:
        """Return code that turns the order down, or zero. Closed markets show only when it is sent."""
        info = self.symbols.get(request["symbol"])
        if info is None or request["action"] != 1 or request["type"] not in (0, 1):
            return 10013
        if not self.terminal["trade_allowed"]:
            return 10027
        if not self.account["trade_expert"]:
            return 10026
        if sending and not self.terminal["connected"]:
            return 10031
        side = 1 if request["type"] == CONSTANTS["ORDER_TYPE_BUY"] else -1
        filling, execution = request["type_filling"], info["trade_exemode"]
        if not (
            (filling == 0 and (execution < 2 or info["filling_mode"] & 1))
            or (filling == 1 and info["filling_mode"] & 2)
            or (filling == 2 and execution == 3)
        ):
            return 10030
        volume, steps = request["volume"], request["volume"] / info["volume_step"]
        if not info["volume_min"] <= volume <= info["volume_max"] or abs(steps - round(steps)) > 1e-6:
            return 10014
        target = self._target(request)
        if request["position"] and self._hedging:
            if target is None or target.symbol != request["symbol"]:
                return 10036
            if target.side == side:
                return 10013
            if volume > target.volume + 1e-9:
                return 10038
        elif target is None or target.side == side or volume > target.volume + 1e-9:  # it opens something
            allowed, answer = MODES[info["trade_mode"]]
            if side not in allowed:
                return answer
            if self._bad_stops(request, side, info):
                return 10016
            if self._blocked(request["symbol"], volume, 0.0) > self.account_info().margin_free:
                return 10019
        return 10018 if sending and not is_market_open(self.clock.now()) else 0

    def _bad_stops(self, request: dict[str, Any], side: int, info: dict[str, Any]) -> bool:
        """A stop or target on the wrong side of the price, too near to it, or off the price grid."""
        price, room = self._exit_price(request["symbol"], side), info["trade_stops_level"] * info["point"]
        for level, direction in ((request["sl"], -side), (request["tp"], side)):
            if level and (level - price) * direction <= room - 1e-9:
                return True
            if abs(level - round(level, info["digits"])) > 1e-9:
                return True
        return False

    def _answer(self, request: dict[str, Any], code: int, *, order: int = 0, deal: int = 0) -> Any:
        """An answer; price and volume are filled in only when something was traded."""
        bid, ask = self._quotes.get(request["symbol"], (0.0, 0.0))
        done = next((d for d in self._deals if deal and d["ticket"] == deal), None)
        return OrderSendResult(
            code,
            deal,
            order or (self._ticket() if code == CONSTANTS["TRADE_RETCODE_PLACED"] else 0),
            done["volume"] if done else 0.0,
            done["price"] if done else 0.0,
            bid,
            ask,
            COMMENTS.get(code, ""),
            1,
            0,
            TradeRequest(**request),
        )

    def _filled(self, request: dict[str, Any], code: int, volume: float) -> Any:
        deal = self._trade(request | {"volume": volume}, self.clock.now())
        return self._answer(request, code, order=self._deals[-1]["order"], deal=deal)

    def _ticket(self) -> int:
        self._last_ticket += 1
        return self._last_ticket

    def _settle(self) -> None:
        """Fill what the server was late with. Its price is the one that holds when somebody looks."""
        due = [late for late in self._late if late[0] <= self.clock.now()]
        self._late = [late for late in self._late if late not in due]
        for moment, request in due:
            if request["position"] and self._hedging and self._target(request) is None:
                continue  # another order was faster
            self._trade(request, moment)
            self._touch(request["symbol"])

    def _trade(self, request: dict[str, Any], moment: datetime) -> int:
        """Execute an order at the present quote; returns the number of its deal."""
        symbol, volume = request["symbol"], request["volume"]
        side = 1 if request["type"] == CONSTANTS["ORDER_TYPE_BUY"] else -1
        price = self._exit_price(symbol, -side)
        note = {
            "order": self._ticket(),
            "magic": request["magic"],
            "comment": request["comment"],
            "reason": CONSTANTS["DEAL_REASON_EXPERT"],
        }
        against = self._target(request)
        if against is not None and against.side != side:
            return self._reduce(against, volume, price, moment, note)
        if against is None:
            against = _Open(
                ticket=note["order"],
                symbol=symbol,
                side=side,
                volume=0.0,
                price=price,
                sl=request["sl"],
                tp=request["tp"],
                magic=request["magic"],
                comment=request["comment"],
                time=moment + self.skew,
            )
            self._open.append(against)
        total = against.volume + volume
        if against.volume:
            against.price = (against.price * against.volume + price * volume) / total
        against.volume = round(total, 8)
        kind = CONSTANTS["DEAL_TYPE_BUY" if side > 0 else "DEAL_TYPE_SELL"]
        deal = {"type": kind, "entry": CONSTANTS["DEAL_ENTRY_IN"], "position_id": against.ticket}
        return self._book(moment, symbol=symbol, volume=volume, price=price, **deal, **note)

    def _reduce(
        self, position: _Open, volume: float, price: float, moment: datetime, note: dict[str, Any]
    ) -> int:
        """Close a position or a part of it. On a netting account a larger order turns it around."""
        closed = min(volume, position.volume)
        profit = self._result(position.symbol, position.side, closed, position.price, price)
        deal = {
            "symbol": position.symbol,
            "position_id": position.ticket,
            "type": CONSTANTS["DEAL_TYPE_SELL" if position.side > 0 else "DEAL_TYPE_BUY"],
            "entry": CONSTANTS["DEAL_ENTRY_OUT" if volume <= position.volume + 1e-9 else "DEAL_ENTRY_INOUT"],
        }
        left = round(position.volume - volume, 8)
        if left > 0:
            position.volume = left
        elif left == 0:
            self._open.remove(position)
        else:
            position.side, position.volume, position.price = -position.side, -left, price
        return self._book(moment, volume=volume, price=price, profit=round(profit, 2), **deal, **note)

    def _touch(self, symbol: str) -> None:
        """Execute the stops and targets that the present quote has reached, at that quote."""
        for p in [p for p in self._open if p.symbol == symbol]:
            price = self._exit_price(symbol, p.side)
            for level, direction, name in ((p.sl, -p.side, "SL"), (p.tp, p.side, "TP")):
                if level and (price - level) * direction >= 0:
                    note = {
                        "order": self._ticket(),
                        "magic": p.magic,
                        "comment": f"[{name.lower()} {level:.{self.symbols[symbol]['digits']}f}]",
                        "reason": CONSTANTS[f"DEAL_REASON_{name}"],
                    }
                    self._reduce(p, p.volume, price, self.clock.now(), note)
                    break

    def _book(self, moment: datetime, **fields: Any) -> int:
        """Write a deal down, described by the package's field names, and settle it on the balance."""
        stamp = round(self._server(moment + self.skew) * 1000)
        row = dict.fromkeys(TradeDeal._fields, 0) | dict.fromkeys(("symbol", "comment", "external_id"), "")
        row |= dict.fromkeys(("volume", "price", "swap", "profit", "fee"), 0.0) | fields
        row["commission"] = -round(self.commission * row["volume"], 2)
        row |= {"ticket": self._ticket(), "time": stamp // 1000, "time_msc": stamp}
        self._deals.append(row)
        self._past.append((moment, [replace(p) for p in self._open], len(self._deals)))
        if row["symbol"]:
            self.account["balance"] += row["profit"] + row["commission"]
        return int(row["ticket"])

    def _position(self, p: _Open) -> Any:
        stamp, price = round(self._server(p.time) * 1000), self._exit_price(p.symbol, p.side)
        kind = CONSTANTS["POSITION_TYPE_BUY" if p.side > 0 else "POSITION_TYPE_SELL"]
        profit = round(self._result(p.symbol, p.side, p.volume, p.price, price), 2)
        return TradePosition(
            p.ticket,
            stamp // 1000,
            stamp,
            stamp // 1000,
            stamp,
            kind,
            p.magic,
            p.ticket,
            CONSTANTS["DEAL_REASON_EXPERT"],
            p.volume,
            p.price,
            p.sl,
            p.tp,
            price,
            0.0,
            profit,
            p.symbol,
            p.comment,
            "",
        )


def _last_open(moment: datetime) -> datetime:
    """The moment itself, or the last second before the market closed."""
    if is_market_open(moment):
        return moment
    moment = moment.replace(second=59, microsecond=0) - timedelta(minutes=1)
    while not is_market_open(moment):
        moment -= timedelta(minutes=1)
    return moment


@lru_cache(maxsize=32)
def _open_times(first: Any, last: Any, step: int) -> np.ndarray[Any, np.dtype[np.int64]]:
    """Start of every bar between two dates, in UTC seconds, while gold trades."""
    days = pl.datetime_range(
        datetime(first.year, first.month, first.day, tzinfo=UTC),
        datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(days=1),
        f"{step}s",
        time_unit="us",
        closed="left",
        eager=True,
    )
    local = pl.col("t").dt.convert_time_zone("America/New_York")
    hour, weekday = local.dt.hour(), local.dt.weekday()
    shut = (hour == 17) | (weekday == 6) | ((weekday == 5) & (hour >= 17)) | ((weekday == 7) & (hour < 18))
    return pl.DataFrame({"t": days}).filter(~shut)["t"].dt.epoch("s").to_numpy()


def _hourly(minutes: np.ndarray[Any, np.dtype[np.void]]) -> np.ndarray[Any, np.dtype[np.void]]:
    hours, first = np.unique(minutes["time"] // 3600, return_index=True)
    out = minutes[first].copy()
    out["time"] = hours * 3600
    last: Iterable[int] = np.append(first[1:], minutes.size) - 1
    out["close"] = minutes["close"][last]
    out["high"] = np.maximum.reduceat(minutes["high"], first)
    out["low"] = np.minimum.reduceat(minutes["low"], first)
    out["tick_volume"] = np.add.reduceat(minutes["tick_volume"], first)
    return out
