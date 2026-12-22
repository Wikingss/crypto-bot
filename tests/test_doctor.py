"""The examination before the desk may trade, on a real context and the stand-in for MetaTrader."""

import ctypes
import os
import shutil
import socket
import sqlite3
import struct
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from desk import doctor, switches, tryout
from desk.ai.client import AiUnavailable
from desk.broker.base import Broker
from desk.broker.mt5 import Mt5Broker
from desk.config import BrokerSettings
from desk.context import Context, open_context
from desk.doctor import Probe, examine
from desk.domain import Check, OrderRequest, Side, SymbolSpec
from desk.lab import report
from desk.quant.strategy import code_fingerprint
from tests.ai.doubles import Claude, error
from tests.broker.fake_mt5 import CONSTANTS, FakeMt5, ManualClock
from tests.factories import intent
from tests.quant.market import random_market

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
NAMES = [
    "python", "config", "disk", "database", "strategies", "calendar", "clock", "terminal", "build", "account",
    "login", "server_time", "symbols", "sizing", "history", "foreign_positions", "try_order", "mcp_ports",
    "session", "ai", "alerts",
]  # fmt: skip
#: Checks that ask the broker and come after the connection itself.
ASK_THE_BROKER = {
    "build", "account", "login", "server_time", "symbols", "sizing", "history", "foreign_positions",
}  # fmt: skip
LOGIN, SERVER = 5_012_345, "Broker-Demo"
SECRETS = ("sk-ant-secret", "https://ntfy.sh/secret", "https://hc-ping.com/secret")
ENVIRONMENT = "ANTHROPIC_API_KEY={}\nDESK_ALERT_URL={}\nDESK_PING_URL={}\n".format(*SECRETS)


def computer(**answers: object) -> Probe:
    """A computer in good order but for the given answers. An exception as an answer is raised."""
    probe = Probe()
    healthy = {
        "python": (3, 13, 5),
        "package": "5.0.6231",
        "free_bytes": 80e9,
        "clock_error": 0.01,
        "port_open": False,
        "interactive": True,
        "models": None,
    }

    def reply(answer: object) -> Callable[..., object]:
        def question(*args: object) -> object:
            if isinstance(answer, Exception):
                raise answer
            return answer(*args) if callable(answer) else answer

        return question

    for name, answer in (healthy | answers).items():
        setattr(probe, name, reply(answer))
    return probe


class Desk:
    """A desk that is ready for the demo account, until a test takes something away."""

    def __init__(self, ctx: Context, clock: ManualClock) -> None:
        self.ctx, self.clock, self.api = ctx, clock, FakeMt5(clock)
        self.api.account["balance"] = 10_000.0

    def configure(self, section: str, **values: object) -> None:
        old = getattr(self.ctx.settings, section)
        new = values if isinstance(old, dict) else old.model_copy(update=values)
        self.ctx = replace(self.ctx, settings=self.ctx.settings.model_copy(update={section: new}))

    def broker(self) -> Mt5Broker:
        gold = self.ctx.settings.symbols.get("XAUUSD", "")
        return Mt5Broker(self.ctx.settings.broker, self.clock, self.api, gold=gold)

    def checks(
        self, broker: Broker | None = None, *, for_demo: bool = True, **answers: object
    ) -> dict[str, Check]:
        found = examine(self.ctx, broker or self.broker(), for_demo=for_demo, probe=computer(**answers))
        assert [c.name for c in found] == NAMES
        for check in found:
            assert check.detail == " ".join(check.detail.split()) != ""  # one line
            assert str(LOGIN) not in check.detail
            key = self.ctx.secrets.anthropic_api_key
            assert not any(secret in check.detail for secret in (*SECRETS, key) if secret)
        return {c.name: c for c in found}

    def failures(self, broker: Broker | None = None, **options: object) -> dict[str, str]:
        found = self.checks(broker, **options)
        assert all(c.detail.isascii() for c in found.values())
        return {name: c.detail for name, c in found.items() if not c.ok}


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desk]:
    for name in ("ANTHROPIC_API_KEY", "DESK_ALERT_URL", "DESK_PING_URL"):
        monkeypatch.delenv(name, raising=False)  # a real one would win over the file below
    config = tmp_path / "config" / "desk.toml"
    config.parent.mkdir()
    config.write_text(f'[broker]\nlogin = {LOGIN}\nserver = "{SERVER}"\n', encoding="utf-8")
    (tmp_path / ".env").write_text(ENVIRONMENT, encoding="utf-8")
    clock = ManualClock(NOW)
    with open_context(config, clock=clock) as ctx:
        ctx.db.set_control(tryout.KEY, switches.mark(LOGIN, SERVER), actor="cli", now=NOW, reason="proba")
        yield Desk(ctx, clock)


def test_a_desk_in_good_order_passes_every_check(desk):
    assert desk.failures() == {}


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 11, 14, 12, 0, tzinfo=UTC),  # a Saturday
        datetime(2026, 11, 15, 22, 30, tzinfo=UTC),  # just before the week begins
        datetime(2026, 12, 25, 15, 0, tzinfo=UTC),
    ],
)
def test_it_passes_also_while_the_market_is_closed(desk, now):
    """Most owners have time for the installation at a weekend."""
    desk.clock.time = now
    assert desk.failures() == {}


