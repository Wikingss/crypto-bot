"""The examination before the desk may trade, on a real context and the stand-in for MetaTrader."""

import ctypes
import os
import re
import shutil
import socket
import sqlite3
import struct
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from desk import board, doctor, registry, riskbook, switches, tryout
from desk.ai.client import AiUnavailable
from desk.broker.base import Broker
from desk.broker.mt5 import Mt5Broker
from desk.config import BrokerSettings
from desk.context import Context, open_context
from desk.data.histdata import SpreadProfile, with_modelled_ask
from desk.doctor import Probe, examine
from desk.domain import Check, Mode, OrderRequest, Side, SymbolSpec
from desk.lab import report, stops
from desk.lab.universe import Unit, trials
from desk.risk import RISKY, RiskLimits
from tests import wishes
from tests.ai.doubles import Claude, error
from tests.broker.fake_mt5 import CONSTANTS, FakeMt5, ManualClock
from tests.factories import intent
from tests.quant.market import random_market
from tests.test_trader import Rig, T, at, owes
from tests.wishes import Wish, study, trial

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
NAMES = [
    "python", "config", "disk", "database", "strategies", "calendar", "clock", "terminal", "build", "account",
    "login", "server_time", "symbols", "spreads", "sizing", "history", "foreign_positions", "try_order",
    "mcp_ports", "session", "ai", "alerts",
]  # fmt: skip
#: Checks that ask the broker and come after the connection itself.
ASK_THE_BROKER = {
    "build", "account", "login", "server_time", "symbols", "spreads", "sizing", "history",
    "foreign_positions",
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

    def __init__(self, ctx: Context, clock: ManualClock, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ctx, self.clock, self.api, self.monkeypatch = ctx, clock, FakeMt5(clock), monkeypatch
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
        yield Desk(ctx, clock, monkeypatch)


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


def test_the_risky_mode_is_told_before_the_demo_begins(desk):
    desk.configure("risk", **RISKY, risky=True)
    check = desk.checks()["config"]
    assert check.ok
    assert check.detail == (
        "uwaga: TRYB RYZYKOWNY: 10.00% na transakcje, najwyzej 30.0% straty dziennie, zadna strata"
        " od szczytu go nie zatrzyma, wiec moze przepasc cale konto"
    )
    desk.configure("risk", drawdown=0.6)
    assert desk.checks()["config"].detail.endswith("30.0% straty dziennie i 60% od szczytu")


def test_a_market_whose_smallest_position_blocks_too_much_money_does_not_fit(desk):
    """With high stakes the margin decides: at 1:20 one lot of an index for 26 000 costs 1300 dollars."""
    publish(desk, "EXPERIMENT", markets=["SPXUSD"])
    measured(desk, SPXUSD=[0.01, 0.01])
    desk.api.add("US500", 26_000.0, contract=100.0)  # from 0.01 lot
    desk.api.account["balance"] = 1000.0
    desk.configure("risk", **RISKY, risky=True)
    detail = desk.checks()["symbols"].detail
    assert "miesci sie w nim: SPXUSD (US500) 0% sygnalow" in detail
    assert "za duzy depozyt za najmniejsza pozycje (dozwolone 900.00): SPXUSD (US500) 1" in detail
    desk.api.account["balance"] = 1500.0
    assert "depozyt" not in desk.checks()["symbols"].detail
    desk.configure("risk", capital=1000.0)  # the other 500 dollars are not the desk's
    assert "(dozwolone 900.00)" in desk.checks()["symbols"].detail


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


def publish(
    desk: Desk, *verdicts: str, code: str | None = None, markets: Sequence[str] = ("XAUUSD",)
) -> Path:
    """The lab's report with one strategy for every verdict. All strategies are in these markets."""
    units = tuple(Unit(market, Wish()) for market in markets)
    listed = [replace(t, units=units) for t in trials()]
    desk.monkeypatch.setattr(registry, "trials", lambda: listed)
    given = dict(zip(listed, verdicts, strict=False))
    path = desk.ctx.settings.home / "research" / "results.json"
    report.save(study(given, created=NOW, code=code), path)
    return path


def measured(
    desk: Desk, *, code: str | None = None, paid: dict[str, list[float]] | None = None, **found: list[float]
) -> None:
    """The lab's stops beside its report, see `tests.wishes.measured`."""
    wishes.measured(desk.ctx.settings.home, code=code, paid=paid, **found)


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


def test_a_study_that_the_register_refuses_is_a_fault(desk, monkeypatch):
    """The trader goes on with the results it had, so nothing in this file may be counted."""
    path = publish(desk, "REJECTED", "EXPERIMENT")
    text = path.read_text("utf-8")
    path.write_text(text.replace('"REJECTED"', '"APPROVED"'), encoding="utf-8")
    failed = desk.failures()
    assert list(failed) == ["strategies"]
    assert f"nie wynika z liczb, ktore stoja obok niej: {trials()[0].id}" in failed["strategies"]
    assert "przywroc" in failed["strategies"]
    path.write_text(text, encoding="utf-8")
    assert desk.failures() == {}
    monkeypatch.setattr(registry, "trials", lambda: trials()[1:])
    assert "spoza listy" in desk.failures()["strategies"]


def test_a_calendar_that_runs_out_is_found_before_it_does(desk):
    known = desk.checks()["calendar"].detail
    assert "2027-11-17" in known  # the last meeting of the Fed on the list, although others are known longer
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
    assert list(failed) == ["server_time", "symbols", "spreads", "sizing", "history", "foreign_positions"]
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


def test_the_smallest_position_and_the_limit_are_named(desk):
    detail = desk.checks()["symbols"].detail
    assert detail == "zloto to XAUUSD, najmniejsza pozycja 0.01 lota (1 oz), limit na transakcje 25.00 USD"
    desk.api.add("GOLD.mini", 3600.0, contract=10.0)
    assert "GOLD.mini, najmniejsza pozycja 0.01 lota (0.1 oz)" in desk.checks()["symbols"].detail


def small_contracts(desk: Desk) -> None:
    """Positions from ten cents a dollar or point, and 2.50 for a trade: stops up to 25 dollars or points.

    The stand-in's prices swing by one percent a day, so that is 0.69 of the daily range of gold, 0.42 of
    the S&P 500 and 0.1 of the Nasdaq.
    """
    desk.api.account["balance"] = 1000.0
    for name, price in {"GOLD.mini": 3600.0, "US500": 6000.0, "US100": 25_000.0}.items():
        desk.api.add(name, price, contract=10.0)


def test_the_share_of_the_studied_signals_that_fits_is_told_for_every_market(desk):
    publish(desk, "EXPERIMENT", markets=["SPXUSD", "XAUUSD", "NSXUSD", "GRXEUR"])
    measured(desk, SPXUSD=[0.2, 0.4, 0.45], XAUUSD=[0.1, 0.6], NSXUSD=[0.08, 0.28], GRXEUR=[0.4, 0.4])
    small_contracts(desk)
    check = desk.checks()["symbols"]
    assert check.ok
    assert check.detail == (
        "uwaga: zloto to GOLD.mini, najmniejsza pozycja 0.01 lota (0.1 oz), limit na transakcje 2.50 USD;"
        " przy obecnej zmiennosci miesci sie w nim: zloto 100% sygnalow, SPXUSD (US500) 67%,"
        " NSXUSD (US100) 10%, razem co najmniej 18 sygnalow miesiecznie; reszta bedzie odrzucana,"
        " pomoze mniejszy kontrakt albo wieksze saldo konta demo; broker nie ma: GRXEUR"
    )


@pytest.mark.parametrize(
    ("widest", "share", "worth_a_look"),
    [(0.4, 100, False), (0.633, 50, False), (0.74, 40, False), (0.76, 39, True), (9.0, 2, True)],
)
def test_about_half_of_the_signals_is_nothing_to_worry_about(desk, widest, share, worth_a_look):
    publish(desk, "EXPERIMENT", markets=["SPXUSD"])
    measured(desk, SPXUSD=[0.2, widest])
    small_contracts(desk)
    detail = desk.checks()["symbols"].detail
    assert f"SPXUSD (US500) {share}% sygnalow" in detail
    assert detail.startswith("uwaga") == ("bedzie odrzucana" in detail) == worth_a_look


def test_the_strategies_of_one_market_count_together(desk):
    publish(desk, "APPROVED", "REJECTED", "EXPERIMENT")
    measured(desk, XAUUSD=[0.4, 0.4])
    path = desk.ctx.settings.home / "research" / "stops.json"
    known = stops.Stops.model_validate_json(path.read_text("utf-8"))
    far = known.signals[1].model_copy(update={"monthly": 30.0, "stops": [0.9, 0.9]})
    report.save(known.model_copy(update={"signals": [known.signals[0], far]}), path)
    small_contracts(desk)
    detail = desk.checks()["symbols"].detail
    assert "zloto 25% sygnalow, razem okolo 10 sygnalow miesiecznie" in detail


@pytest.mark.parametrize(
    ("closest", "said"),
    [
        (0.69, "zloto 0% sygnalow, razem mniej niz dwa sygnaly miesiecznie; reszta bedzie odrzucana"),
        (0.7, "zloto 0% sygnalow, wiec system nie zawrze zadnej transakcji; pomoze"),
    ],
)
def test_a_desk_that_cannot_trade_says_so_and_what_helps(desk, closest, said):
    publish(desk, "EXPERIMENT")
    measured(desk, XAUUSD=[closest, 9.0])
    small_contracts(desk)
    check = desk.checks()["symbols"]
    assert check.ok
    assert check.detail.startswith("uwaga")
    assert said in check.detail
    assert "pomoze mniejszy kontrakt albo wieksze saldo konta demo" in check.detail


def test_nothing_is_concluded_from_the_other_markets_while_one_does_not_answer(desk):
    """Gold does not fit, but the index would, and its history may only be on its way."""
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "SPXUSD"])
    measured(desk, XAUUSD=[0.7, 9.0], SPXUSD=[0.1, 0.1])
    small_contracts(desk)
    assert "SPXUSD (US500) 100%" in desk.checks()["symbols"].detail
    keep_minutes(desk, -1, "US500")
    detail = desk.checks()["symbols"].detail
    assert "zloto 0% sygnalow; pomoze mniejszy kontrakt" in detail
    assert "nie wiadomo: SPXUSD (swiece US500" in detail
    assert "nie zawrze" not in detail


