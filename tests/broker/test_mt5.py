"""The MetaTrader 5 adapter, driven through a stand-in for the package that answers like the real one."""

import copy
import ctypes
import importlib
import inspect
import math
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import polars as pl
import pytest
from polars.testing import assert_frame_equal

from desk.broker import mt5
from desk.broker.base import BrokerError, NoClock
from desk.broker.mt5 import Mt5Broker
from desk.clock import SERVER_ZONES
from desk.config import BrokerSettings
from desk.data.schema import BAR_SCHEMA
from desk.domain import OrderRequest, Outcome, Position, Side
from tests.broker import fake_mt5
from tests.broker.fake_mt5 import CHOSEN, CONSTANTS, FakeMt5, ManualClock, TradeRequest
from tests.quant.market import random_market

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday, 10:00 in New York
SATURDAY = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
SUNDAY = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
#: Europe had already changed its clocks, America had not.
BETWEEN_THE_CLOCK_CHANGES = datetime(2026, 10, 27, 15, 0, tzinfo=UTC)

LOGIN, SERVER = CHOSEN.login, CHOSEN.server


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW)


@pytest.fixture
def api(clock: ManualClock) -> FakeMt5:
    return FakeMt5(clock)


def adapter(api: FakeMt5, **settings) -> Mt5Broker:
    return Mt5Broker(CHOSEN.model_copy(update=settings), api.clock, api)


def connected(api: FakeMt5, **settings) -> Mt5Broker:
    broker = adapter(api, **settings)
    broker.connect()
    return broker


#: Every question that can be asked, as a call that would succeed on a healthy connection.
QUESTIONS = {
    "terminal": lambda b: b.terminal(),
    "symbols": lambda b: b.symbols(),
    "spec": lambda b: b.spec("XAUUSD"),
    "loss": lambda b: b.loss("XAUUSD", Side.LONG, 0.01, 3600.0, 3590.0),
    "margin": lambda b: b.margin("XAUUSD", Side.LONG, 0.01, 3600.0),
    "account": lambda b: b.account(),
    "quote": lambda b: b.quote("XAUUSD"),
    "minutes": lambda b: b.minutes("XAUUSD", NOW - timedelta(hours=1), NOW),
    "positions": lambda b: b.positions(),
    "deals": lambda b: b.deals(NOW - timedelta(days=1), NOW),
}
NEED_THE_CLOCK = ("quote", "minutes", "positions", "deals")

#: What the desk reads from the package's answers, with a question that needs it. Not listed are switches,
#: which are off when they are missing, and the kind of the account, which is then not a demo account.
READ = {
    "terminal_info": ("terminal", "build ping_last"),
    "account_info": ("account", "login server margin_mode currency balance credit equity margin_free"),
    "symbols_get": ("symbols", "name"),
    "symbol_info": (
        "spec",
        "digits point trade_tick_size trade_tick_value_loss trade_contract_size volume_min volume_max"
        " volume_step trade_stops_level trade_freeze_level filling_mode trade_mode trade_exemode"
        " currency_profit currency_base path description bid ask",
    ),
    "symbol_info_tick": ("quote", "bid ask time_msc"),
    "positions_get": (
        "positions",
        "ticket identifier symbol type volume price_open sl tp time_msc magic comment profit",
    ),
    "history_deals_get": (
        "deals",
        "ticket order position_id symbol type entry reason volume price profit commission swap fee"
        " time_msc magic comment",
    ),
}
#: Ways in which one field of an answer can be useless.
HOLES = {
    "None": lambda row, field: copy.replace(row, **{field: None}),
    "nan": lambda row, field: copy.replace(row, **{field: math.nan}),
    "missing": lambda row, field: SimpleNamespace(**{k: v for k, v in row._asdict().items() if k != field}),
}


def damage(api: FakeMt5, monkeypatch, function: str, change) -> None:
    """From now on every row in the answers of this function is changed."""
    whole = getattr(api, function)

    def answer(*args):
        found = whole(*args)
        return change(found) if hasattr(found, "_asdict") else tuple(change(row) for row in found)

    monkeypatch.setattr(api, function, answer)


# -- the package itself -------------------------------------------------------------------------


#: The stand-in everywhere, and on Windows also the real thing.
PACKAGES = {"stand-in": FakeMt5(ManualClock(NOW))}
if sys.platform == "win32":
    PACKAGES["real"] = importlib.import_module("MetaTrader5")

    @pytest.mark.parametrize("name", [
        "AccountInfo", "OrderCheckResult", "OrderSendResult", "TerminalInfo", "Tick", "TradeDeal",
        "TradePosition", "TradeRequest",
    ])  # fmt: skip
    def test_the_answers_of_the_stand_in_have_the_fields_of_the_package(name):
        assert getattr(fake_mt5, name)._fields == getattr(PACKAGES["real"], name).__match_args__

    def test_what_the_stand_in_says_about_a_symbol_the_package_says_too():
        assert {*fake_mt5.SymbolInfo._fields} < {*PACKAGES["real"].SymbolInfo.__match_args__}


@pytest.mark.parametrize("package", PACKAGES.values(), ids=PACKAGES.keys())
def test_the_numbers_in_the_file_are_those_of_the_package(package):
    assert {name: getattr(package, name) for name in CONSTANTS} == CONSTANTS


#: What a function written in C is given: itself, the arguments, and the keywords or nothing.
IN_C = ctypes.PYFUNCTYPE(ctypes.py_object, ctypes.py_object, ctypes.py_object, ctypes.c_void_p)


class Definition(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p), ("function", IN_C), ("flags", ctypes.c_int), ("doc", ctypes.c_char_p),
    ]  # fmt: skip


def written_in_c(keywords: list[bool]):
    """A function that writes down whether it is called with keywords, and has no answer.

    One written in Python would not do: it cannot tell `f(x, **{})` from `f(x)`, but the package can.
    """
    definition = Definition(b"f", IN_C(lambda _, args, given: keywords.append(given is not None)), 3, None)
    make = ctypes.PYFUNCTYPE(ctypes.py_object, ctypes.c_void_p, ctypes.py_object, ctypes.py_object)
    function = make(("PyCFunction_NewEx", ctypes.pythonapi))(ctypes.addressof(definition), None, None)
    return function, definition  # which has to live as long as the function


#: Every function of the package that the desk calls once it is connected.
CALLED = [
    *READ, "symbol_select", "copy_rates_range", "order_calc_profit", "order_calc_margin", "order_check",
    "order_send",
]  # fmt: skip


def heard(broker: Mt5Broker, api: FakeMt5, monkeypatch, function: str, instead) -> set[int]:
    """The codes of the errors that the desk hears when one function is another one. It calls it itself."""
    assert broker.send(order()).outcome is Outcome.FILLED
    [position] = broker.positions()
    api.symbols["XAUUSD"]["select"] = function != "symbol_select"
    monkeypatch.setattr(api, function, instead)
    codes = set()
    for question in QUESTIONS.values():
        try:
            question(broker)
        except BrokerError as exc:
            codes.add(exc.code)
    answers = broker.check(order()), broker.send(order()), broker.send(closing(position))
    return codes | {answer.code for answer in answers if answer.outcome is not Outcome.FILLED}


@pytest.fixture(params=PACKAGES.values(), ids=PACKAGES.keys())
def package(request):
    """Without a terminal. Nobody may connect it here: on a server that would be the one of the desk."""
    assert request.param.terminal_info() is None
    assert request.param.last_error() == (-10004, "No IPC connection")
    return request.param


@pytest.mark.parametrize("function", CALLED)
def test_the_package_takes_every_question_from_the_desk(package, api, monkeypatch, function):
    """It reads what it is asked before it looks for the terminal, so this needs no account.

    The desk has to call it itself: an order that the package takes from a test it can still refuse
    from the desk, because of the way in which the call is written.
    """
    broker = connected(api)
    monkeypatch.setattr(api, "last_error", package.last_error)
    # only the list of symbols answers with something else when there is no terminal
    expected = {-5 if function == "symbols_get" else -10004}
    assert heard(broker, api, monkeypatch, function, getattr(package, function)) == expected


@pytest.mark.parametrize("function", CALLED)
def test_the_desk_gives_no_keywords_where_it_has_none(api, monkeypatch, function):
    """The package refuses an order beside keywords, also beside none at all: `order_check(order, **{})`."""
    keywords: list[bool] = []
    instead, _definition = written_in_c(keywords)
    heard(connected(api), api, monkeypatch, function, instead)
    assert keywords
    assert not any(keywords)


@pytest.mark.parametrize("function", ["order_send", "order_check"])
def test_the_package_refuses_an_order_beside_keywords(package, function):
    assert getattr(package, function)(RAW, volume=0.02) is None
    assert package.last_error() == (-2, "Unnamed arguments not allowed")


def test_the_adapter_uses_the_numbers_of_the_package():
    own = {n: v for n, v in vars(mt5).items() if n.isupper() and not n.startswith("_") and type(v) is int}
    # documented by MetaQuotes, but the package does not export them
    assert (own.pop("SYMBOL_FILLING_FOK"), own.pop("SYMBOL_FILLING_IOC")) == (1, 2)
    assert len(own) > 20
    assert own == {name: CONSTANTS[name] for name in own}


def test_the_package_is_not_needed_until_somebody_connects(monkeypatch, clock):
    monkeypatch.setitem(sys.modules, "MetaTrader5", None)  # as on Linux: importing it fails
    broker = Mt5Broker(BrokerSettings(), clock)
    with pytest.raises(BrokerError, match=r"wczytac pakietu MetaTrader5.*Windows"):
        broker.connect()


def test_connecting_uses_the_installed_package(monkeypatch, api, clock):
    monkeypatch.setitem(sys.modules, "MetaTrader5", api)
    broker = Mt5Broker(BrokerSettings(), clock)
    broker.connect()
    assert broker.account().login == LOGIN


# -- connecting ---------------------------------------------------------------------------------


def test_the_terminal_is_started_by_its_path_and_a_password_is_never_passed(api):
    connected(api, terminal="D:/Demo/terminal64.exe", login=LOGIN, server=SERVER)
    assert api.initialized_with == {"path": "D:/Demo/terminal64.exe", "timeout": 60_000}


@pytest.mark.parametrize(
    ("code", "hint"),
    [
        (-10005, "zaloguj sie recznie w terminalu i zapisz haslo"),
        (-10004, "terminal nie odpowiada"),
        (-10003, "nie udalo sie uruchomic terminala"),
        (-1, "terminal nie odpowiada"),
        (-8, "wylaczony w opcjach terminala"),
        (-6, "terminal odmowil dostepu"),
        (-5, "zaktualizuj"),
    ],
)
def test_a_failed_start_says_what_the_owner_has_to_do(api, code, hint):
    api.start_error = code
    broker = adapter(api)
    with pytest.raises(BrokerError, match=hint) as caught:
        broker.connect()
    assert caught.value.code == code
    assert str(code) in str(caught.value)
    with pytest.raises(BrokerError, match=hint):  # and it stays the answer to every later question
        broker.account()


@pytest.mark.parametrize("code", [v for k, v in CONSTANTS.items() if k.startswith("RES_")])
def test_every_error_of_the_package_is_explained(api, code):
    broker = connected(api)
    api.broken["symbols_get"] = code
    with pytest.raises(BrokerError) as caught:
        broker.symbols()
    assert caught.value.code == code
    assert "nieznany" not in str(caught.value)