# -- the computer -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "answer", "name", "said"),
    [
        ("python", (3, 11, 9), "python", "3.11"),
        ("python", (3, 15, 0), "python", "3.15"),
        ("package", PackageNotFoundError("MetaTrader5"), "python", "MetaTrader5"),
        ("free_bytes", 4.9e9, "disk", "4.9 GB"),
        ("clock_error", 2.5, "clock", "spieszy sie o 2.5 s"),
        ("clock_error", -40.0, "clock", "spoznia sie o 40.0 s"),
        ("clock_error", OSError("zaden serwer nie odpowiada"), "clock", "zaden serwer"),
        ("port_open", lambda port: port == 22345, "mcp_ports", "22345"),
        ("port_open", lambda port: port == 22346, "mcp_ports", "22346"),
        ("interactive", False, "session", "bez pulpitu"),
    ],
)
def test_one_fault_of_the_computer_fails_one_check(desk, question, answer, name, said):
    failed = desk.failures(**{question: answer})
    assert list(failed) == [name]
    assert said in failed[name]


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("python", (3, 12, 0)),
        ("python", (3, 14, 9)),
        ("free_bytes", 5.1e9),
        ("clock_error", 1.9),
        ("clock_error", -1.9),
    ],
)
def test_a_computer_that_is_just_good_enough_passes(desk, question, answer):
    assert desk.failures(**{question: answer}) == {}


def test_the_session_does_not_matter_outside_windows(desk):
    assert desk.checks(interactive=None)["session"].ok


def test_the_fullest_of_the_disks_counts(desk):
    asked = []

    def free(path: Path) -> float:
        asked.append(path)
        return 1e9 if path == desk.ctx.settings.data_dir else 80e9

    assert list(desk.failures(free_bytes=free)) == ["disk"]
    assert set(asked) == {desk.ctx.settings.data_dir, desk.ctx.state_dir}


def test_nothing_the_computer_does_can_stop_the_examination(desk):
    questions = ("python", "package", "free_bytes", "clock_error", "port_open", "interactive")
    failed = desk.failures(**dict.fromkeys(questions, RuntimeError("two\nlines")))
    assert set(failed) == {"python", "disk", "clock", "mcp_ports", "session"}
    assert all("RuntimeError: two lines" in detail for detail in failed.values())


# -- the program itself -------------------------------------------------------------------------


def test_the_limits_in_force_are_shown(desk):
    assert "0.25%" in desk.checks()["config"].detail


def test_a_journal_changed_behind_the_back_of_the_program_is_found(desk):
    for n in range(3):
        desk.ctx.db.log("test", "system", {"n": n}, now=NOW)
    assert "wpisow: 4" in desk.checks()["database"].detail
    with desk.ctx.db.write() as con:
        con.execute("DROP TRIGGER events_no_update")
        con.execute("UPDATE events SET payload = '{}' WHERE id = 2")
    detail = desk.failures()["database"]
    assert "wpis 2" in detail
    assert "JournalBroken" not in detail


@pytest.mark.parametrize(
    "damage", [lambda page: bytes(len(page)), lambda page: page.replace(b"system", b"SYSTEM")]
)
def test_a_damaged_database_is_found_and_the_copies_are_named(desk, damage):
    """The first damage stops the examination of the file with an error, the second one is reported by it."""
    db = desk.ctx.db
    for n in range(3):
        db.log("test", "system", {"n": n}, now=NOW)
    number = db.one("SELECT rootpage FROM sqlite_master WHERE name = 'events_kind'")["rootpage"]
    size = db.one("PRAGMA page_size")[0]
    db.close()
    with db.path.open("r+b") as file:
        file.seek((number - 1) * size)
        page = file.read(size)
        file.seek((number - 1) * size)
        file.write(damage(page))
    failed = desk.failures()
    assert list(failed) == ["database"]
    assert "uszkodzona" in failed["database"]
    assert str(desk.ctx.state_dir / "backup") in failed["database"]


def test_a_busy_database_is_not_called_damaged(desk):
    """Somebody could throw away a good journal for an old copy."""

    def busy(sql, *_):
        raise sqlite3.OperationalError("database is locked")

    desk.ctx.db.query = busy
    detail = desk.failures()["database"]
    assert "locked" in detail
    assert "uszkodzona" not in detail


SCORE = report.Score(
    start=date(2010, 1, 4), end=date(2023, 12, 29), trades=900, mean_r=0.05, std_r=1.5, cost_r=0.04,
    sharpe=0.8, t=2.4, profit_factor=1.1, win_rate=0.42, max_drawdown_r=20.0, positive_years=0.7,
)  # fmt: skip