def test_a_sum_without_all_the_markets_is_not_called_the_whole(desk):
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "SPXUSD"])
    measured(desk, XAUUSD=[0.1, 0.1], SPXUSD=[0.1, 0.1])
    small_contracts(desk)
    assert "SPXUSD (US500) 100%, razem okolo 20 sygnalow miesiecznie" in desk.checks()["symbols"].detail
    keep_minutes(desk, -1, "US500")
    assert "zloto 100% sygnalow, razem co najmniej 10 sygnalow" in desk.checks()["symbols"].detail


def test_a_market_that_the_broker_calls_by_another_name_may_be_the_one_that_fits(desk):
    """Nobody should change the broker before the name has been typed in."""
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "GRXEUR"])
    measured(desk, XAUUSD=[0.7, 9.0], GRXEUR=[0.1, 0.1])
    small_contracts(desk)
    detail = desk.checks()["symbols"].detail
    assert "zloto 0% sygnalow; pomoze mniejszy kontrakt" in detail
    assert detail.endswith("broker nie ma: GRXEUR")
    desk.api.add("Niemcy", 24_000.0, contract=1.0, profit="EUR")
    desk.configure("symbols", GRXEUR="Niemcy")
    assert "GRXEUR (Niemcy) 100%, razem okolo 10 sygnalow" in desk.checks()["symbols"].detail