def test_an_exception_of_the_package_is_a_broker_error_too(api, monkeypatch):
    def broken(**_: object) -> bool:
        raise SystemError("initialize returned a result with an exception set")

    monkeypatch.setattr(api, "initialize", broken)
    with pytest.raises(BrokerError, match="SystemError"):
        adapter(api).connect()


@pytest.mark.parametrize("name", QUESTIONS)
def test_nothing_is_answered_without_a_connection(api, name):
    broker = adapter(api)
    with pytest.raises(BrokerError, match="brak polaczenia"):
        QUESTIONS[name](broker)
    broker.connect()
    QUESTIONS[name](broker)
    broker.close()
    with pytest.raises(BrokerError, match="brak polaczenia"):
        QUESTIONS[name](broker)


@pytest.mark.parametrize("name", QUESTIONS)
def test_a_terminal_that_has_disappeared_gives_errors_until_the_next_connect(api, name):
    broker = connected(api)
    api.kill()
    for _ in range(2):  # the package holds on to the broken pipe
        with pytest.raises(BrokerError):
            QUESTIONS[name](broker)
    broker.connect()
    QUESTIONS[name](broker)


@pytest.mark.parametrize("hole", HOLES.values(), ids=HOLES.keys())
@pytest.mark.parametrize("function", READ)
def test_an_answer_with_a_hole_is_an_error_that_names_it(api, monkeypatch, function, hole):
    """The trader takes every other exception for a mistake in the program and closes all positions."""
    broker = connected(api)
    broker.send(order())
    question, fields = READ[function]
    for field in fields.split():
        with monkeypatch.context() as patch:
            damage(api, patch, function, lambda row, field=field: hole(row, field))
            with pytest.raises(BrokerError, match=field):
                QUESTIONS[question](broker)


def test_closing_never_fails(api, monkeypatch):
    adapter(api).close()  # never connected
    broker = connected(api)

    def broken() -> bool:
        raise OSError("pipe")

    monkeypatch.setattr(api, "shutdown", broken)
    broker.close()
    assert broker.zone is None


# -- the right account --------------------------------------------------------------------------


def test_the_pinned_account_is_accepted(api):
    assert connected(api, login=LOGIN, server=SERVER).account().login == LOGIN


@pytest.mark.parametrize(
    ("login", "server", "said"),
    [
        (5_012_399, SERVER, r"\*\*\*45"),
        (LOGIN, "Broker-Demo2", "Broker-Demo"),
        (LOGIN, "", "Broker-Demo"),
    ],
)
def test_another_account_or_server_than_the_pinned_one_is_refused(api, login, server, said):
    broker = adapter(api, login=login, server=server)
    with pytest.raises(BrokerError, match=said) as caught:
        broker.connect()
    assert str(login) not in str(caught.value)  # account numbers are only shown masked
    assert str(LOGIN) not in str(caught.value)
    with pytest.raises(BrokerError, match=said):
        broker.positions()
    assert api.terminal_info() is None  # the package was shut down


def test_a_terminal_without_an_account_is_not_a_demo_account(api):
    """An answer full of zeros reads like one, because zero is the number of the demo mode."""
    filled = dict(api.account)
    api.account |= {"login": 0, "server": "", "currency": "", "balance": 0.0}
    broker = adapter(api, login=0, server="")
    with pytest.raises(BrokerError, match="nikt nie jest zalogowany"):
        broker.connect()
    api.account = filled
    broker.connect()  # the empty account has not become the one of this desk
    assert broker.account().login == LOGIN


def test_an_account_changed_in_the_terminal_later_is_noticed_everywhere(api):
    broker = connected(api, login=0, server="")  # not pinned: the account found at the start is the one
    api.account["login"] = 5_019_967
    for name in ("account", "positions", "deals"):
        with pytest.raises(BrokerError, match=r"\*\*\*67.*\*\*\*45"):
            QUESTIONS[name](broker)


def test_connecting_again_does_not_change_the_account(api):
    """The terminal updates and restarts itself, and it may come back logged in to another account."""
    broker = connected(api, login=0, server="")
    api.account["login"] = 5_019_967
    with pytest.raises(BrokerError, match=r"\*\*\*67.*\*\*\*45"):
        broker.connect()
    api.account["login"] = LOGIN
    broker.connect()
    assert broker.positions() == []


@pytest.mark.parametrize(
    ("trade_mode", "is_demo"),
    [
        (CONSTANTS["ACCOUNT_TRADE_MODE_DEMO"], True),
        (CONSTANTS["ACCOUNT_TRADE_MODE_CONTEST"], False),
        (CONSTANTS["ACCOUNT_TRADE_MODE_REAL"], False),
        (None, False),
        (False, False),  # equal to zero, yet not the answer of the package
        (0.0, False),
        ("0", False),
    ],
)
def test_only_an_explicit_demo_account_counts_as_demo(api, trade_mode, is_demo):
    api.account["trade_mode"] = trade_mode
    assert connected(api).account().is_demo is is_demo


def test_an_account_that_does_not_say_what_it_is_is_not_a_demo_account(api, monkeypatch):
    broker = connected(api)
    fields = {k: v for k, v in api.account_info()._asdict().items() if k != "trade_mode"}
    monkeypatch.setattr(api, "account_info", lambda: SimpleNamespace(**fields))
    assert broker.account().is_demo is False


def test_the_account_is_reported_in_the_words_of_the_desk(api):
    api.account |= {"balance": 1234.5, "currency": "EUR"}
    account = connected(api).account()
    assert (account.server, account.currency) == (SERVER, "EUR")
    assert (account.balance, account.equity, account.margin_free) == (1234.5, 1234.5, 1234.5)
    assert account.trade_allowed is True


def test_a_bonus_of_the_broker_is_no_capital(api):
    """MetaTrader counts it in the equity and in the free margin, but no loss may live on it."""
    api.account["credit"] = 30.0
    broker = connected(api)
    assert (api.account_info().equity, api.account_info().margin_free) == (1030.0, 1030.0)
    account = broker.account()
    assert (account.balance, account.equity, account.margin_free) == (1000.0, 1000.0, 1000.0)


@pytest.mark.parametrize("switch", ["trade_allowed", "trade_expert"])
def test_an_account_on_which_programs_may_not_trade_is_reported_so(api, switch):
    api.account[switch] = False
    assert connected(api).account().trade_allowed is False


@pytest.mark.parametrize(
    ("mode", "hedging"), [("RETAIL_NETTING", False), ("EXCHANGE", False), ("RETAIL_HEDGING", True)]
)
def test_the_way_of_counting_positions_is_known(api, mode, hedging):
    api.account["margin_mode"] = CONSTANTS[f"ACCOUNT_MARGIN_MODE_{mode}"]
    broker = connected(api)
    assert broker.hedging is hedging
    assert broker.account().hedging is hedging


@pytest.mark.parametrize(("field", "value"), [("margin_mode", 7), ("margin_mode", None), ("balance", None)])
def test_an_account_that_makes_no_sense_is_an_error(api, monkeypatch, field, value):
    broken = api.account_info
    monkeypatch.setattr(
        api, "account_info", lambda: (info := broken()) and copy.replace(info, **{field: value})
    )
    with pytest.raises(BrokerError, match=field):
        connected(api)


@pytest.mark.parametrize(
    ("changes", "allowed"),
    [
        ({}, True),
        ({"trade_allowed": False}, False),
        ({"tradeapi_disabled": True}, False),
        ({"tradeapi_disabled": None}, False),
    ],
)
def test_trading_needs_the_button_in_the_terminal_and_the_python_switch(api, changes, allowed):
    api.terminal |= changes
    terminal = connected(api).terminal()
    assert terminal.trade_allowed is allowed
    assert (terminal.connected, terminal.build, terminal.ping_ms) == (True, 6410, 23.456)


@pytest.mark.parametrize("hole", HOLES.values(), ids=HOLES.keys())
def test_a_switch_that_is_not_shown_is_off(api, monkeypatch, hole):
    broker = connected(api)
    for field in ("connected", "trade_allowed", "tradeapi_disabled"):
        with monkeypatch.context() as patch:
            damage(api, patch, "terminal_info", lambda row, field=field: hole(row, field))
            terminal = broker.terminal()
            assert terminal.connected is (field != "connected")
            assert terminal.trade_allowed is (field == "connected")
    for field in ("trade_allowed", "trade_expert"):
        with monkeypatch.context() as patch:
            damage(api, patch, "account_info", lambda row, field=field: hole(row, field))
            assert broker.account().trade_allowed is False
    damage(api, monkeypatch, "symbol_info", lambda row: hole(row, "select"))
    broker.spec("XAUUSD")  # selected once more, which does no harm


def test_a_lost_link_between_terminal_and_broker_is_visible(api):
    broker = connected(api)
    api.disconnect()
    assert broker.terminal().connected is False


# -- the server's clock -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("zone", "ahead"),
    [
        ("NY+7", timedelta(hours=3)),  # follows New York, which was still on summer time
        ("Europe/Athens", timedelta(hours=2)),
    ],
)
def test_both_daylight_saving_conventions_are_told_apart_and_undone(zone, ahead):
    api = FakeMt5(ManualClock(BETWEEN_THE_CLOCK_CHANGES), zone=SERVER_ZONES[zone])
    broker = connected(api)
    now = api.clock.now()
    assert broker.zone == SERVER_ZONES[zone]
    raw = datetime.fromtimestamp(api.symbol_info_tick("XAUUSD").time, UTC)
    assert raw == now + ahead  # what a naive reader would take for UTC
    assert broker.quote("XAUUSD").time == now


@pytest.mark.parametrize("zone", ["NY+7", "Europe/Athens"])
def test_times_of_both_seasons_are_right_whatever_the_season_is_now(zone):
    api = FakeMt5(ManualClock(NOW), zone=SERVER_ZONES[zone])
    summer = datetime(2026, 7, 14, 12, 0, tzinfo=UTC)
    bars = connected(api).minutes("XAUUSD", summer, summer + timedelta(minutes=3))
    assert bars["t"].to_list() == [summer + timedelta(minutes=k) for k in range(3)]


def test_an_unknown_server_clock_stops_everything_that_has_a_time(api):
    api.first_bar = NOW - timedelta(days=8)  # since then New York and Athens have kept in step
    broker = adapter(api)
    with pytest.raises(BrokerError, match="strefy czasowej serwera"):
        broker.connect()
    assert broker.zone is None
    for name, question in QUESTIONS.items():
        if name in NEED_THE_CLOCK:
            with pytest.raises(BrokerError, match="strefy czasowej serwera"):
                question(broker)
        else:
            question(broker)  # the doctor can still look at the rest


def test_a_live_quote_that_contradicts_the_history_stops_the_desk(api):
    api.skew = timedelta(hours=1)  # the broker has changed its clock, the old bars do not show it
    with pytest.raises(BrokerError, match="NY\\+7") as caught:
        connected(api)
    assert "3:00:00" in str(caught.value)
    assert "2:00:00" in str(caught.value)
    assert "zegar komputera" in str(caught.value)  # the other possible cause


def test_a_wrong_clock_of_this_computer_is_found_at_the_start(api, clock):
    api.skew = timedelta(minutes=-5)  # the same as a computer that is five minutes ahead
    with pytest.raises(BrokerError, match="nieaktualne notowanie"):
        connected(api)