def publish(
    desk: Desk, *verdicts: str, code: str | None = None, markets: Sequence[str] = ("XAUUSD",)
) -> Path:
    """The lab's report with one trial for every verdict."""
    trials = [
        report.Trial(
            id=f"noise-{n:04d}-gold", family="noise", params={}, group="GOLD", symbols=list(markets),
            research=SCORE, stressed_mean_r=0.03, deflated=0.5, holdout=SCORE, verdict=verdict, reasons=[],
        )
        for n, verdict in enumerate(verdicts)
    ]  # fmt: skip
    path = desk.ctx.settings.home / "research" / "results.json"
    published = report.LabReport(
        created=NOW, code=code or code_fingerprint(), data={}, trials_counted=len(trials), pbo=None,
        trials=trials, portfolios=[], curves=[], accounts=[], notes=[],
    )  # fmt: skip
    report.save(published, path)
    return path


def test_without_a_report_of_the_lab_nothing_may_trade_and_that_is_no_fault(desk):
    check = desk.checks()["strategies"]
    assert (check.ok, "brak raportu" in check.detail) == (True, True)


def test_approved_strategies_are_counted(desk):
    publish(desk, "APPROVED", "APPROVED", "EXPERIMENT", "REJECTED")
    check = desk.checks()["strategies"]
    assert check.ok
    assert "dopuszczone: 2, eksperymentalne: 1" in check.detail
    assert "uwaga" not in check.detail


def test_a_desk_that_would_only_watch_says_so(desk):
    """Without proof a strategy trades on the demo account only when experiments are switched on."""
    publish(desk, "EXPERIMENT")
    check = desk.checks()["strategies"]
    assert check.ok
    assert check.detail.startswith("uwaga")
    assert "desk experiments on" in check.detail
    switches.set_experiments(desk.ctx.db, True, actor="test", now=NOW)
    assert "uwaga" not in desk.checks()["strategies"].detail
    publish(desk, "REJECTED")
    assert desk.checks()["strategies"].detail.startswith("uwaga")


def test_strategies_changed_since_their_examination_may_not_trade(desk):
    publish(desk, "APPROVED", code="0123456789abcdef")
    failed = desk.failures()
    assert list(failed) == ["strategies"]
    assert "0123456789abcdef" in failed["strategies"]


@pytest.mark.parametrize("text", ["{", '{"created": 1}', "\x00\xff"])
def test_an_unreadable_report_is_a_fault(desk, text):
    publish(desk, "APPROVED").write_text(text, encoding="latin-1")
    failed = desk.failures()
    assert list(failed) == ["strategies"]
    assert "results.json" in failed["strategies"]


def test_a_calendar_that_runs_out_is_found_before_it_does(desk):
    assert "2027-12" in desk.checks()["calendar"].detail
    desk.clock.time = datetime(2027, 12, 20, 15, 0, tzinfo=UTC)
    failed = desk.failures()
    assert list(failed) == ["calendar"]
    assert "NFP" in failed["calendar"]


# -- the terminal and the account ---------------------------------------------------------------


def test_a_missing_terminal_is_told_once_and_the_rest_was_not_examined(desk):
    desk.api.start_error = -10005
    failed = desk.failures()
    assert set(failed) == {"terminal"} | ASK_THE_BROKER
    assert "zaloguj sie recznie" in failed["terminal"]
    assert not failed["terminal"].startswith("terminal:")  # the name of the check stands there already
    assert all("nie sprawdzono" in failed[name] for name in ASK_THE_BROKER)


def test_the_examination_works_without_a_broker(desk):
    found = {c.name: c for c in examine(desk.ctx, None, for_demo=False, probe=computer())}
    assert list(found) == NAMES
    assert {name for name, c in found.items() if not c.ok} == {"terminal"} | ASK_THE_BROKER


def test_nothing_the_broker_does_can_stop_the_examination(desk):
    class Broken:
        def __getattr__(self, name: str) -> object:
            raise ZeroDivisionError(name)

    failed = desk.failures(Broken())
    assert set(failed) == {"terminal"} | ASK_THE_BROKER
    assert "ZeroDivisionError" in failed["terminal"]


def test_a_terminal_that_breaks_half_way_fails_only_what_was_left(desk):
    broker = desk.broker()
    account = broker.account

    def last_answer():
        found = account()
        if broker.zone is not None:
            desk.api.kill()
        return found

    broker.account = last_answer
    failed = desk.failures(broker)
    assert {"terminal", "build", "account"}.isdisjoint(failed)
    assert {"symbols", "sizing", "history", "foreign_positions"} <= set(failed)


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"connected": False}, "serwerem brokera"),
        ({"trade_allowed": False}, "Algo Trading"),
        ({"tradeapi_disabled": True}, "Expert Advisors"),
    ],
)
def test_a_terminal_that_cannot_trade_is_found(desk, changes, said):
    desk.api.terminal |= changes
    failed = desk.failures()
    assert list(failed) == ["terminal"]
    assert said in failed["terminal"]


def test_an_old_terminal_is_found(desk):
    desk.api.terminal["build"] = 6379
    failed = desk.failures()
    assert list(failed) == ["build"]
    assert "6379" in failed["build"]
    desk.api.terminal["build"] = 6380
    assert desk.failures() == {}