@pytest.mark.parametrize("code", ["inny", None])
def test_a_measurement_that_does_not_fit_the_study_tells_nothing(desk, code):
    """Neither one of another study nor one that is not there. What the broker lacks is known all the same."""
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "GRXEUR"])
    if code:
        measured(desk, code=code, XAUUSD=[0.4, 0.4])
    small_contracts(desk)
    detail = desk.checks()["symbols"].detail
    assert "sygnal" not in detail
    assert detail.startswith("uwaga")
    assert detail.endswith("limit na transakcje 2.50 USD; broker nie ma: GRXEUR")


def test_the_published_study_judges_a_broker_of_the_guide_in_a_wild_month(desk):
    """With the daily ranges of November 2026 a usual stop was too wide for 2.50 USD in every market. Some of
    the studied signals fit all the same, unless the smallest positions are ten times as large.
    """
    home = desk.ctx.settings.home / "research"
    home.mkdir()
    for name in ("results.json", "stops.json"):
        shutil.copy(Path(__file__).parents[1] / "research" / name, home / name)
    desk.api.account["balance"] = 1000.0
    names = {"XAUUSD": "XAUUSD", "SPXUSD": "US500", "NSXUSD": "US100", "GRXEUR": "DE40"}
    ranges = {"XAUUSD": 93.8, "SPXUSD": 139.0, "NSXUSD": 858.0, "GRXEUR": 491.0}

    def told(contract: float) -> str:
        for market, symbol in names.items():  # the stand-in's prices swing by one percent a day
            profit = "EUR" if market == "GRXEUR" else "USD"
            desk.api.add(symbol, 100 * ranges[market], contract=contract, profit=profit)
        return desk.checks()["symbols"].detail

    small, usual = told(10.0), told(100.0)
    assert "zloto 50% sygnalow, SPXUSD (US500) 10%, NSXUSD (US100) 0%, GRXEUR (DE40) 0%" in small
    assert "razem okolo 14 sygnalow miesiecznie" in small
    assert "system nie zawrze zadnej transakcji" in usual