def test_a_quote_that_stands_still_proves_nothing_about_the_clock(api, clock):
    api.freeze()
    clock.advance(hours=1)
    broker = connected(api)
    assert broker.quote("XAUUSD").age(clock.now()) > timedelta(hours=1)


def catch_up(api: FakeMt5) -> None:
    """A terminal that was just started shows one and the same quote of yesterday for the first seconds."""
    whole, begun, yesterday = api.symbol_info_tick, api.clock.now(), {}

    def tick(symbol):
        found = whole(symbol)
        if api.clock.now() - begun >= timedelta(seconds=3):
            return found
        return copy.replace(found, time_msc=yesterday.setdefault(symbol, found.time_msc - 86_400_000))

    api.symbol_info_tick = tick


def test_an_old_quote_replaced_by_a_less_old_one_is_not_a_live_one(clock):
    clock.time = SATURDAY
    api = FakeMt5(clock)
    catch_up(api)
    assert connected(api).zone == SERVER_ZONES["NY+7"]


def test_a_live_quote_is_recognised_also_after_old_ones(api):
    catch_up(api)
    api.skew = timedelta(hours=1)
    with pytest.raises(BrokerError, match="UTC o 3:00:00"):
        connected(api)


def test_the_desk_can_start_at_the_weekend(clock):
    clock.time = SATURDAY
    broker = connected(FakeMt5(clock))
    assert broker.quote("XAUUSD").time == datetime(2026, 11, 13, 21, 59, 59, tzinfo=UTC)


def test_a_quote_from_the_future_is_refused(api, clock):
    broker = connected(api)
    clock.advance(minutes=-10)  # someone set the clock of the computer back
    api.skew = timedelta(minutes=10)
    with pytest.raises(BrokerError, match="z przyszlosci"):
        broker.quote("XAUUSD")


def test_the_clock_is_read_from_the_next_gold_symbol_when_the_first_is_too_young(api, monkeypatch):
    api.add("GOLD", 3600.0)  # shorter name, so it is asked first
    whole, asked = api.copy_rates_range, []

    def young_gold(symbol, *rest):
        asked.append(symbol)
        bars = whole(symbol, *rest)
        return bars[-100:] if symbol == "GOLD" else bars

    monkeypatch.setattr(api, "copy_rates_range", young_gold)
    assert connected(api).zone == SERVER_ZONES["NY+7"]
    assert (asked[0], asked[-1]) == ("GOLD", "XAUUSD")


def test_a_dead_gold_symbol_does_not_keep_the_desk_from_starting(api):
    api.add("GOLD", 0.0, spread=0, trade_mode=CONSTANTS["SYMBOL_TRADE_MODE_DISABLED"])
    assert connected(api).zone == SERVER_ZONES["NY+7"]


def test_the_reason_for_every_gold_symbol_is_told_when_none_shows_the_clock(api):
    api.add("GOLD", 0.0, spread=0)
    api.first_bar = NOW - timedelta(days=8)
    with pytest.raises(BrokerError, match=r"GOLD: brak poprawnego notowania.*; XAUUSD: .*strefy"):
        connected(api)


def test_a_broker_without_recognised_gold_needs_its_name_from_the_owner(api):
    del api.symbols["XAUUSD"]
    api.add("XAU/USD", 3600.0)
    with pytest.raises(BrokerError, match=r"\[symbols\]"):
        connected(api)
    broker = Mt5Broker(BrokerSettings(), api.clock, api, gold="XAU/USD")
    broker.connect()
    assert broker.zone == SERVER_ZONES["NY+7"]


def test_a_history_that_is_still_being_downloaded_is_waited_for(api):
    api.downloads.extend([0, 100, 900])
    assert connected(api).zone == SERVER_ZONES["NY+7"]


def test_a_download_that_does_not_end_is_an_error_and_not_a_short_history(api, clock):
    broker = connected(api)
    api.downloads.extend(range(1, 1000))
    with pytest.raises(BrokerError, match="wciaz pobiera"):
        broker.minutes("XAUUSD", NOW - timedelta(days=20), NOW)


# -- quotes -------------------------------------------------------------------------------------


def test_a_quote_has_both_prices_and_the_moment_it_was_made(api, clock):
    broker = connected(api)
    clock.time = NOW + timedelta(milliseconds=30_125)
    api.price("XAUUSD", 3601.25)
    quote = broker.quote("XAUUSD")
    assert (quote.symbol, quote.bid, quote.ask) == ("XAUUSD", 3601.25, 3601.43)
    assert quote.time == NOW + timedelta(milliseconds=30_125)


@pytest.mark.parametrize(
    "never",
    [
        int(datetime(2026, 3, 8, 9, 30, tzinfo=UTC).timestamp()) * 1000,  # 9:00 became 10:00
        1,  # before 1970 in UTC, which Windows cannot convert
        9_000_000_000_000_000,  # more than polars can convert
    ],
)
@pytest.mark.parametrize("function", ["symbol_info_tick", "positions_get", "history_deals_get"])
def test_a_time_that_never_was_is_an_error(api, monkeypatch, function, never):
    broker = connected(api)
    broker.send(order())
    damage(api, monkeypatch, function, lambda row: copy.replace(row, time_msc=never))
    with pytest.raises(BrokerError, match="nigdy nie pokazuje"):
        QUESTIONS[READ[function][0]](broker)


def test_an_old_quote_is_returned_with_its_old_time(api, clock):
    broker = connected(api)
    api.freeze()
    made = clock.now()
    clock.advance(minutes=7)
    assert broker.quote("XAUUSD").time == made


@pytest.mark.parametrize(
    "broken",
    [
        {"bid": 0.0},
        {"bid": -1.0},
        {"bid": 3600.5},  # above the ask
        {"bid": float("nan")},
        {"ask": float("inf")},
        {"time_msc": 0},
    ],
)
def test_a_quote_that_makes_no_sense_is_an_error(api, monkeypatch, broken):
    broker = connected(api)
    tick = api.symbol_info_tick
    monkeypatch.setattr(api, "symbol_info_tick", lambda symbol: copy.replace(tick(symbol), **broken))
    with pytest.raises(BrokerError, match="XAUUSD: brak poprawnego notowania"):
        broker.quote("XAUUSD")


@pytest.mark.parametrize("name", ["quote", "spec", "minutes", "loss", "margin"])
def test_a_symbol_the_broker_does_not_have_is_named_in_the_error(api, name):
    broker = connected(api)
    del api.symbols["XAUUSD"]
    with pytest.raises(BrokerError, match="XAUUSD: broker tego nie ma"):
        QUESTIONS[name](broker)


@pytest.mark.parametrize("name", ["quote", "spec", "minutes", "loss", "margin"])
def test_a_symbol_outside_the_market_watch_is_added_and_its_first_quote_awaited(api, name):
    broker = connected(api)
    api.quote_delay = 2.0
    api.symbol_select("XAUUSD", False)
    QUESTIONS[name](broker)
    assert api.symbols["XAUUSD"]["select"] is True


@pytest.mark.parametrize("name", ["quote", "spec"])
def test_the_first_quote_is_awaited_also_when_another_program_has_just_added_the_symbol(api, name):
    """Trader and collector start together and want the same symbols."""
    broker = connected(api)
    api.quote_delay = 2.0
    api.symbol_select("XAUUSD", False)
    api.symbol_select("XAUUSD", True)
    QUESTIONS[name](broker)


def test_a_symbol_that_never_gets_a_quote_holds_up_the_desk_only_once(api, clock):
    api.add("US500", 0.0, spread=0)
    broker = connected(api)
    begun, waited = clock.now(), []
    for _ in range(3):
        with pytest.raises(BrokerError, match="brak poprawnego notowania"):
            broker.quote("US500")
        waited.append(clock.now() - begun)
    assert timedelta(0) < waited[0] == waited[1] == waited[2] < timedelta(seconds=10)
    broker.connect()  # perhaps the terminal has been started again and knows more
    api.quote_delay = 2.0
    api.symbol_select("US500", False)
    api.price("US500", 6900.0)
    assert broker.quote("US500").bid == 6900.0


# -- minute bars --------------------------------------------------------------------------------


@pytest.mark.parametrize("zone", ["NY+7", "Europe/Athens"])
@pytest.mark.parametrize("change", [datetime(2026, 3, 8, tzinfo=UTC), datetime(2026, 10, 25, tzinfo=UTC)])
def test_bars_keep_their_utc_times_across_clock_changes(clock, zone, change):
    """One week around a change in America and one around a change in Europe, for both kinds of servers."""
    truth = random_market(days=14, start=change - timedelta(days=7))
    api = FakeMt5(clock, zone=SERVER_ZONES[zone])
    broker = connected(api)
    api.history("XAUUSD", truth)
    start, end = change - timedelta(days=4), change + timedelta(days=5)
    bars = broker.minutes("XAUUSD", start, end)
    expected = truth.filter(pl.col("t") >= start, pl.col("t") < end)
    assert bars.schema == pl.Schema(BAR_SCHEMA)
    assert bars["t"].to_list() == expected["t"].to_list()
    assert_frame_equal(bars, expected)


def test_the_end_of_the_period_is_left_out_and_the_start_is_not(api):
    broker = connected(api)
    start = NOW - timedelta(minutes=5)
    bars = broker.minutes("XAUUSD", start, NOW)
    assert bars["t"].to_list() == [start + timedelta(minutes=k) for k in range(5)]
    assert broker.minutes("XAUUSD", NOW, NOW).height == 0
    assert broker.minutes("XAUUSD", NOW, start).schema == pl.Schema(BAR_SCHEMA)


def test_the_unfinished_minute_is_delivered_as_the_terminal_shows_it(api, clock):
    broker = connected(api)
    clock.time = NOW + timedelta(seconds=40)
    assert broker.minutes("XAUUSD", NOW, clock.now())["t"].to_list() == [NOW]


def test_a_long_period_is_asked_for_in_pieces_of_thirty_days_at_most(api, monkeypatch):
    broker = connected(api)
    asked, whole = [], api.copy_rates_range

    def listen(symbol, timeframe, since, until):
        asked.append((since, until))
        return whole(symbol, timeframe, since, until)

    monkeypatch.setattr(api, "copy_rates_range", listen)
    start = NOW - timedelta(days=200)
    bars = broker.minutes("XAUUSD", start, NOW)
    assert max(until - since for since, until in asked) <= 30 * 86400
    assert bars["t"].is_sorted()
    assert bars["t"].is_unique().all()
    assert bars["t"][0] < start + timedelta(minutes=1)
    assert bars["t"][-1] == NOW - timedelta(minutes=1)
    assert bars.height == pytest.approx(200 * 5 / 7 * 23 * 60, rel=0.02)


def test_what_the_terminal_has_is_handed_over_without_waiting(api, clock):
    """The desk asks for the last minutes of every market all day long."""
    broker = connected(api)
    begun = clock.now()
    broker.minutes("XAUUSD", NOW - timedelta(minutes=5), NOW)
    broker.minutes("XAUUSD", NOW - timedelta(days=60), NOW)
    broker.minutes("XAUUSD", SUNDAY, SUNDAY + timedelta(hours=3))  # nothing, and nothing to wait for
    broker.minutes("XAUUSD", SUNDAY - timedelta(days=1), NOW)  # the first bar comes late, after a weekend
    assert clock.now() == begun


@pytest.mark.parametrize("code", [1, -4])
def test_no_history_is_an_empty_answer(api, code):
    broker = connected(api)
    api.broken["copy_rates_range"] = code
    bars = broker.minutes("XAUUSD", NOW - timedelta(days=60), NOW)
    assert bars.schema == pl.Schema(BAR_SCHEMA)
    assert bars.is_empty()