@pytest.mark.parametrize("for_demo", [True, False])
@pytest.mark.parametrize("mode", ["REAL", "CONTEST"])
def test_any_account_but_a_demo_account_is_refused(desk, mode, for_demo):
    desk.api.account["trade_mode"] = CONSTANTS[f"ACCOUNT_TRADE_MODE_{mode}"]
    failed = desk.failures(for_demo=for_demo)
    assert list(failed) == ["account"]
    assert "***45" in failed["account"]


@pytest.mark.parametrize("kind", ["HEDGING", "NETTING"])
def test_the_owner_recognises_the_account_without_seeing_its_number(desk, kind):
    desk.api.account["margin_mode"] = CONSTANTS[f"ACCOUNT_MARGIN_MODE_RETAIL_{kind}"]
    detail = desk.checks()["account"].detail
    assert detail == f"konto demo ***45 (Broker-Demo), saldo 10000.00 USD, {kind.lower()}"


def test_an_account_that_programs_may_only_watch_is_found(desk):
    desk.api.account["trade_allowed"] = False  # logged in with the password of an investor
    assert list(desk.failures()) == ["account"]


def test_the_demo_account_has_to_be_chosen_before_orders_are_sent(desk):
    desk.configure("broker", login=0, server="")
    failed = desk.failures()
    assert list(failed) == ["login", "try_order"]
    assert "[broker]" in failed["login"]
    check = desk.checks(for_demo=False)["login"]
    assert check.ok
    assert check.detail.startswith("uwaga")


def test_an_account_without_its_server_is_only_half_chosen(desk):
    desk.configure("broker", server="")
    assert "server" in desk.failures(for_demo=False)["login"]


def test_a_terminal_with_another_account_is_told_by_the_terminal(desk):
    desk.api.account["login"] = 5_019_967
    failed = desk.failures()
    assert "***67" in failed["terminal"]
    assert "***45" in failed["terminal"]


@pytest.mark.parametrize(
    ("other", "shown"),
    [({"login": 5_019_967}, "***67 (Broker-Demo)"), ({"server": "Broker-Demo2"}, "***45 (Broker-Demo2)")],
)
def test_another_account_is_found_also_when_nobody_told_the_broker_which_one_was_chosen(desk, other, shown):
    desk.api.account |= other
    failed = desk.failures(Mt5Broker(BrokerSettings(), desk.clock, desk.api))
    assert failed == {"login": f"w terminalu jest rachunek {shown}, a wybrany to ***45 (Broker-Demo)"}


# -- the market ---------------------------------------------------------------------------------


def test_an_unknown_clock_of_the_server_is_told_once_and_does_not_hide_the_rest(desk):
    assert "NY+7" in desk.checks()["server_time"].detail
    desk.api.first_bar = NOW - timedelta(days=8)
    failed = desk.failures()
    assert list(failed) == ["server_time", "symbols", "sizing", "history", "foreign_positions"]
    assert "strefy czasowej" in failed.pop("server_time")
    assert set(failed.values()) == {"nie sprawdzono: nieznany czas serwera brokera"}


def test_a_broker_that_says_nothing_about_its_clock_has_not_passed(desk):
    class Silent:
        """Any other implementation of the interface, which does not ask for a zone."""

        def __init__(self, broker: Broker) -> None:
            self._broker = broker

        def __getattr__(self, name: str) -> object:
            if name == "zone":
                raise AttributeError(name)
            return getattr(self._broker, name)

    failed = desk.failures(Silent(desk.broker()))
    assert list(failed) == ["server_time"]
    assert "strefy" in failed["server_time"]


def test_gold_under_an_unknown_name_is_told(desk):
    desk.configure("symbols", XAUUSD="Zloto")
    desk.api.add("Zloto", 3600.0)
    assert "Zloto" in desk.checks()["symbols"].detail


def test_a_broker_without_gold_is_told(desk):
    desk.api.add("GOLD.x", 3600.0)
    desk.api.symbols["XAUUSD"]["trade_mode"] = desk.api.symbols["GOLD.x"]["trade_mode"] = 0
    failed = desk.failures()
    assert set(failed) == {"symbols", "history"}
    assert "[symbols]" in failed["symbols"]


def test_gold_chosen_by_hand_that_may_not_be_traded_is_told(desk):
    desk.configure("symbols", XAUUSD="XAUUSD")
    desk.api.symbols["XAUUSD"]["trade_mode"] = CONSTANTS["SYMBOL_TRADE_MODE_CLOSEONLY"]
    assert list(desk.failures()) == ["symbols"]


def test_the_smallest_position_is_compared_with_the_risk_limit(desk):
    """The stand-in's gold moves by one percent a day: a stop of 14.40 costs 14.40 dollars per ounce."""
    detail = desk.checks()["symbols"].detail
    assert "XAUUSD, najmniejsza pozycja 0.01 lota (1 oz)" in detail
    assert "ryzykuje 14.40 USD, a limit to 25.00 USD" in detail
    assert "uwaga" not in detail