def test_markets_of_strategies_that_will_not_trade_do_not_matter(desk):
    publish(desk, "REJECTED", markets=["SPXUSD", "GRXEUR"])
    measured(desk)
    detail = desk.checks()["symbols"].detail
    assert detail.endswith("limit na transakcje 25.00 USD")


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (lambda api, bars: api._fail(-1), "swiece US500: terminal nie odpowiada"),
        (lambda api, bars: bars[:0], "US500: brak swiec minutowych)"),
    ],
    ids=["an error", "nothing"],
)
def test_a_market_without_history_is_no_reason_to_stop(desk, answer, said):
    publish(desk, "EXPERIMENT", markets=["SPXUSD"])
    measured(desk, SPXUSD=[0.4, 0.4])
    desk.api.add("US500", 6000.0)
    read = desk.api.copy_rates_range

    def ask(symbol, *args):
        bars = read(symbol, *args)
        return answer(desk.api, bars) if symbol == "US500" else bars

    desk.api.copy_rates_range = ask
    found = desk.checks()
    assert found["symbols"].ok
    assert found["symbols"].detail.startswith("uwaga")
    assert f"nie wiadomo: SPXUSD ({said}" in found["symbols"].detail
    assert "miesiecznie" not in found["symbols"].detail
    assert (found["spreads"].ok, found["spreads"].detail) == (True, "nie ma czego porownac z badaniem")


def test_a_market_chosen_by_hand_that_may_not_be_traded_is_told(desk):
    publish(desk, "EXPERIMENT", markets=["SPXUSD"])
    measured(desk, SPXUSD=[0.4, 0.4])
    desk.api.add("US500", 6000.0)
    desk.configure("symbols", SPXUSD="US500")
    desk.api.symbols["US500"]["trade_mode"] = CONSTANTS["SYMBOL_TRADE_MODE_CLOSEONLY"]
    detail = desk.checks()["symbols"].detail
    assert "nie wiadomo: SPXUSD (US500: broker nie pozwala teraz otwierac pozycji)" in detail


@pytest.mark.parametrize("for_demo", [False, True])
def test_the_limit_is_counted_from_the_part_that_the_desk_has(desk, for_demo):
    def limit() -> str:
        return desk.checks(for_demo=for_demo)["symbols"].detail

    publish(desk, "EXPERIMENT")
    measured(desk, XAUUSD=[0.6, 0.6])
    assert "25.00 USD" in limit()  # all of the account
    desk.configure("risk", capital=1000.0)
    assert "2.50 USD" in limit()
    assert "pomoze mniejszy kontrakt albo wieksze capital w desk.toml" in limit()
    desk.configure("risk", capital=50_000.0)
    assert "25.00 USD" in limit()  # there is no more than the account has
    desk.api.account["balance"] = 1000.0
    assert "2.50 USD" in limit()
    assert "pomoze mniejszy kontrakt albo wieksze saldo konta demo" in limit()


def test_the_usual_spread_stands_beside_the_one_that_the_study_paid(desk):
    publish(desk, "EXPERIMENT", markets=["SPXUSD", "XAUUSD", "GRXEUR"])
    measured(desk, paid={"XAUUSD": [1.5] * 24, "SPXUSD": [1.0] * 24, "GRXEUR": [1.0] * 24})
    desk.api.add("US500", 6000.0, spread=50)
    check = desk.checks()["spreads"]
    assert check.ok
    assert check.detail == (
        "zwykly spread, a w nawiasie ten z badania: zloto 0.18 (0.54), SPXUSD (US500) 0.5 (0.6)"
    )


@pytest.mark.parametrize(("points", "dear"), [(107, False), (109, True), (144, True)])
def test_a_broker_that_takes_more_than_twice_as_much_is_told_with_both_numbers(desk, points, dear):
    """The desk compares a spread with the usual one of the same broker, so it would never notice."""
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "SPXUSD"])
    measured(desk, paid={"XAUUSD": [1.5] * 24, "SPXUSD": [1.0] * 24})
    desk.api.add("XAUUSD", 3600.0, spread=points)
    desk.api.add("US500", 6000.0, spread=50)
    check = desk.checks()["spreads"]
    assert check.ok
    if dear:
        assert check.detail == (
            "uwaga: spread jest zwykle ponad dwa razy wiekszy niz w badaniu:"
            f" zloto {points / 100:.2f} zamiast 0.54; koszty moga zjesc caly wynik, poszukaj tanszego brokera"
        )
    else:
        assert check.detail.startswith("zwykly spread")