@pytest.mark.parametrize("code", [-1, -2, -10000, -10001, -10002, -10004])
def test_any_other_failure_of_the_history_is_an_error(api, code):
    broker = connected(api)
    api.broken["copy_rates_range"] = code
    with pytest.raises(BrokerError) as caught:
        broker.minutes("XAUUSD", NOW - timedelta(hours=1), NOW)
    assert caught.value.code == code


def test_a_history_that_is_still_arriving_is_asked_for_until_it_is_whole(api):
    broker = connected(api)
    start = NOW - timedelta(days=27)
    whole = broker.minutes("XAUUSD", start, NOW)
    api.downloads.extend([0, 0, 5000, 5000, 9000])
    assert_frame_equal(broker.minutes("XAUUSD", start, NOW), whole)


def test_bars_older_than_the_broker_has_do_not_hold_up_the_rest(api):
    broker = connected(api)
    api.first_bar = NOW - timedelta(days=50)
    bars = broker.minutes("XAUUSD", NOW - timedelta(days=100), NOW)
    assert bars["t"][0] >= api.first_bar
    assert bars["t"][-1] == NOW - timedelta(minutes=1)


@pytest.mark.parametrize(
    "broken",
    [
        {"bl": 0.0},
        {"bo": 0.0},
        {"bc": 1e9},
        {"bh": 1.0},
        {"bl": 1e9},
        {"bh": math.inf},
        {"bo": math.nan},
        {"bc": math.nan},
        {"bh": math.nan},
        {"bl": math.nan},
        {"sp": -0.3},
    ],
    ids=str,
)
def test_a_bar_with_impossible_prices_is_left_out_like_a_silent_minute(api, broken):
    """The lab judged the strategies on bars whose four prices agree with each other."""
    broker = connected(api)
    frame = random_market(days=2, start=NOW - timedelta(days=1))
    [(column, value)] = broken.items()
    bad = pl.when(pl.int_range(pl.len()) == 10).then(value).otherwise(column).alias(column)
    api.history("XAUUSD", frame.with_columns(bad))
    bars = broker.minutes("XAUUSD", frame["t"][0], frame["t"][20])
    assert bars["t"].to_list() == [t for i, t in enumerate(frame["t"][:20]) if i != 10]


@pytest.mark.parametrize("point", [0.0, None])
def test_bars_whose_spread_nobody_can_calculate_are_not_handed_out(api, point):
    """They would promise trades without costs."""
    broker = connected(api)
    api.symbols["XAUUSD"]["point"] = point
    with pytest.raises(BrokerError, match="point"):
        broker.minutes("XAUUSD", NOW - timedelta(hours=1), NOW)


def test_a_bar_at_a_time_that_never_was_does_not_block_the_history(clock):
    """Some brokers test their feed on Sundays, also in the hour that the clock change leaves out."""
    api = FakeMt5(clock, zone=SERVER_ZONES["Europe/Athens"])
    broker = connected(api)
    whole = api.copy_rates_range

    def with_a_sunday_bar(*args):
        bars = whole(*args)
        extra = bars[:1].copy()
        extra["time"] = int(datetime(2026, 3, 29, 3, 30, tzinfo=UTC).timestamp())  # 3:00 became 4:00
        return np.sort(np.concatenate([bars, extra]), order="time")

    start, end = datetime(2026, 3, 27, 12, tzinfo=UTC), datetime(2026, 3, 30, 12, tzinfo=UTC)
    expected = broker.minutes("XAUUSD", start, end)
    api.copy_rates_range = with_a_sunday_bar
    assert_frame_equal(broker.minutes("XAUUSD", start, end), expected)


def test_a_weekend_has_no_bars(clock):
    clock.time = SATURDAY
    broker = connected(FakeMt5(clock))
    assert broker.minutes("XAUUSD", SATURDAY - timedelta(hours=3), SATURDAY).is_empty()


def test_a_question_within_the_hour_that_happens_twice_covers_all_of_it(clock, monkeypatch):
    """On 1 November 2026 the server shows 8:45, and half an hour later 8:15."""
    clock.time = datetime(2026, 11, 1, 6, 15, tzinfo=UTC)
    api = FakeMt5(clock)
    broker, asked = connected(api), []
    monkeypatch.setattr(api, "history_deals_get", lambda *period: asked.append(period) or ())
    assert broker.deals(clock.now() - timedelta(minutes=30), clock.now()) == []
    [(since, until)] = asked
    assert since <= datetime(2026, 11, 1, 8, 15, tzinfo=UTC).timestamp()
    assert until >= datetime(2026, 11, 1, 8, 45, tzinfo=UTC).timestamp()


def test_a_deal_does_not_vanish_when_the_clock_of_the_server_is_set_back(clock):
    """Made at 8:45 on the server, asked for at 8:15."""
    clock.time = datetime(2026, 11, 1, 5, 45, tzinfo=UTC)
    api = FakeMt5(clock)
    broker = connected(api)
    made = clock.now()
    api.freeze()
    api.price("XAUUSD", 3600.0)  # a quote of this moment, although it is a Sunday ...
    api.script(retcode=10009)  # ... on which the stand-in would refuse
    assert broker.send(order()).outcome is Outcome.FILLED
    clock.time = datetime(2026, 11, 1, 6, 15, tzinfo=UTC)
    [deal] = broker.deals(made, clock.now())
    assert (deal.time, broker.positions()[0].time_open) == (made, made)


def test_times_without_a_zone_are_not_guessed(api):
    broker = connected(api)
    naive = NOW.replace(tzinfo=None)
    with pytest.raises(ValueError, match="bez strefy"):
        broker.minutes("XAUUSD", naive - timedelta(hours=1), naive)
    with pytest.raises(ValueError, match="bez strefy"):
        broker.deals(naive - timedelta(hours=1), naive)


# -- contract terms -----------------------------------------------------------------------------


def test_contract_terms_are_taken_over_as_the_broker_reports_them(api):
    api.symbols["XAUUSD"] |= {"trade_stops_level": 20, "trade_freeze_level": 5}
    spec = connected(api).spec("XAUUSD")
    assert (spec.name, spec.digits, spec.point, spec.tick_size) == ("XAUUSD", 2, 0.01, 0.01)
    assert (spec.contract_size, spec.volume_min, spec.volume_max, spec.volume_step) == (100, 0.01, 100, 0.01)
    assert (spec.stops_level_points, spec.freeze_level_points) == (20, 5)
    assert (spec.filling_flags, spec.trade_mode, spec.execution_mode) == (3, 4, 2)
    assert (spec.currency_profit, spec.currency_base) == ("USD", "XAU")
    assert spec.path == "Demo\\XAUUSD"
    assert spec.loss_per_lot(1.0) == pytest.approx(100.0)


@pytest.mark.parametrize(
    "field",
    [
        "trade_contract_size",
        "volume_min",
        "volume_max",
        "volume_step",
        "trade_tick_size",
        "trade_tick_value_loss",
        "point",
    ],
)
@pytest.mark.parametrize("value", [0.0, None, float("nan"), -1.0, 5e-324])
def test_a_missing_or_zero_term_is_an_error_that_names_it(api, field, value):
    broker = connected(api)
    api.symbols["XAUUSD"][field] = value
    with pytest.raises(BrokerError, match=field):
        broker.spec("XAUUSD")


def test_a_tick_value_ten_times_too_small_is_replaced_by_the_calculated_one(api):
    """Taken at its word it would make every position ten times too large."""
    api.symbols["XAUUSD"]["trade_tick_value_loss"] = 0.1
    broker = connected(api)
    spec = broker.spec("XAUUSD")
    assert spec.tick_value_loss == pytest.approx(1.0)
    assert spec.volume_for(30.0, 10.0) == 0.03
    assert spec.loss_per_lot(10.0) == pytest.approx(broker.loss("XAUUSD", Side.LONG, 1.0, 3600.0, 3590.0))


@pytest.mark.parametrize(("reported", "used"), [(0.96, 0.96), (1.04, 1.04), (0.94, 1.0), (1.06, 1.0)])
def test_a_tick_value_within_five_percent_is_believed(api, reported, used):
    api.symbols["XAUUSD"]["trade_tick_value_loss"] = reported
    assert connected(api).spec("XAUUSD").tick_value_loss == pytest.approx(used)


def test_the_rounding_of_the_calculator_does_not_spoil_small_contracts(api):
    api.add("XAUUSD.m", 3600.0, contract=1.0, profit="EUR")  # one tick of one lot is 1.1 cents
    api.symbols["XAUUSD.m"]["trade_tick_value_loss"] = 0.5
    assert connected(api).spec("XAUUSD.m").tick_value_loss == pytest.approx(0.011, rel=1e-3)


def test_terms_that_cannot_be_verified_are_not_handed_out(api):
    broker = connected(api)
    api.broken["order_calc_profit"] = -1
    with pytest.raises(BrokerError, match="kalkulator XAUUSD"):
        broker.spec("XAUUSD")


def test_the_loss_of_a_stop_is_positive_on_both_sides(api):
    broker = connected(api)
    assert broker.loss("XAUUSD", Side.LONG, 0.02, 3600.0, 3590.0) == 20.0
    assert broker.loss("XAUUSD", Side.SHORT, 0.02, 3600.0, 3610.0) == 20.0


@pytest.mark.parametrize(("side", "stop"), [(Side.LONG, 3610.0), (Side.SHORT, 3590.0), (Side.LONG, 3600.0)])
def test_a_stop_that_does_not_lose_is_an_error(api, side, stop):
    broker = connected(api)
    with pytest.raises(BrokerError, match="nie przynosi straty"):
        broker.loss("XAUUSD", side, 0.01, 3600.0, stop)


@pytest.mark.parametrize("answer", [float("nan"), float("inf"), float("-inf")])
def test_a_calculator_that_answers_nonsense_is_not_believed(api, monkeypatch, answer):
    broker = connected(api)
    monkeypatch.setattr(api, "order_calc_profit", lambda *_: answer)
    monkeypatch.setattr(api, "order_calc_margin", lambda *_: answer)
    for name in ("loss", "margin", "spec"):
        with pytest.raises(BrokerError, match="kalkulator XAUUSD"):
            QUESTIONS[name](broker)


def test_the_margin_is_that_of_the_calculator(api):
    """A twentieth of what an ounce costs."""
    assert connected(api).margin("XAUUSD", Side.LONG, 0.01, 3600.0) == 180.0


def test_every_symbol_is_listed_whether_or_not_it_is_shown(api):
    api.add("US500", 6900.0, select=False)
    assert list(connected(api).symbols()) == ["XAUUSD", "EURUSD", "US500"]


# -- orders -------------------------------------------------------------------------------------


def order(**changes) -> OrderRequest:
    """Buy two hundredths of a lot of gold, unless told otherwise."""
    fields = {
        "intent_id": "t000123",
        "symbol": "XAUUSD",
        "side": Side.LONG,
        "volume": 0.02,
        "sl": 3590.0,
        "tp": 3620.0,
        "max_deviation_points": 30,
        "magic": 26_122_200,
        "price": 3600.18,
        "expires": NOW + timedelta(days=30),
    }
    return OrderRequest(**fields | changes)