def test_the_size_of_the_contract_counts(desk):
    desk.api.add("GOLD.mini", 3600.0, contract=10.0)
    detail = desk.checks()["symbols"].detail
    assert "GOLD.mini, najmniejsza pozycja 0.01 lota (0.1 oz)" in detail
    assert "ryzykuje 1.44 USD" in detail


def test_a_position_too_large_for_the_account_is_told_but_allowed(desk):
    """Trades with a smaller stop still fit, and the risk manager refuses the others one by one."""
    desk.api.account["balance"] = 1000.0
    check = desk.checks()["symbols"]
    assert check.ok
    assert check.detail.startswith("uwaga")
    assert "2.50 USD" in check.detail


def test_the_other_markets_of_the_strategies_are_compared_with_the_limit_too(desk):
    """The stand-in's prices move by one percent a day, so the typical stop is 0.4 percent."""
    publish(desk, "EXPERIMENT", markets=["SPXUSD", "XAUUSD", "NSXUSD", "GRXEUR"])
    desk.api.account["balance"] = 1000.0
    desk.api.add("GOLD.mini", 3600.0, contract=10.0)
    desk.api.add("US500", 6000.0, contract=10.0)
    desk.api.add("US100", 25_000.0, contract=10.0)
    check = desk.checks()["symbols"]
    assert check.ok
    assert check.detail.startswith("uwaga")
    assert "SPXUSD (US500) 2.40" in check.detail
    assert "za duzo na limit: NSXUSD (US100) 10.00" in check.detail
    assert "broker nie ma: GRXEUR" in check.detail
    assert "mniejszy kontrakt" in check.detail
    assert check.detail.count("GOLD.mini") == 1


def test_markets_of_strategies_that_will_not_trade_do_not_matter(desk):
    publish(desk, "REJECTED", markets=["SPXUSD", "GRXEUR"])
    detail = desk.checks()["symbols"].detail
    assert "uwaga" not in detail
    assert "SPXUSD" not in detail


def test_when_everything_fits_there_is_nothing_to_worry_about(desk):
    publish(desk, "EXPERIMENT", markets=["SPXUSD"])
    desk.api.add("US500", 6000.0, contract=10.0)
    detail = desk.checks()["symbols"].detail
    assert "SPXUSD (US500) 2.40" in detail
    assert "uwaga" not in detail


def test_a_market_without_history_is_no_reason_to_stop(desk):
    publish(desk, "EXPERIMENT", markets=["SPXUSD"])
    desk.api.add("US500", 6000.0)
    read = desk.api.copy_rates_range

    def ask(symbol, *args):
        return desk.api._fail(-1) if symbol == "US500" else read(symbol, *args)

    desk.api.copy_rates_range = ask
    check = desk.checks()["symbols"]
    assert check.ok
    assert check.detail.startswith("uwaga")
    assert "nie wiadomo: SPXUSD" in check.detail


@pytest.mark.parametrize("for_demo", [False, True])
def test_the_limit_is_counted_from_the_part_that_the_desk_has(desk, for_demo):
    def limit() -> str:
        return desk.checks(for_demo=for_demo)["symbols"].detail

    assert "25.00 USD" in limit()  # all of the account
    desk.configure("risk", capital=1000.0)
    assert "2.50 USD" in limit()
    assert "pomoze mniejszy kontrakt albo wieksze capital w desk.toml" in limit()
    desk.configure("risk", capital=50_000.0)
    assert "25.00 USD" in limit()  # there is no more than the account has
    desk.api.account["balance"] = 1000.0
    assert "2.50 USD" in limit()
    assert "pomoze mniejszy kontrakt albo wieksze saldo konta demo" in limit()


def test_the_part_of_the_account_is_named(desk):
    assert "gra" not in desk.checks()["account"].detail
    desk.configure("risk", capital=1000.0)
    detail = desk.checks()["account"].detail
    assert detail.startswith("konto demo")
    assert detail.endswith("saldo 10000.00 USD, hedging, system gra kwota 1000.00")
    desk.configure("risk", capital=50_000.0)
    check = desk.checks()["account"]
    assert check.ok
    assert check.detail.startswith("uwaga: konto demo")
    assert check.detail.endswith("mniej niz capital w desk.toml (50000.00), wiec system gra caloscia")


@pytest.mark.parametrize(
    ("share", "said"),
    [(0.1, "360.00 zamiast 3600.00"), (0.94, "XAUUSD"), (0.96, ""), (1.04, ""), (1.06, "XAUUSD")],
)
def test_amounts_may_differ_from_the_calculator_of_the_broker_by_five_percent(desk, share, said):
    class Credulous(Mt5Broker):
        """Believes the table of the broker, in which the value of a tick is wrong."""

        def spec(self, symbol: str) -> SymbolSpec:
            spec = super().spec(symbol)
            return replace(spec, tick_value_loss=spec.tick_value_loss * share)

    failed = desk.failures(Credulous(desk.ctx.settings.broker, desk.clock, desk.api))
    assert list(failed) == (["sizing"] if said else [])
    assert said in failed.get("sizing", "")