def test_every_market_in_which_the_broker_is_dear_is_named(desk):
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "SPXUSD"])
    measured(desk, paid={"XAUUSD": [1.5] * 24, "SPXUSD": [1.0] * 24})
    desk.api.add("XAUUSD", 3600.0, spread=144)
    desk.api.add("US500", 6000.0, spread=150)
    detail = desk.checks()["spreads"].detail
    assert "zloto 1.44 zamiast 0.54, SPXUSD (US500) 1.5 zamiast 0.6;" in detail


def test_a_spread_is_compared_with_that_of_the_same_hour_and_not_by_the_present_quote(desk):
    """Many brokers take more in the evening, and so they did in the study."""
    publish(desk, "EXPERIMENT")
    paid = [5.0 if hour % 2 == 0 else 1.0 for hour in range(24)]
    measured(desk, paid={"XAUUSD": paid})
    whole = random_market(days=230, start=NOW - timedelta(days=230))
    same = with_modelled_ask(whole, SpreadProfile(tuple(paid)))
    desk.api.price("XAUUSD", 2000.0, 2040.0)
    for longer_ago in (1, 100):  # what the broker has taken months ago does not matter any more
        spread = pl.when(pl.col("t") < NOW - timedelta(days=29)).then(longer_ago).otherwise(1) * pl.col("sp")
        desk.api.history("XAUUSD", same.with_columns(sp=spread))
        detail = desk.checks()["spreads"].detail
        usual, studied = re.fullmatch(r"zwykly spread, .+: zloto (\S+) \((\S+)\)", detail).groups()
        assert float(usual) == pytest.approx(float(studied), abs=0.011)
        assert float(studied) > 0.5


def test_a_broker_without_a_commission_may_have_it_in_the_spread(desk):
    """The study paid 0.6 basis points for every currency pair, on top of the spread."""
    publish(desk, "EXPERIMENT", markets=["EURUSD"])
    measured(desk, paid={"EURUSD": [0.1] * 24})
    detail = desk.checks()["spreads"].detail
    assert detail == "zwykly spread, a w nawiasie ten z badania: EURUSD (EURUSD) 0.00008 (0.0000756)"


def test_without_a_measurement_of_the_study_there_is_nothing_to_compare(desk):
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "GRXEUR"])
    for code in (None, "inny"):
        if code:
            measured(desk, code=code, paid={"XAUUSD": [0.001] * 24})
        check = desk.checks()["spreads"]
        assert (check.ok, check.detail) == (True, "nie ma czego porownac z badaniem")


def test_the_part_that_the_desk_will_take_is_named(desk):
    assert "gra" not in desk.checks()["account"].detail
    desk.configure("risk", capital=1000.0)
    detail = desk.checks()["account"].detail
    assert detail.startswith("konto demo")
    assert detail.endswith("saldo 10000.00 USD, hedging, system zagra kwota 1000.00")
    desk.configure("risk", capital=10_000.0)
    detail = desk.checks()["account"].detail
    assert detail.startswith("konto demo")
    assert detail.endswith("system zagra kwota 10000.00")
    desk.configure("risk", capital=50_000.0)
    check = desk.checks()["account"]
    assert check.ok
    assert check.detail.startswith("uwaga: konto demo")
    assert check.detail.endswith("mniej niz capital w desk.toml (50000.00), wiec system zagra caloscia")


@pytest.fixture
def trading(tmp_path, monkeypatch):
    """A desk that trades on the demo account for its thousand dollars. The doctor is asked beside it."""
    made = Rig(tmp_path, monkeypatch, risk=RiskLimits(capital=1000))
    made.study(trial(Wish(at="10:00")))
    made.demo()
    yield made
    made.db.close()


def money(rig: Rig) -> tuple[str, str]:
    """What the doctor says of it."""
    found = {c.name: c for c in examine(rig.ctx, rig.market(), for_demo=False, probe=computer())}
    assert found["account"].ok
    assert found["symbols"].ok
    return found["account"].detail, found["symbols"].detail


def beside(rig: Rig) -> tuple[str, str]:
    """The same, after a comparison with the amounts that the trader uses."""
    account, symbols = money(rig)
    has, risks = rig.view(board.AccountView).balance, rig.view(board.RiskView).per_trade
    if has > 0:
        assert re.search(rf"system gra (kwota {has:.2f}|caloscia)", account)
        assert f"limit na transakcje {risks:.2f} USD" in symbols
    return account, symbols