def closing(position: Position, **changes) -> OrderRequest:
    fields = {
        "intent_id": "t000123",
        "side": position.side.opposite,
        "volume": position.volume,
        "sl": 0.0,
        "tp": 0.0,
        "close_ticket": position.ticket,
    }
    return order(**fields | changes)


def raw_orders(api: FakeMt5, monkeypatch) -> list[dict]:
    """What the package really receives, before it drops the keys that it does not know."""
    seen, whole = [], api.order_send

    def listen(request):
        seen.append(request)
        return whole(request)

    monkeypatch.setattr(api, "order_send", listen)
    return seen


def test_an_order_is_one_request_that_carries_its_stop_and_target(api, monkeypatch):
    broker = connected(api)
    seen = raw_orders(api, monkeypatch)
    result = broker.send(order())
    assert (result.outcome, result.code) == (Outcome.FILLED, 10009)
    assert (result.price, result.volume) == (3600.18, 0.02)
    assert seen == [
        {
            "action": 1,
            "symbol": "XAUUSD",
            "type": 0,
            "volume": 0.02,
            "price": 3600.18,
            "sl": 3590.0,
            "tp": 3620.0,
            "deviation": 30,
            "magic": 26_122_200,
            "comment": "t000123",
            "type_time": 0,
            "type_filling": 0,
        }
    ]
    [position] = broker.positions()
    assert (position.sl, position.tp, position.ticket) == (3590.0, 3620.0, result.order)
    [deal] = broker.deals(NOW, api.clock.now() + timedelta(seconds=1))
    assert (deal.order, deal.ticket) == (result.order, result.deal)


def test_a_sale_is_made_at_the_bid(api):
    broker = connected(api)
    result = broker.send(order(side=Side.SHORT, sl=3610.0, tp=3580.0))
    assert (result.outcome, result.price) == (Outcome.FILLED, 3600.0)
    assert (api.sent[0]["type"], api.sent[0]["price"]) == (1, 3600.0)
    assert broker.positions()[0].side is Side.SHORT


@pytest.mark.parametrize("hedging", [True, False])
@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_closing_names_the_position_and_leaves_nothing_behind(clock, hedging, side):
    """Without the ticket a hedging account would open a second, opposite position."""
    api = FakeMt5(clock, hedging=hedging)
    broker = connected(api)
    broker.send(order(side=side, sl=3600.0 - 10 * side, tp=0.0))
    [position] = broker.positions()
    assert broker.send(closing(position)).outcome is Outcome.FILLED
    assert api.sent[-1]["position"] == position.ticket
    assert (api.sent[-1]["sl"], api.sent[-1]["tp"]) == (0.0, 0.0)
    assert broker.positions() == []


def test_a_part_of_a_position_can_be_closed(api):
    broker = connected(api)
    broker.send(order())
    broker.send(closing(broker.positions()[0], volume=0.01))
    assert broker.positions()[0].volume == 0.01


@pytest.fixture(params=[True, False], ids=["hedging", "netting"])
def owner(request, clock):
    """An account of each kind that holds three hundredths of a lot of gold."""
    api = FakeMt5(clock, hedging=request.param)
    api.account["balance"] = 5000.0  # enough for any wrong order to be executed
    broker = connected(api)
    broker.send(order(volume=0.03))
    [position] = broker.positions()
    clock.advance(seconds=10)
    return api, broker, position


def test_a_closing_order_that_comes_after_the_stop_opens_nothing(owner):
    """A netting account would take it for a new, opposite position, and that one would have no stop."""
    api, broker, position = owner
    api.price("XAUUSD", 3589.0)
    for answer in (broker.check(closing(position)), broker.send(closing(position))):
        assert (answer.outcome, answer.code) == (Outcome.REJECTED, 10036)
    assert broker.positions() == []


def test_a_confirmed_closing_is_not_repeated_while_the_list_still_shows_the_position(owner, clock):
    api, broker, position = owner
    api.lag = 3.0
    assert broker.send(closing(position)).outcome is Outcome.FILLED
    clock.advance(seconds=2)
    assert broker.positions() == [position]
    again = broker.send(closing(position))
    assert (again.outcome, again.code) == (Outcome.REJECTED, 10036)
    clock.advance(seconds=3)
    assert broker.positions() == []


def test_a_confirmed_closing_that_changed_nothing_is_repeated_after_a_minute(owner, clock):
    """Otherwise one answer that was not true would keep the position open for ever."""
    api, broker, position = owner
    api.script(retcode=10009, fills_after=86_400)
    assert broker.send(closing(position)).outcome is Outcome.FILLED
    clock.advance(minutes=1)
    assert broker.positions() == [position]
    assert broker.send(closing(position)).outcome is Outcome.FILLED
    assert broker.positions() == []


def test_the_rest_of_a_position_is_closed_when_the_list_has_caught_up(owner, clock):
    api, broker, position = owner
    api.lag = 3.0
    api.script(retcode=10010, volume=0.01)
    assert broker.send(closing(position)).outcome is Outcome.PARTIAL
    assert broker.send(closing(position)).outcome is Outcome.REJECTED
    clock.advance(seconds=3)
    [rest] = broker.positions()
    assert (rest.volume, rest.side) == (0.02, Side.LONG)
    assert broker.send(closing(rest)).outcome is Outcome.FILLED
    clock.advance(seconds=3)
    assert broker.positions() == []


@pytest.mark.parametrize(
    "answer",
    [{"error": -10002}, {"retcode": 10012}, {"retcode": 10004}, {"raises": OSError("pipe")}],
    ids=str,
)
def test_a_closing_that_nobody_has_confirmed_can_be_repeated(owner, clock, answer):
    api, broker, position = owner
    api.script(**answer)
    first = broker.send(closing(position)).outcome
    assert first in (Outcome.UNKNOWN, Outcome.REJECTED)
    if first is Outcome.UNKNOWN and not broker.hedging:
        clock.advance(minutes=1)
    assert broker.send(closing(position)).outcome is Outcome.FILLED
    assert broker.positions() == []


def test_a_closing_in_doubt_may_still_be_on_its_way_to_a_netting_account(clock):
    """Two of them would leave an opposite position, and that one would have no stop."""
    api = FakeMt5(clock, hedging=False)
    api.account["balance"] = 5000.0
    broker = connected(api)
    broker.send(order(volume=0.03))
    [position] = broker.positions()
    api.script(retcode=10012, fills_after=40)
    assert broker.send(closing(position)).outcome is Outcome.UNKNOWN
    clock.advance(seconds=30)
    again = broker.send(closing(position))
    assert (again.outcome, again.code) == (Outcome.REJECTED, 0)
    assert "w drodze" in again.message
    clock.advance(seconds=20)
    assert broker.positions() == []


@pytest.mark.parametrize(
    ("wrong", "code"), [({"volume": 0.04}, 10038), ({"side": Side.LONG}, 10013)], ids=str
)
def test_a_closing_order_can_only_make_a_position_smaller(owner, wrong, code):
    _, broker, position = owner
    answer = broker.send(closing(position, **wrong))
    assert (answer.outcome, answer.code) == (Outcome.REJECTED, code)
    assert [(p.volume, p.side) for p in broker.positions()] == [(0.03, Side.LONG)]


def test_a_rounding_error_does_not_keep_a_position_open(owner):
    _, broker, position = owner
    volume = 0.1 + 0.2 - 0.27
    assert position.volume < volume
    assert broker.send(closing(position, volume=volume)).outcome is Outcome.FILLED
    assert broker.positions() == []


@pytest.mark.parametrize(("hedging", "outcome"), [(True, Outcome.FILLED), (False, Outcome.REJECTED)])
def test_only_a_netting_account_needs_the_list_to_close_a_position(clock, hedging, outcome):
    """The server of a hedging account knows the ticket, and an emergency should ask few questions."""
    api = FakeMt5(clock, hedging=hedging)
    broker = connected(api)
    broker.send(order())
    [position] = broker.positions()
    api.broken["positions_get"] = -1
    assert broker.send(closing(position)).outcome is outcome


def test_closing_works_even_when_the_clock_of_the_server_is_unknown(api):
    broker = connected(api)
    broker.send(order())
    [position] = broker.positions()
    api.first_bar = api.clock.now() - timedelta(days=8)
    with pytest.raises(BrokerError):
        broker.connect()
    assert broker.zone is None
    assert broker.send(closing(position)).outcome is Outcome.FILLED


def test_the_package_gets_only_plain_numbers_and_known_keys(api, monkeypatch):
    broker = connected(api)
    seen = raw_orders(api, monkeypatch)
    numbers = {
        "volume": np.float64(0.02),
        "sl": np.int64(3590),
        "tp": 3620,
        "max_deviation_points": np.int64(30),
        "magic": np.int64(26_122_200),
    }
    assert broker.send(order(**numbers)).outcome is Outcome.FILLED
    ticket = np.int64(broker.positions()[0].ticket)
    assert broker.send(order(side=Side.SHORT, sl=0, tp=0, close_ticket=ticket)).outcome is Outcome.FILLED
    for request in seen:
        assert set(request) <= set(TradeRequest._fields)
        assert {type(value) for value in request.values()} == {int, float, str}


@pytest.mark.parametrize(
    "broken",
    [
        {"intent_id": "x" * 30},
        {"intent_id": ""},
        {"intent_id": "zlecenie-\u017c"},
        {"intent_id": "a\nb"},
        {"volume": 0.0},
        {"volume": -0.01},
        {"volume": float("nan")},
        {"volume": float("inf")},
        {"sl": 0.0},  # there is no way to add a stop later, so a position without one is never opened
        {"sl": -1.0},
        {"sl": float("nan")},
        {"sl": float("inf")},
        {"tp": -1.0},
        {"tp": float("nan")},
        {"tp": float("inf")},
        {"max_deviation_points": -1},
        {"magic": -1},
        {"close_ticket": 0},
        {"close_ticket": -5},
        {"price": 0.0},  # nobody could say whether the volume still fits
        {"price": float("nan")},
        {"price": float("inf")},
        {"expires": None},
    ],
)
def test_an_order_that_makes_no_sense_never_leaves_the_program(api, broken):
    broker = connected(api)
    for ask in (broker.send, broker.check):
        with pytest.raises(BrokerError):
            ask(order(**broken))
    assert api.sent == []


def test_a_comment_of_twenty_nine_characters_still_fits(api):
    broker = connected(api)
    assert broker.send(order(intent_id="x" * 29)).outcome is Outcome.FILLED
    assert broker.positions()[0].comment == "x" * 29


@pytest.mark.parametrize(
    ("execution", "flags", "filling"),
    [
        ("REQUEST", 0, "FOK"),
        ("INSTANT", 0, "FOK"),
        ("INSTANT", 2, "FOK"),
        ("MARKET", 1, "FOK"),
        ("MARKET", 2, "IOC"),
        ("MARKET", 3, "FOK"),
        ("EXCHANGE", 0, "RETURN"),
        ("EXCHANGE", 1, "FOK"),
        ("EXCHANGE", 2, "IOC"),
    ],
)
def test_the_way_of_filling_follows_the_flags_of_the_symbol(api, execution, flags, filling):
    """The flags are bits and the filling types are numbers: flag 1 means type 0."""
    api.symbols["XAUUSD"] |= {
        "trade_exemode": CONSTANTS[f"SYMBOL_TRADE_EXECUTION_{execution}"],
        "filling_mode": flags,
    }
    assert connected(api).send(order()).outcome is Outcome.FILLED
    assert api.sent[0]["type_filling"] == CONSTANTS[f"ORDER_FILLING_{filling}"]