def test_sales_are_calculated_too(desk):
    class Lopsided(Mt5Broker):
        def loss(self, symbol: str, side: Side, volume: float, entry: float, stop: float) -> float:
            return super().loss(symbol, side, volume, entry, stop) * (2 if side is Side.SHORT else 1)

    failed = desk.failures(Lopsided(desk.ctx.settings.broker, desk.clock, desk.api))
    assert list(failed) == ["sizing"]


def test_amounts_are_not_called_right_when_there_was_nothing_to_compare(desk):
    for symbol in desk.api.symbols.values():
        symbol["trade_mode"] = CONSTANTS["SYMBOL_TRADE_MODE_DISABLED"]
    assert set(desk.failures()) == {"symbols", "sizing", "history"}


def test_every_market_that_would_be_traded_is_calculated(desk):
    detail = desk.checks()["sizing"].detail
    assert "XAUUSD" in detail
    assert "EURUSD" in detail


@pytest.mark.parametrize(("days", "found"), [(71, 71), (199, 197)])  # the longer one begins at a weekend
def test_a_short_history_tells_how_to_lengthen_it(desk, days, found):
    desk.api.first_bar = NOW - timedelta(days=days)
    failed = desk.failures()
    assert list(failed) == ["history"]
    assert f"{found} dni" in failed["history"]
    assert "Max. bars in chart" in failed["history"]
    assert desk.clock.time - NOW < timedelta(seconds=30)  # it does not wait for every missing month


def test_two_hundred_days_of_history_are_enough(desk):
    desk.api.first_bar = NOW - timedelta(days=200)
    assert desk.failures() == {}


def keep_minutes(desk: Desk, days: int) -> None:
    """Minute bars for so many days only. Like the real terminal it can refuse questions about others."""
    whole, first = desk.api.copy_rates_range, int((NOW - timedelta(days=days)).timestamp())

    def strict(symbol, timeframe, since, until):
        if timeframe != CONSTANTS["TIMEFRAME_M1"]:
            return whole(symbol, timeframe, since, until)
        return whole(symbol, timeframe, max(since, first), until) if until >= first else desk.api._fail(-1)

    desk.api.copy_rates_range = strict


def test_a_broker_that_refuses_old_bars_is_asked_only_as_far_as_it_answers(desk):
    keep_minutes(desk, 98)
    failed = desk.failures()
    assert list(failed) == ["history"]
    assert "98 dni" in failed["history"]
    assert "-1" in failed["history"]


def test_no_typical_stop_is_made_up_from_a_few_days(desk):
    keep_minutes(desk, 10)
    failed = desk.failures()
    assert list(failed) == ["symbols", "history"]
    assert "za krotka historia" in failed["symbols"]


def test_a_history_with_holes_is_found(desk):
    whole = random_market(days=230, start=NOW - timedelta(days=230))

    def without(until: datetime) -> dict[str, str]:
        """Nothing from the middle of Wednesday, 12 August, until this moment."""
        hole = pl.col("t").is_between(datetime(2026, 8, 12, 15, tzinfo=UTC), until)
        desk.api.history("XAUUSD", whole.filter(~hole))
        return desk.failures()

    assert without(datetime(2026, 8, 18, 15, tzinfo=UTC)) == {}  # three sessions, like local holidays
    failed = without(datetime(2026, 8, 19, 15, tzinfo=UTC))
    assert list(failed) == ["history"]
    assert "brakuje 4 sesji, pierwsza to 2026-08-13" in failed["history"]


# -- positions ----------------------------------------------------------------------------------


def buy(desk: Desk, name: str, magic: int | None = None) -> int:
    broker = desk.broker()
    broker.connect()
    magic = desk.ctx.settings.broker.magic if magic is None else magic
    wanted = {"price": broker.quote("EURUSD").ask, "expires": desk.ctx.clock.now()}
    result = broker.send(OrderRequest(name, "EURUSD", Side.LONG, 0.01, 1.07, 0.0, 10, magic, **wanted))
    return result.order


def test_a_position_opened_by_a_person_is_found(desk):
    buy(desk, "reka", magic=0)
    failed = desk.failures()
    assert list(failed) == ["foreign_positions"]
    assert "EURUSD 0.01" in failed["foreign_positions"]
    check = desk.checks(for_demo=False)["foreign_positions"]
    assert check.ok
    assert check.detail.startswith("uwaga")


@pytest.mark.parametrize("state", ["SENT", "UNKNOWN", "OPEN", "CLOSING"])
def test_positions_of_the_desk_are_known_by_their_order_even_before_they_are_confirmed(desk, state):
    name = intent(desk.ctx.db, mode="DEMO", symbol="EURUSD", state=state)
    buy(desk, name)
    assert desk.failures() == {}


def test_a_position_is_known_by_its_number_when_the_broker_has_changed_the_comment(desk):
    ticket = buy(desk, "zmieniony")
    intent(desk.ctx.db, mode="DEMO", symbol="EURUSD", position_ticket=ticket)
    assert desk.failures() == {}