def test_the_amounts_are_those_of_the_desk_once_it_has_looked_at_the_account(trading):
    """Its part is fixed at the first look. Losses are its own, and what is left of them limits a trade."""
    trading.api.account["balance"] = 50_000.0
    trading.start()
    assert beside(trading)[0].endswith("saldo 50000.00 USD, hedging, system gra kwota 1000.00")
    owes(trading, 49_980.0, 1000.0)
    account, symbols = beside(trading)
    assert account.endswith("saldo 49980.00 USD, hedging, system gra kwota 980.00")
    assert "limit na transakcje 2.45 USD" in symbols
    assert "uwaga" not in account + symbols


def test_a_risk_that_is_halved_after_losses_is_told(trading):
    trading.api.account["balance"] = 50_000.0
    trading.start()
    owes(trading, 49_970.0, 1000.0)
    account, symbols = beside(trading)
    assert "system gra kwota 970.00" in account
    assert symbols.startswith("uwaga")
    assert "limit na transakcje 1.21 USD, polowa zwyklego, bo system stracil juz polowe" in symbols


def test_the_risk_is_halved_too_when_the_whole_account_is_the_desks(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.study(trial(Wish(at="10:00")))
    rig.demo()
    rig.start()
    owes(rig, 970.0, 1000.0)
    account, symbols = money(rig)
    assert account.endswith("saldo 970.00 USD, hedging")
    assert symbols.startswith("uwaga")
    assert "limit na transakcje 1.21 USD, polowa zwyklego, bo system stracil juz polowe" in symbols
    rig.db.close()


def test_a_loss_that_is_still_open_counts_and_does_not_halve_the_risk(trading):
    trading.api.account["balance"] = 50_000.0
    trading.start()
    trading.until(T)
    trading.wait(5)
    [position] = trading.api._open
    trading.api.price("XAUUSD", position.sl + 0.5)
    trading.wait(3)
    account, symbols = beside(trading)
    assert account.endswith("system gra kwota 1000.00")
    assert symbols.endswith("limit na transakcje 2.49 USD")


def test_money_paid_in_belongs_to_the_desk_and_that_deserves_a_look(trading):
    """The owner of a small account follows the advice of the doctor. `capital` does not stop that money."""
    trading.api.account["balance"] = 640.0
    trading.start()
    account, symbols = beside(trading)
    assert account.startswith("uwaga")
    assert account.endswith("mniej niz capital w desk.toml (1000.00), wiec system gra caloscia")
    assert "limit na transakcje 1.60 USD" in symbols
    trading.api.account["balance"] += 10_000.0
    at_once = money(trading)  # the trader may stand, or not know yet where the money comes from
    trading.wait(70)
    account, symbols = beside(trading)
    assert at_once == (account, symbols)
    assert account.startswith("uwaga")
    assert account.endswith(
        "system gra kwota 10640.00, wiecej niz capital w desk.toml (1000.00),"
        " bo wplaty i zyski naleza do jego czesci"
    )
    assert "limit na transakcje 26.60 USD" in symbols


def test_a_profit_makes_the_part_larger_and_that_is_no_reason_to_worry(trading):
    trading.api.account["balance"] = 48_213.37
    trading.start()
    trading.until(T)
    trading.wait(5)
    trading.api.price("XAUUSD", 3700.0)
    trading.until(at("16:00"), every=30)
    trading.wait(70)
    won = trading.trade["net"]
    assert won > 40
    account, _ = beside(trading)
    assert account.endswith(f"system gra kwota {1000 + won:.2f}")
    assert "uwaga" not in account


@pytest.mark.parametrize(("more", "worth_a_look"), [(99.0, False), (101.0, True)])
def test_a_part_that_has_outgrown_the_setting_by_a_tenth_deserves_a_look(trading, more, worth_a_look):
    trading.api.account["balance"] = 50_000.0
    trading.start()
    trading.api.account["balance"] += more
    account, _ = money(trading)
    assert f"system gra kwota {1000 + more:.2f}" in account
    assert account.startswith("uwaga") == worth_a_look


def test_money_paid_in_since_the_last_look_does_not_hide_a_loss(trading):
    """It raises the top from which the loss counts, whoever of the two looks first."""
    trading.api.account["balance"] = 50_000.0
    trading.start()
    owes(trading, 49_965.0, 1000.0)
    trading.wait(70)
    trading.api.account["balance"] += 200.0
    at_once = money(trading)
    trading.wait(70)
    assert beside(trading) == at_once
    assert "system gra kwota 1165.00" in at_once[0]
    assert "limit na transakcje 1.46 USD, polowa zwyklego" in at_once[1]


def test_a_part_of_which_nothing_is_left_is_told(trading):
    """The broker sets a demo account back, and what is gone was the money beside the desk's part."""
    trading.api.account["balance"] = 10_000.0
    trading.start()
    trading.api.account["balance"] = 8500.0
    trading.wait(10)
    account, symbols = beside(trading)
    assert account.startswith("uwaga")
    assert "saldo 8500.00 USD" in account
    assert "poza systemem 9000.00, wiec dla systemu nic nie zostalo" in account
    assert "desk resume" in account
    assert "limit na transakcje 0.00 USD" in symbols
    # its owner accepts the loss, and with the next look the desk takes another part
    now = trading.clock.now()
    riskbook.resume(trading.db, Mode.DEMO, actor="wlasciciel", now=now, reason="gram dalej")
    account, symbols = beside(trading)
    assert account.endswith("saldo 8500.00 USD, hedging, system zagra kwota 1000.00")
    assert "limit na transakcje 2.50 USD" in symbols
    trading.wait(10)
    assert beside(trading)[0].endswith("system gra kwota 1000.00")


def test_a_part_of_which_little_is_left_is_not_the_whole_account(trading):
    trading.api.account["balance"] = 1500.0
    trading.start()
    trading.api.account["balance"] = 900.0
    trading.wait(10)
    assert beside(trading)[0].endswith("saldo 900.00 USD, hedging, system gra kwota 400.00")


def test_no_contract_is_small_enough_for_a_part_that_is_gone(trading):
    measured(trading, XAUUSD=[0.1, 0.4])
    trading.api.account["balance"] = 10_000.0
    trading.start()
    trading.api.account["balance"] = 9000.0  # all that is not the desk's
    account, symbols = money(trading)
    assert "dla systemu nic nie zostalo" in account
    assert symbols.endswith("zloto 0% sygnalow, wiec system nie zawrze zadnej transakcji")


@pytest.mark.parametrize("change", [{"login": 5_019_967}, {"server": "Broker-Demo2"}, {"capital": 2000.0}])
def test_what_is_known_of_another_account_or_part_does_not_count(trading, change):
    trading.api.account["balance"] = 50_000.0
    trading.start()
    owes(trading, 49_970.0, 1000.0)
    capital = change.pop("capital", 1000.0)
    trading.api.account |= change
    settings = trading.ctx.settings.model_copy(
        update={"risk": RiskLimits(capital=capital), "broker": BrokerSettings()}
    )
    ctx = replace(trading.ctx, settings=settings)
    broker = Mt5Broker(settings.broker, trading.clock, trading.api)
    found = {c.name: c.detail for c in examine(ctx, broker, for_demo=False, probe=computer())}
    assert found["account"].endswith(f"system zagra kwota {capital:.2f}")
    assert f"limit na transakcje {capital / 400:.2f} USD" in found["symbols"]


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


def test_the_terminal_gives_the_bars_of_every_market_once_and_no_more_than_needed(desk):
    """It may have to download them first, and three checks look at them."""
    publish(desk, "EXPERIMENT", markets=["XAUUSD", "SPXUSD"])
    measured(desk, XAUUSD=[0.4, 0.4], SPXUSD=[0.4, 0.4])
    desk.api.add("US500", 6000.0)
    asked, whole = Counter[str](), desk.api.copy_rates_range

    def count(symbol, timeframe, *period):
        asked[symbol] += timeframe == CONSTANTS["TIMEFRAME_M1"]
        return whole(symbol, timeframe, *period)

    desk.api.copy_rates_range = count
    assert desk.failures() == {}
    assert asked == {"XAUUSD": 8, "US500": 2}  # four weeks at a time
    asked.clear()
    needed = long_memory(desk)
    assert desk.failures() == {}
    assert asked == {"XAUUSD": 8, "US500": -(-needed // 28), "US100": -(-needed // 28)}


def keep_minutes(desk: Desk, days: int, only: str = "") -> None:
    """Minute bars for so many days only, in every market or in one of them. Like the real terminal it can
    refuse questions about others.
    """
    whole, first = desk.api.copy_rates_range, int((NOW - timedelta(days=days)).timestamp())

    def strict(symbol, timeframe, since, until):
        if timeframe != CONSTANTS["TIMEFRAME_M1"] or only not in ("", symbol):
            return whole(symbol, timeframe, since, until)
        return whole(symbol, timeframe, max(since, first), until) if until >= first else desk.api._fail(-1)

    desk.api.copy_rates_range = strict


def test_a_broker_that_refuses_old_bars_is_asked_only_as_far_as_it_answers(desk):
    keep_minutes(desk, 98)
    failed = desk.failures()
    assert list(failed) == ["history"]
    assert "98 dni" in failed["history"]
    assert "-1" in failed["history"]


def test_no_daily_range_is_made_up_from_a_few_days(desk):
    publish(desk, "EXPERIMENT")
    measured(desk, XAUUSD=[0.4, 0.4])
    keep_minutes(desk, 10)
    found = desk.checks()
    assert [name for name, check in found.items() if not check.ok] == ["history"]
    assert "nie wiadomo: XAUUSD (XAUUSD: za krotka historia" in found["symbols"].detail


def long_memory(desk: Desk) -> int:
    """Publish a strategy for the indices that looks far back. Returns the calendar days that it needs."""
    desk.monkeypatch.setattr(registry, "trials", trials)  # the real list
    [found] = [t for t in trials() if t.id == "breakout-8c92-indices"]
    report.save(
        study({found: "EXPERIMENT"}, created=NOW), desk.ctx.settings.home / "research" / "results.json"
    )
    desk.api.add("US500", 6000.0)
    desk.api.add("US100", 25_000.0)
    [days] = {u.strategy.history_days for u in found.units}
    return days


def test_a_market_with_less_history_than_its_strategies_need_is_told(desk):
    """The desk would never ask them there, and nobody would know why no signal comes."""
    needed, whole = long_memory(desk), desk.api.copy_rates_range
    keep_minutes(desk, 90, "US500")
    check = desk.checks()["history"]
    assert check.ok  # gold and the other markets can be traded all the same
    assert check.detail.startswith("uwaga: ")
    assert f"SPXUSD (US500) 90 dni z potrzebnych {needed}" in check.detail
    assert "NSXUSD" not in check.detail
    assert "Max. bars in chart" in check.detail
    desk.api.copy_rates_range = whole
    desk.api.first_bar = NOW - timedelta(days=70)  # what the terminal has at most without that setting
    assert "potrzeba 200: ustaw Tools > Options" in desk.failures()["history"]


@pytest.mark.parametrize("weekend", [0, 3])
def test_a_market_with_as_much_history_as_the_trader_wants_is_no_remark(desk, weekend):
    """The trader too forgives a few days, because a history can begin with a weekend or a holiday."""
    keep_minutes(desk, long_memory(desk) - weekend, "US500")
    told = desk.checks()["history"].detail
    assert re.fullmatch(r"co najmniej \d+ dni swiec minutowych zlota, na innych rynkach tez dosyc", told)


def test_a_market_whose_history_cannot_be_read_is_not_said_to_have_enough(desk):
    """The reason is told once, by `symbols`."""
    needed = long_memory(desk)
    measured(desk, SPXUSD=[0.4, 0.4])
    keep_minutes(desk, -1, "US500")
    found = desk.checks()
    assert "nie wiadomo: SPXUSD (swiece US500" in found["symbols"].detail
    told = found["history"].detail
    assert told.endswith(" dni swiec minutowych zlota; nie wiadomo, ile maja: SPXUSD (US500)")
    assert not told.startswith("uwaga")
    keep_minutes(desk, 90, "US100")
    told = desk.checks()["history"].detail
    assert f"NSXUSD (US100) 90 dni z potrzebnych {needed}" in told
    assert told.endswith("; nie wiadomo, ile maja: SPXUSD (US500)")


def test_a_history_that_is_still_coming_is_waited_for_and_not_repaired(desk):
    """A new start of the terminal would only break off what it is doing."""
    long_memory(desk)
    whole, begun = desk.api.copy_rates_range, desk.clock.now()

    def slowly(symbol, *args):
        bars, waited = whole(symbol, *args), desk.clock.now() - begun
        first = begun - timedelta(days=30) - waited * 8 * 3600  # eight hours more every second
        return bars[bars["time"] >= first.timestamp()] if symbol == "US500" else bars

    desk.api.copy_rates_range = slowly
    detail = desk.checks()["history"].detail
    assert "SPXUSD (US500)" in detail
    assert "sprobuj za kilka minut); gdy to nie minie, ustaw Tools > Options > Charts > Max. bars" in detail
    desk.api.copy_rates_range = whole
    keep_minutes(desk, 90, "XAUUSD")
    assert "potrzeba 200 (swiece XAUUSD: " in desk.failures()["history"]
    assert "; gdy to nie minie, ustaw Tools > Options" in desk.failures()["history"]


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