@pytest.mark.parametrize("flags", [0, 4])
def test_a_symbol_without_a_usable_way_of_filling_is_refused(api, flags):
    api.symbols["XAUUSD"]["filling_mode"] = flags
    broker = connected(api)
    for ask in (broker.check, broker.send):
        result = ask(order())
        assert result.outcome is Outcome.REJECTED
        assert "sposobu realizacji" in result.message
    assert api.sent == []


@pytest.mark.parametrize("mode", ["ACCOUNT_TRADE_MODE_REAL", "ACCOUNT_TRADE_MODE_CONTEST", None])
def test_no_order_leaves_unless_the_account_is_certainly_a_demo_account(api, mode):
    broker = connected(api)
    broker.send(order())
    position = broker.positions()[0]
    api.account["trade_mode"] = CONSTANTS.get(mode)
    for request in (order(), closing(position)):
        for ask in (broker.check, broker.send):
            result = ask(request)
            assert result.outcome is Outcome.REJECTED
            assert "demo" in result.message
    assert len(api.sent) == 1


def test_the_account_is_looked_at_last_before_an_order_leaves(api, monkeypatch):
    """Earlier would not do: waiting for the first quote of a new symbol takes seconds."""
    broker = connected(api)
    api.quote_delay = 2.0
    api.symbol_select("XAUUSD", False)
    calls = []

    def listen(name, whole):
        monkeypatch.setattr(api, name, lambda *args: (calls.append(name), whole(*args))[1])

    for name in ("account_info", "symbol_info", "symbol_info_tick", "order_send"):
        listen(name, getattr(api, name))
    assert broker.send(order()).outcome is Outcome.FILLED
    assert calls[calls.index("order_send") - 1] == "account_info"


def test_no_order_leaves_for_another_account_than_the_one_at_the_start(api):
    broker = connected(api)
    api.account["login"] = 5_019_967
    result = broker.send(order())
    assert result.outcome is Outcome.REJECTED
    assert "***67" in result.message
    assert api.sent == []


@pytest.mark.parametrize("trouble", ["kill", "no price", "never connected"])
def test_an_order_that_could_not_be_prepared_was_certainly_not_sent(api, trouble):
    broker = adapter(api) if trouble == "never connected" else connected(api)
    if trouble == "kill":
        api.kill()
    if trouble == "no price":
        api.price("XAUUSD", 0.0, 0.0)
    result = broker.send(order())
    assert result.outcome is Outcome.REJECTED
    assert result.message
    assert api.sent == []


def test_a_surprise_while_preparing_an_order_is_a_refusal_and_not_a_crash(api, monkeypatch):
    broker = connected(api)
    damage(api, monkeypatch, "symbol_info", lambda info: copy.replace(info, filling_mode=None))
    for ask in (broker.check, broker.send):
        result = ask(order())
        assert result.outcome is Outcome.REJECTED
        assert "TypeError" in result.message
    assert api.sent == []


def test_nothing_leaves_while_no_account_has_been_chosen(api):
    """It could be the account of another desk on the same computer."""
    connected(api).send(order())
    broker = connected(api, login=0, server="")
    [position] = broker.positions()
    for request in (order(), closing(position)):
        for ask in (broker.check, broker.send):
            answer = ask(request)
            assert (answer.outcome, answer.code) == (Outcome.REJECTED, 0)
            assert "nie wybrano rachunku" in answer.message
    assert len(api.sent) == 1


@pytest.mark.parametrize("trouble", ["no history", "a wrong clock"])
def test_a_position_can_be_closed_while_the_time_of_the_server_is_unknown(api, trouble):
    connected(api).send(order(sl=3500.0))
    if trouble == "no history":
        api.broken["copy_rates_range"] = -1
    else:
        api.skew = timedelta(minutes=20)
    broker = adapter(api)
    with pytest.raises(NoClock, match="nieznany czas"):
        broker.connect()
    with pytest.raises(BrokerError, match="nieznany czas"):
        broker.positions()
    [position] = broker.positions(to_close=True)
    assert broker.send(closing(position)).outcome is Outcome.FILLED
    assert broker.positions(to_close=True) == []


@pytest.mark.parametrize("function", ["symbol_info_tick", "copy_rates_range"])
def test_who_looks_for_the_time_hears_that_the_terminal_is_mute(api, function):
    """Only a new start helps against that, and nobody asks for one without this code."""
    api.broken[function] = -10005
    with pytest.raises(NoClock) as caught:
        connected(api)
    assert caught.value.code == -10005
    api.broken[function] = -1  # so a terminal may answer that has no prices of gold, on a weekend perhaps
    with pytest.raises(NoClock) as caught:
        connected(api)
    assert caught.value.code == 0


def test_only_the_time_is_unknown_when_only_the_time_is_unknown(api):
    """Whoever wants to close something has to know whether that makes sense."""
    api.start_error = -10003
    with pytest.raises(BrokerError) as caught:
        connected(api)
    assert not isinstance(caught.value, NoClock)


# -- between the decision and the order ------------------------------------------------------------


def entry(side: Side, **changes) -> OrderRequest:
    """An order whose volume was worked out for the first quote: 3600.00 / 3600.18."""
    price = 3600.18 if side is Side.LONG else 3600.0
    return order(side=side, price=price, sl=price - 10 * side, tp=0.0, **changes)


def late(api: FakeMt5, monkeypatch, function: str, seconds: float, meanwhile=lambda: None) -> list[str]:
    """One answer takes this long, and it is the one from before. Returns the names of all calls."""
    calls, whole = [], getattr(api, function)

    def answer(*args):
        found = whole(*args)
        calls.append(function)
        if len(calls) == 1:
            api.clock.advance(seconds=seconds)
            meanwhile()
        return found

    monkeypatch.setattr(api, function, answer)
    return calls


@pytest.mark.parametrize("move", [0.31, -0.31, 5.0, -5.0])
@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_an_entry_stays_here_when_the_price_has_run_away(api, clock, side, move):
    """Its volume was worked out for another price, and its stop has not moved."""
    broker = connected(api)
    api.price("XAUUSD", 3600.0 + move)
    now = clock.now()
    for ask in (broker.check, broker.send):
        answer = ask(entry(side))
        assert (answer.outcome, answer.code) == (Outcome.REJECTED, 0)
        assert "cena" in answer.message
    assert api.sent == []
    assert clock.now() == now  # only silence is a reason to ask again


@pytest.mark.parametrize(
    ("side", "bid", "left"),
    [
        (Side.LONG, 3600.3, 0),
        (Side.LONG, 3600.12, 18),
        (Side.LONG, 3599.7, 30),
        (Side.SHORT, 3599.7, 0),
        (Side.SHORT, 3599.88, 18),
        (Side.SHORT, 3600.3, 30),
    ],
)
def test_what_the_price_has_already_lost_is_not_accepted_a_second_time(api, side, bid, left):
    """The broker counts the deviation from the price in the order, the risk from the one before."""
    broker = connected(api)
    api.price("XAUUSD", bid)
    assert broker.send(entry(side)).outcome is Outcome.FILLED
    assert api.sent[0]["deviation"] == left


@pytest.mark.parametrize("age", [11, 40])
def test_an_entry_wants_a_fresh_price(api, clock, age):
    """A terminal that has hung shows the price from before for a moment, wherever the broker is by now."""
    broker = connected(api)
    api.freeze()
    clock.advance(seconds=age)
    for ask in (broker.check, broker.send):
        answer = ask(entry(Side.LONG))
        assert answer.outcome is Outcome.REJECTED
        assert answer.code < 0  # no answer yet, so whoever asks may ask again
        assert "notowanie" in answer.message
    assert api.sent == []
    sleep, naps = clock.sleep, []

    def wakes(seconds):
        sleep(seconds)
        naps.append(seconds)
        if len(naps) == 2:
            api.thaw()

    clock.sleep = wakes
    assert broker.send(entry(Side.LONG)).outcome is Outcome.FILLED


def test_a_position_is_closed_at_any_price_however_old(api, clock):
    broker = connected(api)
    broker.send(entry(Side.LONG))
    api.freeze()
    clock.advance(seconds=40)
    [position] = broker.positions()
    assert broker.send(closing(position)).outcome is Outcome.FILLED


def test_an_entry_leaves_in_time_or_not_at_all(api, clock):
    broker = connected(api)
    assert broker.send(entry(Side.LONG, expires=clock.now())).outcome is Outcome.FILLED
    for ask in (broker.check, broker.send):
        answer = ask(entry(Side.LONG, expires=clock.now() - timedelta(milliseconds=1)))
        assert (answer.outcome, answer.code) == (Outcome.REJECTED, 0)
        assert "czas" in answer.message
    assert len(api.sent) == 1


@pytest.mark.parametrize("function", ["symbol_info", "symbol_info_tick", "account_info"])
def test_the_clock_is_looked_at_after_the_last_question(api, clock, monkeypatch, function):
    broker = connected(api)
    late(api, monkeypatch, function, 75)
    answer = broker.send(entry(Side.LONG, expires=clock.now() + timedelta(seconds=60)))
    code = -1 if function == "symbol_info_tick" else 0  # then the price is an old one as well
    assert (answer.outcome, answer.code, api.sent) == (Outcome.REJECTED, code, [])


@pytest.mark.parametrize("seconds", [10, -10])
@pytest.mark.parametrize("function", ["symbol_info", "symbol_info_tick", "account_info"])
def test_a_price_that_has_grown_old_over_the_questions_is_asked_again(api, monkeypatch, function, seconds):
    """Also when the clock was corrected meanwhile, so that nobody knows how long they have taken."""
    broker = connected(api)
    calls = late(api, monkeypatch, function, seconds, lambda: api.price("XAUUSD", 3600.1))
    assert broker.send(entry(Side.LONG)).outcome is Outcome.FILLED
    assert len(calls) > 1
    [sent] = api.sent
    assert (sent["price"], sent["deviation"]) == (3600.28, 20)


@pytest.mark.parametrize("function", ["symbol_info_tick", "account_info"])
def test_a_price_that_ran_away_during_the_questions_is_noticed(api, monkeypatch, function):
    broker = connected(api)
    late(api, monkeypatch, function, 10, lambda: api.price("XAUUSD", 3605.0))
    answer = broker.send(entry(Side.LONG))
    assert (answer.outcome, api.sent) == (Outcome.REJECTED, [])
    assert "cena" in answer.message


def test_a_terminal_that_is_always_slow_gets_no_entry_but_still_closes(api, clock, monkeypatch):
    broker, tick = connected(api), api.symbol_info_tick
    broker.send(entry(Side.LONG))
    [position] = broker.positions()
    monkeypatch.setattr(api, "symbol_info_tick", lambda *args: (clock.advance(seconds=5), tick(*args))[1])
    answer = broker.send(entry(Side.LONG))
    assert (answer.outcome, len(api.sent)) == (Outcome.REJECTED, 1)
    assert "wolno" in answer.message
    assert broker.send(closing(position)).outcome is Outcome.FILLED


@pytest.mark.parametrize("function", ["symbol_info", "symbol_info_tick", "account_info"])
def test_silence_before_an_entry_leaves_does_not_cost_the_entry(api, monkeypatch, function):
    """Nothing has left yet, so the question can be asked again without any danger."""
    broker, whole, silent = connected(api), getattr(api, function), [2]

    def answer(*args):
        if silent[0]:
            silent[0] -= 1
            return api._fail(-10005)
        return whole(*args)

    monkeypatch.setattr(api, function, answer)
    assert broker.send(entry(Side.LONG)).outcome is Outcome.FILLED
    assert len(api.sent) == 1