@pytest.mark.parametrize("more", [{"mode": "DRY_RUN"}, {"mode": "DEMO", "state": "CLOSED"}])
def test_a_position_that_the_journal_does_not_expect_is_foreign(desk, more):
    """Our own stamp is not enough: a simulated or finished trade has no position at the broker."""
    buy(desk, intent(desk.ctx.db, symbol="EURUSD", **more))
    assert list(desk.failures()) == ["foreign_positions"]


# -- the trial order ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "done",
    ["", switches.mark(5_019_967, SERVER), switches.mark(LOGIN + 100, SERVER), switches.mark(LOGIN, "Demo2")],
)
def test_without_a_trial_order_on_this_account_there_is_no_demo_mode(desk, done):
    desk.ctx.db.set_control(tryout.KEY, done, actor="cli", now=NOW, reason="proba")
    failed = desk.failures()
    assert list(failed) == ["try_order"]
    assert "desk try-order" in failed["try_order"]
    check = desk.checks(for_demo=False)["try_order"]
    assert check.ok
    assert check.detail.startswith("uwaga")
    assert "desk try-order" in check.detail


# -- the rest -----------------------------------------------------------------------------------


def test_agents_need_a_key_or_have_to_be_switched_off(desk):
    desk.ctx = replace(desk.ctx, secrets=replace(desk.ctx.secrets, anthropic_api_key=""))
    failed = desk.failures()
    assert list(failed) == ["ai"]
    assert "ANTHROPIC_API_KEY" in failed["ai"]
    desk.configure("ai", enabled=False)
    assert desk.failures() == {}


def test_the_key_is_tried_on_the_model_of_every_role(desk):
    asked = []
    desk.configure("ai", auditor="claude-sonnet-5-6")
    check = desk.checks(models=lambda key, names: asked.append((key, set(names))))["ai"]
    assert asked == [(SECRETS[0], {"claude-opus-5-6", "claude-sonnet-5-6"})]
    assert check.ok
    assert "0.50 USD dziennie" in check.detail
    assert "uwaga" not in check.detail


@pytest.mark.parametrize("reason", ["auth", "billing", "request", "no_price", "spend_limit"])
def test_a_key_that_does_not_work_is_a_fault(desk, reason):
    failed = desk.failures(models=AiUnavailable(reason, "HTTP 401"))
    assert list(failed) == ["ai"]
    assert "HTTP 401" in failed["ai"]
    assert "enabled = false" in failed["ai"]


@pytest.mark.parametrize("reason", ["connection", "timeout", "overloaded", "server", "rate_limit"])
def test_a_service_that_is_down_for_a_moment_does_not_stop_the_desk(desk, reason):
    """The desk trades without the models as well, so this must not be in the way of the demo mode."""
    check = desk.checks(models=AiUnavailable(reason, "ConnectError"))["ai"]
    assert check.ok
    assert check.detail.startswith("uwaga")


def test_a_key_with_signs_that_no_key_has_is_not_sent_anywhere(desk):
    desk.ctx = replace(desk.ctx, secrets=replace(desk.ctx.secrets, anthropic_api_key="sk-ant secret"))
    asked = []
    [detail] = desk.failures(models=lambda *question: asked.append(question)).values()
    assert "niedozwolone znaki" in detail
    assert asked == []


def test_the_probe_asks_the_service_about_the_models(monkeypatch):
    claude = Claude(error(401, "authentication_error", "invalid x-api-key"))
    ways = {False: claude.http}  # the key must not follow a redirection to another address
    monkeypatch.setattr("anthropic.DefaultHttpxClient", lambda follow_redirects: ways[follow_redirects])
    with pytest.raises(AiUnavailable) as failed:
        Probe().models(SECRETS[0], ["claude-opus-5-6"])
    assert failed.value.reason == "auth"
    assert [str(r.url) for r in claude.requests] == ["https://api.anthropic.com/v1/models/claude-opus-5-6"]


@pytest.mark.parametrize(
    ("missing", "said"), [("alert_url", "DESK_ALERT_URL"), ("ping_url", "DESK_PING_URL")]
)
def test_a_desk_that_cannot_call_for_help_says_so(desk, missing, said):
    assert "uwaga" not in desk.checks()["alerts"].detail
    desk.ctx = replace(desk.ctx, secrets=replace(desk.ctx.secrets, **{missing: ""}))
    check = desk.checks()["alerts"]
    assert check.ok
    assert check.detail.startswith("uwaga")
    assert said in check.detail


# -- the questions to a real computer -----------------------------------------------------------


def test_free_space_is_measured_also_where_nothing_exists_yet(tmp_path):
    assert Probe().free_bytes(tmp_path / "data" / "bars") > 0


def test_a_disk_that_is_not_there_is_named(monkeypatch):
    """Like E: in Windows without the disk, where the system's own error does not say what is missing."""

    def usage(path: Path) -> None:
        raise FileNotFoundError("[WinError 3] The system cannot find the path specified")

    monkeypatch.setattr(Path, "exists", lambda path: False)
    monkeypatch.setattr(shutil, "disk_usage", usage)
    with pytest.raises(OSError, match="nowhere"):
        Probe().free_bytes(Path("/nowhere/data"))


