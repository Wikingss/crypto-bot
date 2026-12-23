"""The real `MetaTrader5` package, with the stand-in as its terminal. Windows only.

`RealMt5` is a `FakeMt5` whose functions take the long way: the stand-in decides what the answer is, the
question goes through the package and a named pipe to another process (`relay.py`), and the answer comes
back through the package. So what the desk receives was made by the package's own machine code, and every
test of the desk can be repeated with it. On the way each call is checked:

- the terminal must hear exactly the question that the desk has asked, byte by byte,
- the package must return what the stand-in has answered, field by field, and the same number of an error.

The layout of the messages was read off version 5.0.6231 by sending it known bytes.
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from tests.broker.fake_mt5 import RATES, FakeMt5
from tests.broker.relay import frame, frames, receive

#: No file is needed there: the package finds the pipe by the name of the program.
TERMINAL = f"C:\\desk-tests\\{os.getpid()}\\terminal64.exe"

HELLO, LOGIN, STATE = 4, 5, 0x6D
COMMANDS = {
    "terminal_info": 0xB4,
    "account_info": 0xBE,
    "symbols_get": 0xAE,
    "symbol_info": 0xAA,
    "symbol_select": 0xAB,
    "symbol_info_tick": 0xAC,
    "positions_get": 0x79,
    "history_deals_get": 0x97,
    "copy_rates_range": 0x6B,
    "order_calc_profit": 0xA3,
    "order_calc_margin": 0xA2,
    "order_check": 0xA0,
    "order_send": 0xA1,
}


def _layout(text: str) -> list[tuple[str, str]]:
    """`"I build ? connected 260 path"`: pairs of a format, or of the length of a text, and a name."""
    words = text.split()
    return [
        (name, kind if len(kind) == 1 and not kind.isdigit() else f"{2 * int(kind)}s")
        for kind, name in zip(words[::2], words[1::2], strict=True)
    ]


LAYOUTS = {
    "terminal_info": _layout(
        "I build ? community_account ? community_connection ? connected ? dlls_allowed ? trade_allowed"
        " ? email_enabled ? ftp_enabled ? notifications_enabled I maxbars ? mqid i codepage i ping_last"
        " d community_balance d retransmission 260 company 260 name 260 language 260 path 260 data_path"
        " 260 commondata_path ? tradeapi_disabled"
    ),
    "account_info": _layout(
        "Q login I trade_mode I leverage I limit_orders I margin_so_mode ? trade_allowed ? trade_expert"
        " I margin_mode I currency_digits ? fifo_close d balance d credit d profit d equity d margin"
        " d margin_free d margin_level d margin_so_call d margin_so_so d margin_initial"
        " d margin_maintenance d assets d liabilities d commission_blocked 128 name 64 server"
        " 32 currency 128 company"
    ),
    "symbol_info": _layout(
        "? custom I chart_mode ? select ? visible Q session_deals Q session_buy_orders"
        " Q session_sell_orders Q volume Q volumehigh Q volumelow q time I digits i spread ? spread_float"
        " I ticks_bookdepth I trade_calc_mode I trade_mode q start_time q expiration_time"
        " i trade_stops_level i trade_freeze_level I trade_exemode I swap_mode I swap_rollover3days"
        " ? margin_hedged_use_leg i expiration_mode i filling_mode i order_mode I order_gtc_mode"
        " I option_mode I option_right d bid d bidhigh d bidlow d ask d askhigh d asklow d last"
        " d lasthigh d lastlow d volume_real d volumehigh_real d volumelow_real d option_strike d point"
        " d trade_tick_value d trade_tick_value_profit d trade_tick_value_loss d trade_tick_size"
        " d trade_contract_size d trade_accrued_interest d trade_face_value d trade_liquidity_rate"
        " d volume_min d volume_max d volume_step d volume_limit d swap_long d swap_short"
        " d margin_initial d margin_maintenance d session_volume d session_turnover d session_interest"
        " d session_buy_orders_volume d session_sell_orders_volume d session_open d session_close"
        " d session_aw d session_price_settlement d session_price_limit_min d session_price_limit_max"
        " d margin_hedged d price_change d price_volatility d price_theoretical d price_greeks_delta"
        " d price_greeks_theta d price_greeks_gamma d price_greeks_vega d price_greeks_rho"
        " d price_greeks_omega d price_sensitivity 32 basis 64 category 16 currency_base"
        " 16 currency_profit 16 currency_margin 256 bank 64 description 64 exchange 256 formula 16 isin"
        " 256 page 128 path 32 name"
    ),
    "symbol_info_tick": _layout("q time d bid d ask d last Q volume q time_msc I flags d volume_real"),
    "positions_get": _layout(
        "Q ticket q time q time_msc q time_update q time_update_msc I type Q magic Q identifier I reason"
        " d volume d price_open d sl d tp d price_current d (unknown) d swap d profit 32 symbol 32 comment"
        " 32 external_id"
    ),
    "history_deals_get": _layout(
        "Q ticket Q order q time q time_msc I type I entry Q magic Q position_id I reason d volume d price"
        " d commission d swap d profit d fee 32 symbol 32 comment 32 external_id"
    ),
    "order_check": _layout(
        "I retcode d balance d equity d profit d margin d margin_free d margin_level 100 comment"
    ),
    "order_send": _layout(
        "I retcode Q deal Q order d volume d price d bid d ask 100 comment I request_id i retcode_external"
    ),
    "request": _layout(
        "I action Q magic Q order 32 symbol d volume d price d stoplimit d sl d tp Q deviation I type"
        " I type_filling I type_time q expiration 32 comment Q position Q position_by"
    ),
}
LAYOUTS["symbols_get"] = LAYOUTS["symbol_info"]
FORMATS = {name: struct.Struct("<" + "".join(kind for _, kind in rows)) for name, rows in LAYOUTS.items()}


class Difference(BaseException):
    """The package did not do what the stand-in does. No `except Exception` of the desk may hide it."""


class Unspeakable(Exception):
    """A test has invented an answer that no terminal can give, such as a number where a text belongs."""


def pack(name: str, row: Any) -> bytes:
    """The stand-in fills what it does not know with 0; everything else must be of the kind of its field."""
    values = []
    for field, kind in LAYOUTS[name]:
        value = row.get(field, 0) if isinstance(row, dict) else getattr(row, field, 0)
        wanted = str if kind[-1] == "s" else {"?": bool, "d": int | float}.get(kind, int)
        lazy = type(value) is int and value == 0
        if not lazy and ((type(value) is bool) != (wanted is bool) or not isinstance(value, wanted)):
            raise Unspeakable(field, value)
        if wanted is str:
            text = value or ""
            if 2 * len(text) >= int(kind[:-1]):
                raise Unspeakable(field, value)
            values.append(text.encode("utf-16le"))
        else:
            values.append(value)
    try:
        return FORMATS[name].pack(*values)
    except (struct.error, OverflowError) as exc:
        raise Unspeakable(str(exc)) from exc


def _text(text: str) -> bytes:
    return struct.pack("<I", len(text)) + text.encode("utf-16le")


def _seconds(moment: Any) -> int:
    return int(moment.timestamp() if isinstance(moment, datetime) else moment)


def question(function: str, args: tuple[Any, ...]) -> bytes:
    """What the terminal has to hear when the desk calls this."""
    if function in ("order_check", "order_send"):
        return pack("request", args[0])
    if function == "history_deals_get":
        return struct.pack("<qq", *map(_seconds, args))
    if function == "copy_rates_range":
        return _text(args[0]) + struct.pack("<Iqq", args[1], *map(_seconds, args[2:]))
    if function in ("order_calc_profit", "order_calc_margin"):
        return struct.pack("<I", args[0]) + _text(args[1]) + struct.pack(f"<{len(args) - 2}d", *args[2:])
    return b"".join(_text(x) if isinstance(x, str) else struct.pack("<?", x) for x in args)


def answer(function: str, found: Any) -> bytes:
    if function == "symbol_select":
        return b""
    if function in ("order_calc_profit", "order_calc_margin"):
        return struct.pack("<d", found)
    if function == "copy_rates_range":
        return struct.pack("<I", len(found)) + found.astype(RATES).tobytes()
    if function in ("positions_get", "history_deals_get", "symbols_get"):
        return struct.pack("<I", len(found)) + b"".join(pack(function, row) for row in found)
    return pack(function, found)


def _pipe(program: str) -> str:
    return (
        "\\\\.\\pipe\\MT5.Terminal." + hashlib.sha256(program.lower().encode("utf-16le")).hexdigest().upper()
    )


class _Library:
    """The one package of this process and the process at the other end of its pipe."""

    def __init__(self) -> None:
        import MetaTrader5

        self.api: Any = MetaTrader5
        self.relay: subprocess.Popen[bytes] | None = None
        self.owner: RealMt5 | None = None
        self.calls: Counter[str] = Counter()
        """How often each function was asked through the package, and `unspeakable` answers beside it."""

    def start(self) -> None:
        if self.relay is None:
            python = getattr(
                sys, "_base_executable", sys.executable
            )  # that of a venv only starts another one
            relay = [python, "-I", str(Path(__file__).with_name("relay.py")), _pipe(TERMINAL)]
            self.relay = subprocess.Popen(relay, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            assert self._hear() == b"ready"

    def stop(self) -> None:
        """The terminal is gone, without a farewell."""
        if self.relay is not None:
            self.relay.kill()
            self.relay.communicate()
            self.relay = None

    def tell(self, order: bytes) -> bytes:
        """Returns when the relay has understood."""
        self._end("stdin").write(frame(order))
        self._end("stdin").flush()
        return self._hear()

    def _hear(self) -> bytes:
        return receive(self._end("stdout"))

    def _end(self, name: str) -> Any:
        assert self.relay is not None, "nobody holds the other end of the pipe"
        return getattr(self.relay, name)

    def answers(self, command: int, status: int, data: bytes = b"") -> None:
        self.tell(b"A" + struct.pack("<Ii", command, status) + data)

    def heard(self) -> list[tuple[int, bytes]]:
        return [(struct.unpack_from("<I", q)[0], q[4:]) for q in frames(self.tell(b"H"))]


_library: _Library | None = None


def library() -> _Library:
    global _library
    _library = _library or _Library()
    return _library


class RealMt5(FakeMt5):
    _told: tuple[int, str] = (0, "")
    """The last error of the package, when this object asked it last."""

    # -- connection --------------------------------------------------------------------------

    def initialize(self, *args: Any, **kwargs: Any) -> bool:
        super().initialize(*args, **kwargs)
        code = self._error[0]
        real = library()
        real.start()
        real.answers(HELLO, code if code < 0 and code != -2 else 1, struct.pack("<I", self.terminal["build"]))
        real.answers(STATE, 1, struct.pack("<I", 2))
        if not args and isinstance(kwargs.get("path", ""), str):
            kwargs = kwargs | {"path": TERMINAL}
        started = real.api.initialize(*args, **kwargs)
        real.owner = self if started else None
        real.heard()
        _must(real.api.last_error()[0] == code, "initialize", real.api.last_error(), self._error)
        _must(started is (code == 1), "initialize", started, code)
        self._told = real.api.last_error()
        return bool(started)

    def shutdown(self) -> bool:
        super().shutdown()
        if library().owner in (self, None):
            library().owner = None
            return bool(library().api.shutdown())
        return True

    def kill(self) -> None:
        super().kill()
        if _library is not None and _library.owner is self:
            _library.stop()

    def last_error(self) -> tuple[int, str]:
        """The package's own words, unless a test has made up the last answer without it."""
        return self._told if self._told[0] == self._error[0] else self._error

    # -- questions and orders ----------------------------------------------------------------

    def terminal_info(self) -> Any:
        return self._real("terminal_info", super().terminal_info())

    def account_info(self) -> Any:
        return self._real("account_info", super().account_info())

    def symbols_get(self, *args: Any, **kwargs: Any) -> Any:
        return self._real("symbols_get", super().symbols_get(*args, **kwargs), *args, **kwargs)

    def symbol_info(self, *args: Any) -> Any:
        return self._real("symbol_info", super().symbol_info(*args), *args)

    def symbol_select(self, *args: Any) -> bool:
        return bool(self._real("symbol_select", super().symbol_select(*args), *args))

    def symbol_info_tick(self, *args: Any) -> Any:
        return self._real("symbol_info_tick", super().symbol_info_tick(*args), *args)

    def copy_rates_range(self, *args: Any) -> Any:
        return self._real("copy_rates_range", super().copy_rates_range(*args), *args)

    def order_calc_profit(self, *args: Any) -> Any:
        return self._real("order_calc_profit", super().order_calc_profit(*args), *args)

    def order_calc_margin(self, *args: Any) -> Any:
        return self._real("order_calc_margin", super().order_calc_margin(*args), *args)

    def positions_get(self, *args: Any, **kwargs: Any) -> Any:
        return self._real("positions_get", super().positions_get(*args, **kwargs), *args, **kwargs)

    def history_deals_get(self, *args: Any, **kwargs: Any) -> Any:
        return self._real("history_deals_get", super().history_deals_get(*args, **kwargs), *args, **kwargs)

    def order_check(self, *args: Any, **kwargs: Any) -> Any:
        return self._order("order_check", *args, **kwargs)

    def order_send(self, *args: Any, **kwargs: Any) -> Any:
        return self._order("order_send", *args, **kwargs)

    def _order(self, function: str, *args: Any, **kwargs: Any) -> Any:
        try:
            found = getattr(super(), function)(*args, **kwargs)
        except SystemError as exc:
            if "built-in" in str(exc):
                return _call(function, args, kwargs)  # it raises as well
            raise
        return self._real(function, found, *args, **kwargs)

    # -- inside ------------------------------------------------------------------------------

    def _real(self, function: str, found: Any, *args: Any, **kwargs: Any) -> Any:
        """`found` is the stand-in's answer; returned is the same after its way through the package."""
        real, (code, text) = library(), self._error
        failed = found is None or found is False
        try:
            data = b"" if failed else answer(function, found)
        except Unspeakable:
            data = None
        if data is None or (failed and code == 1):
            real.calls["unspeakable"] += 1
            return found
        self._take_the_package()
        reached = real.owner is self and self._running
        if reached:
            real.answers(COMMANDS[function], code if failed else 1, data)
        returned = _call(function, args, kwargs)
        real.calls[function] += 1
        error = real.api.last_error()
        _must(error[0] == code, function, error, (code, text))
        self._error, self._told = (code, text), error
        if reached:
            heard = real.heard()
            if heard or code != -2:  # with -2 the package may have refused the arguments itself
                asked = [(COMMANDS[function], question(function, args))]
                _must(heard == asked, f"what the terminal heard of {function}", heard, asked)
        _compare(function, returned, found)
        return returned

    def _take_the_package(self) -> None:
        """There is one package in a process, and several stand-ins may take turns."""
        real = library()
        if self._piped and real.owner is not self:
            real.start()
            real.answers(HELLO, 1, struct.pack("<I", self.terminal["build"]))
            real.answers(STATE, 1, struct.pack("<I", 2))
            _must(real.api.initialize(path=TERMINAL), "initialize", real.api.last_error())
            real.owner = self
            real.heard()
        elif not self._piped and self._running and real.owner is not None:
            real.api.shutdown()
            real.owner = None


def _call(function: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    """Keywords are passed on only where the desk has given some: the package sees also empty ones."""
    real = getattr(library().api, function)
    return real(*args, **kwargs) if kwargs else real(*args)


def _compare(where: str, returned: Any, expected: Any) -> None:
    """The stand-in writes 0 also where the package has an empty text or a No."""
    if isinstance(expected, np.ndarray):
        same = (
            returned.tobytes() == expected.astype(returned.dtype).tobytes()
        )  # also where a price is no number
        _must(same, where, returned, expected)
    elif hasattr(expected, "_fields"):
        for name in expected._fields:
            _compare(f"{where}.{name}", getattr(returned, name), getattr(expected, name))
    elif isinstance(expected, tuple):
        _must(len(returned) == len(expected), where, returned, expected)
        for mine, its in zip(returned, expected, strict=True):
            _compare(where, mine, its)
    else:
        nan = isinstance(expected, float) and math.isnan(expected) and math.isnan(returned)
        _must(nan or returned == expected or not (returned or expected), where, returned, expected)


def _must(true: Any, where: str, *found: Any) -> None:
    if not true:
        raise Difference(where, *found)