@pytest.mark.parametrize(("seconds", "asked"), [(0, 5), (25, 3)])
def test_silence_is_not_listened_to_for_ever(api, clock, monkeypatch, seconds, asked):
    """Each question can take long, and meanwhile nobody looks after the other positions."""
    broker, questions = connected(api), []

    def answer(*args):
        questions.append(args)
        clock.advance(seconds=seconds)
        return api._fail(-10005)

    monkeypatch.setattr(api, "symbol_info_tick", answer)
    result = broker.send(entry(Side.LONG, expires=clock.now() + timedelta(seconds=60)))
    assert (result.outcome, result.code, api.sent) == (Outcome.REJECTED, -10005, [])
    assert len(questions) == asked


@pytest.mark.parametrize("hedging", [True, False])
def test_a_position_is_closed_at_any_price_and_at_any_time(clock, monkeypatch, hedging):
    api = FakeMt5(clock, hedging=hedging)
    broker = connected(api)
    broker.send(order(sl=3000.0, tp=0.0))
    [position] = broker.positions()
    late(api, monkeypatch, "account_info", 600, lambda: api.price("XAUUSD", 3300.0))
    assert broker.send(closing(position, price=0.0, expires=None)).outcome is Outcome.FILLED
    assert api.sent[-1]["deviation"] == 30
    assert broker.positions() == []


DONE = {10009: Outcome.FILLED, 10010: Outcome.PARTIAL}
IN_DOUBT = {10008, 10011, 10012, 10028, 10031}
#: 10046 is in the documentation, the package does not export it.
DOCUMENTED = {v for k, v in CONSTANTS.items() if k.startswith("TRADE_RETCODE_")} | {10046}


@pytest.mark.parametrize("code", sorted(DOCUMENTED))
def test_every_documented_answer_has_one_meaning_and_is_never_answered_with_a_repeat(api, code):
    broker = connected(api)
    api.script(retcode=code)
    result = broker.send(order())
    assert result.code == code
    assert result.outcome is DONE.get(code, Outcome.UNKNOWN if code in IN_DOUBT else Outcome.REJECTED)
    assert len(result.message) > 5
    assert result.message.isascii()
    assert len(api.sent) == 1
    assert len(broker.positions()) == (code in DONE)


@pytest.mark.parametrize("code", [0, 1, 10037, 10047, 10999])
def test_an_answer_nobody_has_documented_proves_nothing(api, code):
    broker = connected(api)
    api.script(retcode=code)
    result = broker.send(order())
    assert (result.outcome, result.code) == (Outcome.UNKNOWN, code)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (-10001, Outcome.UNKNOWN),
        (-10002, Outcome.UNKNOWN),
        (-10000, Outcome.UNKNOWN),
        (-1, Outcome.UNKNOWN),
        (1, Outcome.UNKNOWN),  # no answer and no error either
        (-3, Outcome.UNKNOWN),
        (-10005, Outcome.UNKNOWN),
        (-2, Outcome.REJECTED),
        (-8, Outcome.REJECTED),
        (-10004, Outcome.REJECTED),
    ],
)
def test_silence_is_judged_by_the_error_behind_it(api, error, outcome):
    broker = connected(api)
    api.script(error=error)
    result = broker.send(order())
    assert (result.outcome, result.code) == (outcome, error)
    assert len(api.sent) == 1


@pytest.mark.parametrize(
    "error", [OSError("pipe"), SystemError("bad result"), ValueError("?"), MemoryError()]
)
def test_an_exception_while_sending_leaves_the_order_in_doubt(api, error):
    broker = connected(api)
    api.script(raises=error, fills_after=0)
    result = broker.send(order())
    assert result.outcome is Outcome.UNKNOWN
    assert type(error).__name__ in result.message
    assert len(api.sent) == 1
    assert len(broker.positions()) == 1  # it did arrive, and only a look at the account tells


@pytest.mark.parametrize("code", [None, "10009", 10009.0, True])
def test_an_unreadable_answer_leaves_the_order_in_doubt(api, monkeypatch, code):
    broker = connected(api)
    answer = SimpleNamespace(retcode=code, comment="", order=1, deal=1, price=3600.18, volume=0.05)
    monkeypatch.setattr(api, "order_send", lambda _: answer)
    result = broker.send(order())
    assert (result.outcome, result.code) == (Outcome.UNKNOWN, 0)
    monkeypatch.setattr(api, "order_send", lambda _: object())
    assert broker.send(order()).outcome is Outcome.UNKNOWN


def test_silence_without_a_reason_leaves_the_order_in_doubt(api, monkeypatch):
    broker = connected(api)

    def broken() -> tuple[int, str]:
        raise OSError("pipe")

    monkeypatch.setattr(api, "order_send", lambda _: monkeypatch.setattr(api, "last_error", broken))
    assert broker.send(order()).outcome is Outcome.UNKNOWN


def test_an_order_reported_as_timed_out_can_still_fill_half_an_hour_later(api, clock):
    broker = connected(api)
    api.script(retcode=10012, fills_after=1800)
    sent = clock.now()
    assert broker.send(order()).outcome is Outcome.UNKNOWN
    assert broker.positions() == []
    clock.advance(minutes=45)
    [position] = broker.positions()
    assert (position.comment, position.magic) == ("t000123", 26_122_200)
    assert position.time_open == sent + timedelta(minutes=30)
    assert len(api.sent) == 1


def test_the_lists_can_lag_behind_a_done_order(api, clock):
    """A position that is missing may exist already, and one that is there may be closed already."""
    broker, soon = connected(api), clock.now() + timedelta(minutes=1)
    api.lag = 2.0
    assert broker.send(order()).outcome is Outcome.FILLED
    assert broker.positions() == broker.deals(NOW, soon) == []
    clock.advance(seconds=2)
    [position] = broker.positions()
    assert len(broker.deals(NOW, soon)) == 1
    assert broker.send(closing(position)).outcome is Outcome.FILLED
    assert broker.positions() == [position]
    assert len(broker.deals(NOW, soon)) == 1
    clock.advance(seconds=2)
    assert broker.positions() == []
    assert len(broker.deals(NOW, soon)) == 2


def test_a_partial_fill_reports_the_volume_that_was_really_traded(api):
    broker = connected(api)
    api.script(retcode=10010, volume=0.01)
    result = broker.send(order(volume=0.05))
    assert (result.outcome, result.volume, result.price) == (Outcome.PARTIAL, 0.01, 3600.18)
    assert broker.positions()[0].volume == 0.01


@pytest.mark.parametrize("empty", [0.0, None])
def test_a_fill_without_a_price_is_reported_without_one(api, monkeypatch, empty):
    broker = connected(api)
    whole = api.order_send
    monkeypatch.setattr(
        api, "order_send", lambda r: copy.replace(whole(r), price=empty, volume=empty, deal=empty or 0)
    )
    result = broker.send(order())
    assert (result.outcome, result.price, result.volume, result.deal) == (Outcome.FILLED, 0.0, 0.0, 0)


def test_a_refusal_carries_our_words_and_those_of_the_server(api):
    broker = connected(api)
    result = broker.send(order(sl=3605.0))
    assert (result.outcome, result.code) == (Outcome.REJECTED, 10016)
    assert result.message == "niepoprawny stop loss albo take profit (Invalid stops)"


def test_a_check_sends_nothing(api):
    broker = connected(api)
    result = broker.check(order())
    assert (result.outcome, result.code) == (Outcome.FILLED, 0)
    assert api.sent == []
    assert broker.positions() == []


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"sl": 3605.0}, 10016),
        ({"volume": 0.015}, 10014),
        ({"volume": 50.0}, 10019),
        ({"close_ticket": 123, "side": Side.SHORT}, 10036),
    ],
)
def test_a_check_that_fails_says_why(api, changes, code):
    result = connected(api).check(order(**changes))
    assert (result.outcome, result.code) == (Outcome.REJECTED, code)
    assert len(result.message) > 5


@pytest.mark.parametrize("code", sorted(DOCUMENTED | {1, 10999}))
def test_a_check_passes_only_with_code_zero(api, monkeypatch, code):
    broker = connected(api)
    whole = api.order_check
    monkeypatch.setattr(api, "order_check", lambda r: copy.replace(whole(r), retcode=code))
    result = broker.check(order())
    assert (result.outcome, result.code) == (Outcome.REJECTED, code)


@pytest.mark.parametrize("code", [None, "0", 0.0, False])
def test_a_check_with_an_unreadable_answer_is_a_refusal(api, monkeypatch, code):
    broker = connected(api)
    damage(api, monkeypatch, "order_check", lambda answer: copy.replace(answer, retcode=code))
    result = broker.check(order())
    assert (result.outcome, result.code) == (Outcome.REJECTED, 0)
    assert "retcode" in result.message


@pytest.mark.parametrize("error", [-1, -2, -10001, -10002])
def test_a_check_without_an_answer_is_a_refusal(api, error):
    broker = connected(api)
    api.broken["order_check"] = error
    result = broker.check(order())
    assert (result.outcome, result.code) == (Outcome.REJECTED, error)
    assert str(error) in result.message


# -- positions and deals ------------------------------------------------------------------------


@pytest.mark.parametrize("zone", ["NY+7", "Europe/Athens"])
def test_every_open_position_is_reported_also_a_foreign_one(zone):
    api = FakeMt5(ManualClock(BETWEEN_THE_CLOCK_CHANGES), zone=SERVER_ZONES[zone])
    broker = connected(api)
    broker.send(order())
    opened = api.clock.now()
    api.order_send({"action": 1, "symbol": "EURUSD", "type": 1, "volume": 0.01, "price": 1.08})
    api.clock.advance(minutes=3)
    api.price("XAUUSD", 3602.0)
    ours, foreign = broker.positions()
    assert (ours.symbol, ours.side, ours.volume, ours.price_open) == ("XAUUSD", Side.LONG, 0.02, 3600.18)
    assert (ours.magic, ours.comment, ours.time_open) == (26_122_200, "t000123", opened)
    assert ours.profit == pytest.approx(3.64)
    assert (foreign.symbol, foreign.side, foreign.magic, foreign.comment) == ("EURUSD", Side.SHORT, 0, "")


def test_the_identifier_stays_when_the_broker_changes_the_ticket(api, monkeypatch):
    broker = connected(api)
    broker.send(order())
    [before] = broker.positions()
    whole = api.positions_get
    monkeypatch.setattr(api, "positions_get", lambda: tuple(copy.replace(p, ticket=777) for p in whole()))
    [after] = broker.positions()
    assert (after.ticket, after.identifier) == (777, before.identifier)


def test_the_side_of_a_position_is_not_guessed(api, monkeypatch):
    broker = connected(api)
    broker.send(order())
    damage(api, monkeypatch, "positions_get", lambda position: copy.replace(position, type=2))
    with pytest.raises(BrokerError, match="rodzaj pozycji"):
        broker.positions()


@pytest.mark.parametrize(
    ("function", "name"), [("positions_get", "positions"), ("history_deals_get", "deals")]
)
def test_a_list_that_did_not_arrive_is_not_an_empty_list(api, function, name):
    broker = connected(api)
    assert QUESTIONS[name](broker) == []
    api.broken[function] = -10002
    with pytest.raises(BrokerError) as caught:
        QUESTIONS[name](broker)
    assert caught.value.code == -10002