def test_a_port_is_open_while_somebody_listens():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert Probe().port_open(port) is True
    assert Probe().port_open(port) is False


def test_windows_gets_the_two_seconds_it_can_need_to_call_a_port_closed(monkeypatch):
    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        raise ConnectionRefusedError if timeout > 3 else TimeoutError("timed out")

    monkeypatch.setattr(socket, "create_connection", connect)
    assert Probe().port_open(22346) is False


@pytest.mark.parametrize("trouble", [TimeoutError("timed out"), OSError(24, "Too many open files")])
def test_a_port_that_gives_no_clear_answer_is_not_called_closed(desk, monkeypatch, trouble):
    def connect(*_: object, **__: object) -> socket.socket:
        raise trouble

    monkeypatch.setattr(socket, "create_connection", connect)
    assert "nie udalo sie sprawdzic" in desk.failures(port_open=Probe().port_open)["mcp_ports"]


def test_versions_are_those_of_the_running_program():
    assert Probe().python() == sys.version_info[:3]
    assert Probe().package("pytest") == pytest.__version__
    with pytest.raises(PackageNotFoundError):
        Probe().package("desk-does-not-exist")


def test_a_session_is_only_a_question_on_windows():
    assert isinstance(Probe().interactive(), bool) is (sys.platform == "win32")


def windows(monkeypatch: pytest.MonkeyPatch, session: int | None) -> None:
    """The one function of Windows that is asked: it puts the session into its second argument."""

    def answer(process, place):
        assert process == os.getpid()
        if session is not None:
            place._obj.value = session
        return session is not None

    system = SimpleNamespace(kernel32=SimpleNamespace(ProcessIdToSessionId=answer))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", system, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda: OSError("odmowa"), raising=False)


@pytest.mark.parametrize(("session", "interactive"), [(0, False), (1, True), (3, True)])
def test_only_session_zero_has_no_desktop(monkeypatch, session, interactive):
    windows(monkeypatch, session)
    assert Probe().interactive() is interactive


def test_a_session_that_windows_does_not_tell_is_not_guessed(monkeypatch):
    windows(monkeypatch, None)
    with pytest.raises(OSError, match="odmowa"):
        Probe().interactive()


@contextmanager
def time_server(ahead: float, change: Callable[[bytes], bytes] = bytes) -> Iterator[tuple[str, int]]:
    """A server on this computer whose clock runs ahead of `NOW`, for one question."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as line:
        line.bind(("127.0.0.1", 0))
        line.settimeout(5)

        def answer() -> None:
            question, caller = line.recvfrom(1024)
            if len(question) != 48 or question[0] != 0x23:  # version 4, from a client
                return
            seconds, fraction = divmod(NOW.timestamp() + ahead + 2_208_988_800, 1)
            stamp = struct.pack("!II", int(seconds), int(fraction * 2**32))
            line.sendto(change(b"\x24\x02" + bytes(22) + question[40:48] + stamp + stamp), caller)

        thread = threading.Thread(target=answer)
        thread.start()
        yield line.getsockname()
        thread.join()


@pytest.mark.parametrize("ahead", [0.0, 7.25, -3600.0])
def test_the_clock_of_the_computer_is_compared_with_a_time_server(monkeypatch, ahead):
    with time_server(ahead) as address:
        monkeypatch.setattr(doctor, "_TIME_SERVERS", (address,))
        assert Probe().clock_error(ManualClock(NOW)) == pytest.approx(-ahead, abs=1e-3)


def test_a_slow_line_is_not_an_error_of_the_clock(monkeypatch):
    clock = ManualClock(NOW)

    def slowly(answer: bytes) -> bytes:
        clock.advance(seconds=2)  # one to the server and one back
        return answer

    with time_server(1.0, slowly) as address:
        monkeypatch.setattr(doctor, "_TIME_SERVERS", (address,))
        assert Probe().clock_error(clock) == pytest.approx(0.0, abs=1e-3)


@pytest.mark.parametrize(
    "change",
    [
        lambda answer: answer[:20],
        lambda answer: answer[:44],
        lambda answer: answer[:24] + bytes(8) + answer[32:],  # the answer to another question
        lambda answer: b"\xe4" + answer[1:],  # a server that has lost the time itself and says so
        lambda answer: answer[:1] + b"\x00" + answer[2:],  # "go away"
        lambda answer: answer[:1] + b"\x10" + answer[2:],  # one that is itself not synchronised
        lambda answer: answer[:40] + bytes(8),  # a server that does not know the time
    ],
)
def test_a_useless_answer_is_not_a_time_and_the_next_server_is_asked(monkeypatch, change):
    clock = ManualClock(NOW)
    with time_server(5.0, change) as useless:
        monkeypatch.setattr(doctor, "_TIME_SERVERS", (useless,))
        with pytest.raises(OSError, match="UDP 123"):
            Probe().clock_error(clock)
    with time_server(5.0, change) as useless, time_server(1.0) as good:
        monkeypatch.setattr(doctor, "_TIME_SERVERS", (useless, good))
        assert Probe().clock_error(clock) == pytest.approx(-1.0, abs=1e-3)