def test_a_finished_trade_is_two_deals_of_one_position(api, clock):
    api.commission = 3.5
    broker = connected(api)
    broker.send(order())
    opened, [position] = clock.now(), broker.positions()
    clock.advance(hours=1)
    api.price("XAUUSD", 3605.18)
    broker.send(closing(position))
    entry, leaving = broker.deals(opened - timedelta(days=60), clock.now() + timedelta(minutes=1))
    assert (entry.is_entry, entry.side, entry.price, entry.time) == (True, Side.LONG, 3600.18, opened)
    assert (leaving.is_entry, leaving.side, leaving.price) == (False, Side.SHORT, 3605.18)
    assert leaving.time == opened + timedelta(hours=1)
    assert entry.position_id == leaving.position_id == position.identifier
    assert (entry.volume, entry.magic, entry.comment) == (0.02, 26_122_200, "t000123")
    assert (entry.costs, leaving.costs, leaving.profit) == (-0.07, -0.07, 10.0)
    assert leaving.reason == "EXPERT"


def test_costs_are_commission_swap_and_fee_together(api, monkeypatch, clock):
    broker = connected(api)
    broker.send(order())
    whole = api.history_deals_get
    charges = {"commission": -0.5, "swap": -0.3, "fee": 0.1}
    monkeypatch.setattr(
        api, "history_deals_get", lambda *a: tuple(copy.replace(d, **charges) for d in whole(*a))
    )
    [deal] = broker.deals(NOW - timedelta(days=1), clock.now() + timedelta(seconds=1))
    assert deal.costs == pytest.approx(-0.7)


def test_deals_come_oldest_first_whatever_the_order_of_the_package(api, monkeypatch, clock):
    broker = connected(api)
    for _ in range(3):
        assert broker.send(order(volume=0.01)).outcome is Outcome.FILLED
        clock.advance(minutes=1)
    whole = api.history_deals_get
    monkeypatch.setattr(api, "history_deals_get", lambda *period: whole(*period)[::-1])
    times = [deal.time for deal in broker.deals(NOW, clock.now())]
    assert times == sorted(times)
    assert len(times) == 3


def test_the_start_of_the_period_belongs_to_it_and_the_end_does_not(api, clock):
    broker = connected(api)
    broker.send(order())
    made = clock.now()
    assert len(broker.deals(made, made + timedelta(milliseconds=1))) == 1
    assert broker.deals(made - timedelta(hours=3), made) == []
    assert broker.deals(made + timedelta(milliseconds=1), made + timedelta(hours=3)) == []


@pytest.mark.parametrize(
    ("side", "price", "reason"),
    [
        (Side.LONG, 3589.5, "SL"),
        (Side.LONG, 3620.5, "TP"),
        (Side.SHORT, 3610.5, "SL"),
        (Side.SHORT, 3579.5, "TP"),
    ],
)
def test_a_stop_or_target_hit_at_the_server_is_told_by_its_reason(api, clock, side, price, reason):
    broker = connected(api)
    target = 3620.0 if side is Side.LONG else 3580.0
    broker.send(order(side=side, sl=3600.0 - 10 * side, tp=target))
    [position] = broker.positions()
    clock.advance(minutes=1)
    api.price("XAUUSD", price)
    assert broker.positions() == []
    deal = broker.deals(NOW, clock.now() + timedelta(seconds=1))[-1]
    assert (deal.reason, deal.position_id, deal.is_entry) == (reason, position.identifier, False)
    assert deal.comment != position.comment  # the server writes its own


@pytest.mark.parametrize(
    "name", [n.removeprefix("DEAL_REASON_") for n in CONSTANTS if n.startswith("DEAL_REASON_")]
)
def test_the_reason_of_a_deal_is_the_name_used_by_the_package(api, monkeypatch, clock, name):
    broker = connected(api)
    broker.send(order())
    whole, number = api.history_deals_get, CONSTANTS[f"DEAL_REASON_{name}"]
    monkeypatch.setattr(
        api, "history_deals_get", lambda *a: tuple(copy.replace(d, reason=number) for d in whole(*a))
    )
    assert broker.deals(NOW, clock.now() + timedelta(seconds=1))[0].reason == name


def test_a_reason_added_by_a_newer_terminal_does_not_hide_the_deal(api, monkeypatch, clock):
    broker = connected(api)
    broker.send(order())
    damage(api, monkeypatch, "history_deals_get", lambda deal: copy.replace(deal, reason=42))
    assert broker.deals(NOW, clock.now() + timedelta(seconds=1))[0].reason == "42"


@pytest.mark.parametrize("name", [n for n in CONSTANTS if n.startswith("DEAL_ENTRY_")])
def test_only_a_deal_that_does_nothing_but_open_is_an_entry(api, monkeypatch, clock, name):
    broker = connected(api)
    broker.send(order())
    damage(api, monkeypatch, "history_deals_get", lambda deal: copy.replace(deal, entry=CONSTANTS[name]))
    [deal] = broker.deals(NOW, clock.now() + timedelta(seconds=1))
    assert deal.is_entry is (name == "DEAL_ENTRY_IN")


# -- the whole and its stand-in -----------------------------------------------------------------


def test_the_adapter_has_the_whole_interface_of_a_broker():
    from desk.broker.base import Broker, Market

    for protocol in (Market, Broker):
        for name, method in inspect.getmembers(protocol, inspect.isfunction):
            if not name.startswith("_"):
                own = inspect.signature(getattr(Mt5Broker, name))
                assert list(own.parameters) == list(inspect.signature(method).parameters), name


RAW = {"action": 1, "symbol": "XAUUSD", "type": 0, "volume": 0.02, "price": 3600.18, "sl": 3590.0}


@pytest.mark.parametrize("function", ["order_send", "order_check"])
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("type", np.int64(0)),
        ("position", np.int64(5)),
        ("magic", 1.0),
        ("volume", 1),
        ("volume", np.float32(0.5)),
        ("price", 3600),
        ("sl", 0),
        ("comment", None),
        ("comment", "x" * 30),
        ("symbol", "x" * 30),
    ],
)
def test_the_stand_in_refuses_the_arguments_that_the_package_refuses(package, function, name, value):
    """If it were more generous than the package, the tests above would prove nothing."""
    assert getattr(package, function)(RAW | {name: value}) is None
    assert package.last_error() == (-2, f'Invalid "{name}" argument')


@pytest.mark.parametrize("name", ["deviation", "magic", "position"])
def test_the_package_breaks_on_a_number_below_zero(package, name):
    with pytest.raises(SystemError):
        package.order_send(RAW | {name: -1})


@pytest.mark.parametrize(
    ("name", "value"),
    [("comment", "x" * 29), ("symbol", "x" * 29), ("price", np.float64(3600.5)), ("stop_loss", 3590.0)],
)
def test_the_package_takes_the_longest_text_and_says_nothing_about_a_misspelt_key(package, name, value):
    assert package.order_send(RAW | {name: value}) is None
    assert package.last_error() == (-10004, "No IPC connection")


def test_the_stand_in_is_as_silent_about_a_misspelt_key_as_the_package(api):
    api.initialize()
    wrong = {k: v for k, v in RAW.items() if k != "sl"} | {"stop_loss": 3590.0}
    assert api.order_send(wrong).retcode == 10009
    assert api.positions_get()[0].sl == 0.0


def test_the_stand_in_counts_positions_like_both_kinds_of_accounts(clock):
    hedging, netting = FakeMt5(clock), FakeMt5(clock, hedging=False)
    for api in (hedging, netting):
        api.account["balance"] = 5000.0
        api.initialize()
        api.order_send(RAW)
        api.order_send(RAW | {"type": 1, "sl": 0.0, "volume": 0.05})
    assert [(p.type, p.volume) for p in hedging.positions_get()] == [(0, 0.02), (1, 0.05)]
    assert [(p.type, p.volume) for p in netting.positions_get()] == [(1, 0.03)]


def test_a_ticket_finds_a_position_only_on_a_hedging_account(clock):
    """The documentation: "The ticket can also be specified in the netting system, though a position is
    identified by the symbol name." It does not say that an old ticket is refused there, so the stand-in
    does the worst that these words allow.
    """
    hedging, netting = FakeMt5(clock), FakeMt5(clock, hedging=False)
    for api, code, left in ((hedging, 10036, []), (netting, 10009, [(1, 0.02)])):
        api.initialize()
        closing_order = RAW | {"type": 1, "sl": 0.0, "position": api.order_send(RAW).order}
        assert api.order_send(closing_order).retcode == 10009
        assert api.positions_get() == ()
        assert api.order_send(closing_order).retcode == code
        assert [(p.type, p.volume) for p in api.positions_get()] == left


@pytest.mark.parametrize("hedging", [True, False])
def test_the_stand_in_closes_also_what_may_not_be_opened(clock, hedging):
    api = FakeMt5(clock, hedging=hedging)
    api.initialize()
    closing_order = RAW | {"type": 1, "sl": 0.0, "position": api.order_send(RAW).order}
    api.symbols["XAUUSD"]["trade_mode"] = CONSTANTS["SYMBOL_TRADE_MODE_CLOSEONLY"]
    assert api.order_send(closing_order).retcode == 10009
    assert api.positions_get() == ()


def test_a_closing_order_that_arrives_after_another_one_changes_nothing_on_a_hedging_account(api, clock):
    api.initialize()
    closing_order = RAW | {"type": 1, "sl": 0.0, "position": api.order_send(RAW).order}
    api.script(retcode=10012, fills_after=30)
    assert api.order_send(closing_order).retcode == 10012
    assert api.order_send(closing_order).retcode == 10009
    clock.advance(seconds=30)
    assert api.positions_get() == ()


def test_the_server_works_on_while_the_terminal_is_gone(api, clock):
    api.initialize()
    api.order_send(RAW)
    api.kill()
    api.price("XAUUSD", 3589.0)
    assert api.positions_get() is None
    assert api.last_error()[0] == -10001
    api.initialize()
    assert api.positions_get() == ()
    assert api.account_info().balance == 1000 - 22.36  # sold at the quote and not at the stop


@pytest.mark.parametrize(
    ("mode", "buying", "selling"),
    [
        ("DISABLED", 10017, 10017),
        ("LONGONLY", 10009, 10042),
        ("SHORTONLY", 10043, 10009),
        ("CLOSEONLY", 10044, 10044),
        ("FULL", 10009, 10009),
    ],
)
def test_the_stand_in_opens_only_what_the_mode_of_the_symbol_allows(api, mode, buying, selling):
    api.symbols["XAUUSD"]["trade_mode"] = CONSTANTS[f"SYMBOL_TRADE_MODE_{mode}"]
    api.initialize()
    assert api.order_send(RAW | {"sl": 0.0}).retcode == buying
    assert api.order_send(RAW | {"sl": 0.0, "type": 1}).retcode == selling


def test_an_order_that_the_server_cannot_get_or_take_is_refused_by_the_stand_in(api, clock):
    api.initialize()
    assert api.order_send(RAW | {"volume": 1.0}).retcode == 10019  # 18 000 of margin on 1 000
    api.disconnect()
    assert api.order_send(RAW).retcode == 10031
    api.reconnect()
    clock.time = SATURDAY
    assert api.order_send(RAW).retcode == 10018
    assert api.positions_get() == ()
