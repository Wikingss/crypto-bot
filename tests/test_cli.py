"""The `desk` command: what it does, what it refuses, and that `kill` works when everything else is broken."""

from __future__ import annotations

import contextlib
import inspect
import io
import logging
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import polars as pl
import psutil
import pytest

from desk import board, cli, context, doctor, registry, supervisor, switches, tryout
from desk.clock import Clock
from desk.config import BrokerSettings, load
from desk.data.barstore import BROKER, BarStore
from desk.domain import Check, Mode
from desk.lab.universe import trials
from desk.performance import opening
from desk.recordings import Recording
from desk.store.db import Database, iso
from desk.supervisor import exclusive
from tests.broker.fake_mt5 import FakeMt5, ManualClock
from tests.factories import decision, equity, intent, work
from tests.quant.market import random_market
from tests.supervisor_doubles import ALERTS, FakeClock, until

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)  # Tuesday, 10:00 in New York
LOGIN = "51234567"
OWNER_COMMANDS = [
    "doctor", "try-order", "status", "report", "mode", "kill", "unkill", "resume", "experiments", "strategy",
    "proposals", "backup", "verify", "import-histdata", "lab", "replay",
]  # fmt: skip
PROCESSES = {"up", *supervisor.WORKERS.values()}


@dataclass(frozen=True)
class Answer:
    code: int
    out: str
    err: str

    @property
    def text(self) -> str:
        return self.out + self.err


type Desk = Callable[..., Answer]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("ANTHROPIC_API_KEY", "DESK_ALERT_URL", "DESK_PING_URL"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config").mkdir()
    settings = f'[broker]\nlogin = {LOGIN}\nserver = "Broker-Demo"\n'
    (tmp_path / "config" / "desk.toml").write_text(settings, encoding="utf-8")
    (tmp_path / ".env").write_text(f"DESK_ALERT_URL={ALERTS}\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def desk(home: Path, capsys: pytest.CaptureFixture[str]) -> Desk:
    """Runs one command the way the owner does and returns what came of it."""

    def run(*words: str, config: Path | None = None, clock: Clock | None = None) -> Answer:
        options = ["--config", str(config or home / "config" / "desk.toml")]
        try:
            code = cli.main([*options, *words], clock=clock or FakeClock(NOW))
        except SystemExit as exc:  # the library that reads the command line leaves like this
            code = int(exc.code or 0)
        return Answer(code, *capsys.readouterr())

    return run


@pytest.fixture
def db(home: Path) -> Iterator[Database]:
    with Database(home / "var" / "desk.db") as database:
        yield database


@pytest.fixture
def damaged(home: Path) -> Path:
    """A state directory whose database is rubbish."""
    (home / "var").mkdir()
    (home / "var" / "desk.db").write_bytes(b"to nie jest baza danych" * 100)
    return home / "var"


def module(monkeypatch: pytest.MonkeyPatch, name: str, **members: Any) -> None:
    """Put a small stand-in where a whole process or tool would be imported from."""
    stand_in = ModuleType(name)
    vars(stand_in).update(members)
    monkeypatch.setitem(sys.modules, name, stand_in)


# -- help and wrong usage --------------------------------------------------------------------------


def test_help_needs_no_library_and_no_settings_and_lists_every_command(tmp_path):
    heavy = ("polars", "numpy", "pydantic", "httpx", "psutil", "fastapi", "anthropic", "MetaTrader5")
    script = (
        "import sys\n"
        "from desk.cli import main\n"
        "try:\n    main(['--help'])\n"
        "except SystemExit as exc:\n    assert exc.code == 0\n"
        f"print('ZALADOWANE', [m for m in {heavy} if m in sys.modules])"
    )
    command = [sys.executable, "-c", script]
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.stderr == ""
    assert "ZALADOWANE []" in done.stdout
    for command in [*OWNER_COMMANDS, *PROCESSES]:
        assert f"  {command} " in done.stdout


def test_every_command_says_in_a_sentence_what_it_does(desk):
    the_lab_speaks_for_itself = {"lab", "import-histdata"}
    for command in {*OWNER_COMMANDS, *PROCESSES} - the_lab_speaks_for_itself:
        answer = desk(command, "--help")
        assert answer.code == 0
        assert answer.out.split("\n\n")[1].endswith("."), command


def test_python_can_run_the_package():
    done = subprocess.run([sys.executable, "-m", "desk"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 2
    assert "polecenia" in done.stdout


@pytest.mark.parametrize("words", [[c] for c in [*OWNER_COMMANDS, *sorted(PROCESSES)] if c != "lab"])
def test_every_command_explains_itself_in_polish(desk, words):
    answer = desk(*words, "--help")
    assert answer.code == 0
    if words != ["import-histdata"]:  # its help belongs to the lab
        assert answer.out.startswith("uzycie: desk ")
        assert not {"usage", "options", "show this"} & set(answer.out.replace(":", " ").split())


@pytest.mark.parametrize(
    ("words", "said"),
    [
        (["killl"], "killl"),
        (["mode"], "brakuje"),
        (["mode", "real"], "real"),
        (["mode", "live"], "live"),
        (["report", "--day", "wczoraj"], "wczoraj"),
        (["report", "--day"], "podaj wartosc"),
        (["status", "--szybko"], "nie rozumiem: --szybko"),
        (["unkill"], "--reason"),
        (["resume"], "--reason"),
        (["proposals", "accept"], "NUMER"),
        (["proposals", "accept", "pierwsza"], "pierwsza"),
        (["strategy"], "list|suspend|resume"),
        (["strategy", "suspend", "noise"], "--reason"),
        (["replay"], "--start"),
        (["replay", "--start", "2026-06-01", "--days", "0"], "'0'"),
        (["replay", "--start", "2026-06-01", "--speed", "-1"], "'-1'"),
        (["serve", "--port", "80"], "'80'"),
        (["serve", "--port", "65536"], "'65536'"),
        (["kill", "--state", "inny"], "--state"),  # after the command it would stop the wrong desk
        (["kill", "strata", "--config=inny.toml"], "--config"),
    ],
)
def test_wrong_usage_is_explained_in_polish_with_code_two(desk, home, words, said):
    answer = desk(*words)
    assert answer.code == 2
    assert said in answer.err
    assert not {"argument", "expected", "invalid", "required", "choose"} & set(answer.err.split())
    assert not (home / "var").exists()


def test_the_table_of_processes_agrees_with_the_supervisor():
    assert {process: command for command, (process, _) in cli.PROCESSES.items()} == supervisor.WORKERS
    assert cli.CONFIG == context.DEFAULT_CONFIG


# -- which desk ------------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["status", "kill"])
def test_a_wrong_directory_gets_no_empty_desk_of_its_own(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "python"))
    assert cli.main([command], clock=FakeClock(NOW)) == 1
    assert "nie ma pliku ustawien" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_the_command_finds_the_project_of_its_own_environment(home, tmp_path_factory, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path_factory.mktemp("gdzie-indziej"))
    monkeypatch.setattr(sys, "prefix", str(home / ".venv"))
    assert cli.main(["status"], clock=FakeClock(NOW)) == 0
    assert (home / "var" / "desk.db").exists()


def test_a_second_copy_of_the_project_does_not_get_the_command_of_the_first(
    home, db, tmp_path_factory, monkeypatch, capsys
):
    """Otherwise `desk kill`, typed there, stops a desk that never ran while the real one goes on trading."""
    copy = tmp_path_factory.mktemp("druga-kopia")
    (copy / "config").mkdir()
    (copy / "config" / "desk.toml").write_text("", encoding="utf-8")
    monkeypatch.chdir(copy)
    monkeypatch.setattr(sys, "prefix", str(home / ".venv"))
    assert cli.main(["kill"], clock=FakeClock(NOW)) == 0
    assert switches.killed(db, home / "var")
    assert [p.name for p in copy.iterdir()] == ["config"]


def test_broken_settings_are_named_without_a_traceback(desk, home):
    (home / "config" / "desk.toml").write_text("[risk]\nper_trade = 0.5\n", encoding="utf-8")
    answer = desk("status")
    assert answer.code == 1
    assert "per_trade" in answer.err
    assert "Traceback" not in answer.err


def test_secrets_saved_in_another_encoding_are_named_without_showing_them(desk, home):
    (home / ".env").write_text(f"DESK_ALERT_URL={ALERTS}", encoding="utf-16")  # as `>` of PowerShell does
    answer = desk("status")
    assert answer.code == 1
    assert ".env" in answer.err
    assert "UTF-8" in answer.err
    assert "Traceback" not in answer.err
    assert ALERTS not in answer.text


def test_no_log_gets_the_addresses_that_are_called(desk, db, caplog):
    caplog.set_level(logging.INFO)
    desk("status")
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as http:
        http.post(ALERTS)
    assert ALERTS not in caplog.text


def test_a_file_that_is_no_database_is_named_and_the_copies_are_shown(desk, damaged):
    answer = desk("status")
    assert answer.code == 1
    assert "Traceback" not in answer.err
    assert "baza danych" in answer.err
    assert str(damaged / "backup") in answer.err


def test_a_database_that_is_only_busy_is_not_called_broken(desk, monkeypatch):
    def locked(*_: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Database, "__init__", locked)
    answer = desk("status")
    assert answer.code == 1
    assert "database is locked" in answer.err
    assert "sprobuj" in answer.err
    assert "kopi" not in answer.err  # nobody shall replace a healthy database with an old copy


def test_a_database_that_fails_later_is_named_too(desk, monkeypatch):
    def broken(*_: Any) -> None:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr("desk.reports.status", broken)
    answer = desk("status")
    assert answer.code == 1
    assert "Traceback" in answer.err
    assert "kopie" in answer.err.splitlines()[-1]


# -- the kill switch -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "reason"),
    [
        (["--reason", "dziwne zlecenia"], "dziwne zlecenia"),
        (["--reason", "dziwne", "zlecenia"], "dziwne zlecenia"),  # quotes forgotten
        (["dziwne", "zlecenia"], "dziwne zlecenia"),
        (["strata", "-5%", "dzisiaj"], "strata -5% dzisiaj"),  # which looks like an option
        (["--reason", "strata", "-5%"], "strata -5%"),
        ([], ""),  # nobody has to think of a reason first
    ],
)
def test_kill_stops_the_desk_however_it_is_typed(desk, home, db, words, reason):
    answer = desk("kill", *words)
    assert answer.code == 0
    assert "wcisniety" in answer.out
    assert "sprawdz to: desk status" in answer.out  # what becomes of the open positions
    assert reason in switches.killed(db, home / "var")
    assert (home / "var" / "KILL").read_text(encoding="utf-8") == reason
    (entry,) = db.events(kind="control", ref="kill")
    assert (entry.actor, entry.payload["value"], entry.payload["reason"]) == ("cli", "on", reason)


def test_kill_works_with_a_damaged_database(desk, damaged):
    answer = desk("kill", "--reason", "awaria")
    assert answer.code == 0
    assert (damaged / "KILL").read_text(encoding="utf-8") == "awaria"
    assert "wcisniety" in answer.out
    assert "baz" in answer.out


def test_kill_does_not_wait_for_a_locked_database(desk, home, db, monkeypatch):
    seen: list[bool] = []

    def locked(*_: object) -> None:
        confirmed = "wcisniety" in getattr(sys.stdout, "getvalue", str)()
        seen.append((home / "var" / "KILL").exists() and confirmed)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Database, "__init__", locked)
    assert desk("kill").code == 0
    assert seen == [True]


def test_kill_counts_as_pressed_when_only_the_reason_did_not_fit(desk, home, damaged, monkeypatch):
    def full(self: Path, *_: object, **__: object) -> None:
        self.touch()  # the name still finds a place on a full disk
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", full)
    answer = desk("kill", "awaria")
    assert (damaged / "KILL").exists()
    assert answer.code == 0
    assert "jest wcisniety" in answer.out


def test_kill_works_when_its_file_cannot_be_written(desk, home, db):
    (home / "var" / "KILL").mkdir()
    answer = desk("kill", "--reason", "awaria")
    assert answer.code == 0
    assert "awaria" in switches.killed(db, home / "var")


def test_when_nothing_takes_the_kill_the_owner_learns_how_to_stop_by_hand(desk, damaged):
    (damaged / "KILL").mkdir()
    answer = desk("kill")
    assert answer.code == 1
    assert "NIE" in answer.err
    assert "Algo Trading" in answer.err


@pytest.mark.parametrize("settings", ["[risk]\nper_trade = 0.5\n", "[agents\n"])
def test_kill_works_with_broken_settings(desk, home, db, settings):
    (home / "config" / "desk.toml").write_text(settings, encoding="utf-8")
    answer = desk("kill", "--reason", "awaria")
    assert "awaria" in switches.killed(db, home / "var")
    unreadable = settings.startswith("[agents")
    assert answer.code == int(unreadable)  # then only the usual place could be tried
    assert (str(home / "var") in answer.err) is unreadable


def test_kill_looks_for_the_state_where_the_settings_say(desk, home):
    file = home / "config" / "desk.toml"
    assert cli.state_of(file) == load(file).state_dir
    file.write_text('[paths]\nstate = "inny"\n[risk]\nper_trade = 0.5\n', encoding="utf-8")
    Database(home / "inny" / "desk.db").close()
    assert desk("kill").code == 0
    assert (home / "inny" / "KILL").exists()
    assert not (home / "var").exists()


def test_an_invisible_mark_before_the_settings_changes_nothing(desk, home):
    """The PowerShell of Windows writes it with -Encoding UTF8."""
    file = home / "config" / "desk.toml"
    file.write_text('[paths]\nstate = "inny"\n', encoding="utf-8-sig")
    assert cli.state_of(file) == load(file).state_dir == home / "inny"


def test_kill_of_a_desk_that_never_ran_is_no_success(desk, home, tmp_path):
    answer = desk("--state", str(tmp_path / "literowka"), "kill")
    assert answer.code == 1
    assert "nie ma bazy" in answer.err
    assert not (tmp_path / "literowka" / "desk.db").exists()


def test_kill_needs_no_library(home):
    Database(home / "var" / "desk.db").close()
    blocked = (
        "import sys\nfor m in ('polars', 'numpy', 'pydantic', 'httpx', 'psutil'): sys.modules[m] = None\n"
    )
    script = f"{blocked}from desk.cli import main\nsys.exit(main(sys.argv[1:]))"
    config = str(home / "config" / "desk.toml")
    command = [sys.executable, "-c", script, "--config", config, "kill"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stderr) == (0, "")
    assert (home / "var" / "KILL").exists()


def test_unkill_releases_with_a_reason_and_names_what_still_blocks(desk, home, db):
    desk("kill")
    answer = desk("unkill", "--reason", " ")
    assert answer.code == 1
    assert "podaj powod" in answer.err
    assert "Traceback" not in answer.err
    assert switches.killed(db, home / "var")
    halt(db)
    answer = desk("unkill", "--reason", "sprawdzone")
    assert answer.code == 0
    assert "Wylacznik awaryjny zwolniony" in answer.out
    assert switches.killed(db, home / "var") == ""
    assert "obsuniecie 5%" in answer.out
    entry = db.events(kind="control", ref="kill")[0]
    assert (entry.payload["value"], entry.payload["reason"]) == ("off", "sprawdzone")


def test_unkill_says_what_to_delete_when_it_cannot(desk, home, db):
    kept = home / "var" / "KILL"
    (kept / "notatki").mkdir(parents=True)
    answer = desk("unkill", "--reason", "sprawdzone")
    assert answer.code == 1
    assert "nadal wcisniety" in answer.err
    assert str(kept) in answer.err.replace("\n", "")
    assert "Traceback" not in answer.err
    assert switches.killed(db, home / "var")


def test_unkill_without_a_kill_changes_nothing(desk, db):
    answer = desk("unkill", "--reason", "na wszelki wypadek")
    assert answer.code == 0
    assert "nie jest wcisniety" in answer.out
    assert db.events() == []


# -- the halt of the risk manager ------------------------------------------------------------------


def halt(db: Database, mode: Mode = Mode.DRY_RUN, *, fallen: bool = True) -> None:
    row = {"mode": mode.value, "account": "1@A", "beyond": 0.0, "day": "2027-01-05"}
    row |= {"high_water": 1050.0, "paid_in": 1000.0}
    halted = "obsuniecie 5%" if fallen else "pozycja bez stop lossa"
    db.insert("risk_state", row | {"halted": halted, "fallen": fallen, "updated": iso(NOW)})


def halts(db: Database) -> dict[str, str]:
    return {r["mode"]: r["halted"] for r in db.query("SELECT mode, halted FROM risk_state")}


def test_resume_lifts_the_halt_of_the_present_mode_only(desk, db):
    halt(db)
    halt(db, Mode.DEMO)
    refused = desk("resume", "--reason", "")
    assert refused.code == 1
    assert "Traceback" not in refused.err
    answer = desk("resume", "--reason", "zmniejszone", "ryzyko")
    assert answer.code == 0
    assert "Blokada ryzyka zdjeta" in answer.out
    assert halts(db) == {"DRY_RUN": "", "DEMO": "obsuniecie 5%"}
    (entry,) = db.events(kind="risk")
    assert (entry.actor, entry.payload["reason"]) == ("cli", "zmniejszone ryzyko")


@pytest.mark.parametrize(("fallen", "word"), [(True, "od nowa"), (False, "od szczytu 1050.00")])
def test_resume_says_from_where_the_drawdown_counts(desk, db, fallen, word):
    halt(db, fallen=fallen)
    assert word in desk("resume", "--reason", "sprawdzone").out


def test_resume_without_a_halt_is_refused(desk):
    answer = desk("resume", "--reason", "nic")
    assert answer.code == 1
    assert "nie ma blokady" in answer.err


# -- the mode --------------------------------------------------------------------------------------


class Examination:
    """Stands in for the doctor and the broker; remembers how it was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *checks: Check) -> None:
        self.asked: list[bool] = []
        self.closed = 0
        self.gold = ""
        monkeypatch.setattr("desk.broker.mt5.Mt5Broker", self.connects)
        monkeypatch.setattr(doctor, "examine", self.examine)
        self._checks = list(checks)

    def connects(self, *_: Any, gold: str = "") -> Any:
        self.gold = gold
        return self

    def examine(self, ctx: Any, broker: Any, *, for_demo: bool) -> list[Check]:
        assert broker is self
        assert self.closed == 0
        self.asked.append(for_demo)
        return self._checks

    def close(self) -> None:
        self.closed += 1


GOOD = [Check("python", True, "Python 3.13"), Check("account", True, "konto demo ***67")]
BAD = Check("terminal", False, "terminal nie ma polaczenia")


def types(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def test_the_demo_mode_is_switched_on_after_all_checks_and_the_typed_number(desk, db, monkeypatch):
    seen = Examination(monkeypatch, *GOOD)
    types(monkeypatch, f" {LOGIN}\n")
    answer = desk("mode", "demo")
    assert answer.code == 0
    assert switches.mode(db) is Mode.DEMO
    assert (seen.asked, seen.closed) == ([True], 1)
    for check in GOOD:
        assert check.name in answer.out
        assert check.detail in answer.out
    assert LOGIN not in answer.text
    question, result = answer.out.split("Przepisz")
    assert "zlecenia na rachunku demo ***67" in question
    assert "Tryb: RACHUNEK DEMO (DEMO)" in result
    assert "zatrzymany" not in result
    assert "ponownym uruchomieniu" in result  # a trader that already runs has read older settings
    (entry,) = db.events(kind="control", ref="mode")
    assert (entry.actor, entry.payload["value"]) == ("cli", "DEMO")
    assert LOGIN not in str([e.payload for e in db.events()])
    assert switches.confirmed(db, switches.mark(int(LOGIN), "Broker-Demo"))


def test_the_demo_mode_does_not_release_the_kill_switch(desk, home, db, monkeypatch):
    desk("kill", "przerwa")
    Examination(monkeypatch, *GOOD)
    types(monkeypatch, LOGIN)
    answer = desk("mode", "demo")
    assert answer.code == 0
    assert "handel jest nadal zatrzymany" in answer.out
    assert "przerwa" in switches.killed(db, home / "var")


def test_the_demo_mode_waits_for_a_trader_that_still_works_with_another_account(desk, db, monkeypatch):
    """It would take the consent for a mistake, go back to the simulation and close what is open."""
    seen = Examination(monkeypatch, *GOOD)
    other = board.SettingsView(account=switches.mark(7_654_321, "Broker-Demo"))
    board.post(db, other, NOW)
    board.beat(db, "trader", NOW)
    types(monkeypatch, f"{LOGIN}\n")
    answer = desk("mode", "demo")
    assert answer.code == 1
    assert "uruchom system ponownie" in answer.err
    assert seen.asked == []  # nobody has to wait two minutes for this answer
    assert switches.mode(db) is Mode.DRY_RUN
    assert db.events() == []


@pytest.mark.parametrize("case", ["the same account", "not running", "never started"])
def test_a_trader_that_cannot_object_is_no_obstacle_to_the_demo_mode(desk, db, monkeypatch, case):
    Examination(monkeypatch, *GOOD)
    if case != "never started":
        login = int(LOGIN) if case == "the same account" else 7_654_321
        board.post(db, board.SettingsView(account=switches.mark(login, "Broker-Demo")), NOW)
        board.beat(db, "trader", NOW if case == "the same account" else NOW - timedelta(hours=1))
    types(monkeypatch, f"{LOGIN}\n")
    assert desk("mode", "demo").code == 0
    assert switches.mode(db) is Mode.DEMO


@pytest.mark.parametrize("typed", ["51234568\n", "\n", "", "tak\n", "***67\n"])
def test_without_the_right_number_the_mode_stays(desk, db, monkeypatch, typed):
    Examination(monkeypatch, *GOOD)
    types(monkeypatch, typed)
    answer = desk("mode", "demo")
    assert answer.code == 1
    assert "bez zmian" in answer.err
    assert switches.mode(db) is Mode.DRY_RUN
    assert db.events() == []


def test_without_an_input_the_mode_stays_and_nothing_crashes(desk, db, monkeypatch):
    Examination(monkeypatch, *GOOD)
    monkeypatch.setattr(sys, "stdin", None)  # what Python makes of a closed input
    answer = desk("mode", "demo")
    assert answer.code == 1
    assert "bez zmian" in answer.err
    assert "Traceback" not in answer.err
    assert switches.mode(db) is Mode.DRY_RUN


@pytest.mark.parametrize("checks", [[*GOOD, BAD], [BAD, *GOOD], []])
def test_one_failed_check_refuses_the_demo_mode_before_any_question(desk, db, monkeypatch, checks):
    Examination(monkeypatch, *checks)
    types(monkeypatch, f"{LOGIN}\n")
    answer = desk("mode", "demo")
    assert answer.code == 1
    assert all(c.name in answer.out for c in checks)
    assert "Przepisz" not in answer.text
    assert switches.mode(db) is Mode.DRY_RUN


def test_a_demo_mode_without_a_chosen_account_is_impossible(desk, home, db, monkeypatch):
    (home / "config" / "desk.toml").write_text("", encoding="utf-8")
    Examination(monkeypatch, *GOOD)
    types(monkeypatch, "0\n")
    assert desk("mode", "demo").code == 1
    assert switches.mode(db) is Mode.DRY_RUN


def test_the_examination_ends_even_when_it_is_interrupted(desk, db, monkeypatch):
    seen = Examination(monkeypatch)

    def interrupted(*_: Any, **__: Any) -> list[Check]:
        raise KeyboardInterrupt

    monkeypatch.setattr(doctor, "examine", interrupted)
    answer = desk("mode", "demo")
    assert (answer.code, seen.closed) == (1, 1)
    assert "przerwano" in answer.err
    assert switches.mode(db) is Mode.DRY_RUN


def test_the_simulation_needs_no_check_and_mentions_what_is_still_open(desk, db):
    switches.set_mode(db, Mode.DEMO, actor="test", now=NOW, reason="")
    intent(db, mode="DEMO", opened=NOW + timedelta(hours=1))  # before the clock was set back
    intent(db, mode="DEMO", state="UNKNOWN")
    intent(db, mode="DEMO", closed=NOW)
    intent(db, mode="DRY_RUN")
    answer = desk("mode", "dry")
    assert answer.code == 0
    assert "Tryb: SYMULACJA (DRY_RUN)" in answer.out
    assert switches.mode(db) is Mode.DRY_RUN
    assert "rachunku demo: 2" in answer.out
    assert "Otwarte pozycje zamyka proces handlu" in answer.out


# -- the doctor ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("checks", "code"), [(GOOD, 0), ([*GOOD, BAD], 1)])
def test_the_doctor_prints_every_check(desk, monkeypatch, checks, code):
    seen = Examination(monkeypatch, *checks)
    answer = desk("doctor")
    assert answer.code == code
    assert (seen.asked, seen.closed) == ([False], 1)
    assert [line.split()[0] for line in answer.out.splitlines()[-len(checks) :]] == [
        "ok" if c.ok else "BLAD" for c in checks
    ]


def test_the_doctor_knows_the_name_that_the_owner_gave_to_gold(desk, home, monkeypatch):
    seen = Examination(monkeypatch, *GOOD)
    (home / "config" / "desk.toml").write_text('[symbols]\nXAUUSD = "GOLD.x"\n', encoding="utf-8")
    assert desk("doctor").code == 0
    assert seen.gold == "GOLD.x"


def test_without_metatrader_the_real_doctor_finishes_and_refuses(desk, db, monkeypatch):
    monkeypatch.setitem(sys.modules, "MetaTrader5", None)
    monkeypatch.setattr(doctor.Probe, "clock_error", lambda *_: 0.1)
    monkeypatch.setattr(doctor.Probe, "port_open", lambda *_: False)
    types(monkeypatch, f"{LOGIN}\n")
    answer = desk("mode", "demo")
    assert answer.code == 1
    assert all(name in answer.out for name in doctor.NAMES)
    assert switches.mode(db) is Mode.DRY_RUN


# -- the trial order -------------------------------------------------------------------------------


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> FakeMt5:
    """A MetaTrader 5 that is logged in to the account of the settings."""
    api = FakeMt5(ManualClock(NOW))
    api.account["login"] = int(LOGIN)
    monkeypatch.setitem(sys.modules, "MetaTrader5", api)
    return api


def left_open(terminal: FakeMt5) -> list[Any]:
    """Positions at the broker after the program has gone away."""
    assert terminal.initialize()
    return list(terminal.positions_get())


def test_a_trial_order_shows_every_step_and_leaves_nothing_behind(desk, db, terminal):
    answer = desk("try-order", clock=terminal.clock)
    assert answer.code == 0
    lines = answer.out.splitlines()
    assert [line.split()[:2] for line in lines[1:-1]] == [["ok", step] for step in tryout.STEPS]
    assert "Cala droga zlecenia dziala" in lines[-1]
    assert len(terminal.sent) == 2
    assert left_open(terminal) == []
    assert LOGIN not in answer.text
    assert switches.mode(db) is Mode.DRY_RUN


def test_a_trial_order_goes_to_the_named_market(desk, terminal):
    assert desk("try-order", "eurusd", clock=terminal.clock).code == 0
    assert {order["symbol"] for order in terminal.sent} == {"EURUSD"}


def test_a_trial_order_knows_the_name_that_the_owner_gave_to_gold(desk, home, terminal):
    del terminal.symbols["XAUUSD"]
    terminal.add("GOLD.x", 3600.0)
    with (home / "config" / "desk.toml").open("a", encoding="utf-8") as settings:
        settings.write('[symbols]\nXAUUSD = "GOLD.x"\n')
    assert desk("try-order", clock=terminal.clock).code == 0
    assert terminal.sent[0]["symbol"] == "GOLD.x"


def test_a_trial_order_that_fails_is_told_with_its_reason(desk, terminal):
    terminal.account["trade_mode"] = terminal.ACCOUNT_TRADE_MODE_REAL
    answer = desk("try-order", clock=terminal.clock)
    assert answer.code == 1
    assert "BLAD  account" in answer.out
    assert "nie przeszlo calej drogi" in answer.err
    assert "Cala droga" not in answer.out
    assert terminal.sent == []


def test_whoever_breaks_off_a_trial_order_leaves_no_position_behind(desk, terminal, monkeypatch):
    """Not even an impatient person, who asks again before the broker has shown the position."""
    sleep, terminal.lag = terminal.clock.sleep, 3.0

    def impatient(seconds: float) -> None:
        sleep(seconds)
        if terminal.sent:
            signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(terminal.clock, "sleep", impatient)
    answer = desk("try-order", clock=terminal.clock)
    terminal.clock.advance(seconds=5)
    assert answer.code == 1
    assert "przerwano" in answer.err
    assert "Cala droga" not in answer.out
    assert len(terminal.sent) >= 2
    assert left_open(terminal) == []


def test_only_one_trial_order_runs_at_a_time(desk, home, terminal):
    with exclusive(home / "var" / "try-order.lock", terminal.clock):
        answer = desk("try-order", clock=terminal.clock)
    assert answer.code == 1
    assert "juz dziala" in answer.err
    assert terminal.sent == []


# -- looking ---------------------------------------------------------------------------------------


def test_the_status_is_printed(desk):
    answer = desk("status")
    assert answer.code == 0
    assert "Stan z 05.01.2027 16:00" in answer.out
    assert "handel" in answer.out


@pytest.mark.parametrize("letters", ["cp852", "cp1250"])  # a Polish console, and a Polish file
def test_a_letter_that_the_window_does_not_have_stops_no_command(desk, db, monkeypatch, letters):
    window = io.TextIOWrapper(io.BytesIO(), encoding=letters)
    monkeypatch.setattr(sys, "stdout", window)
    assert desk("kill", "zażółć", "\N{OCTAGONAL SIGN}").code == 0
    assert desk("status").code == 0
    window.seek(0)
    assert "zażółć \\U0001f6d1" in window.read()


def test_the_report_is_about_the_last_finished_session_or_a_chosen_day(desk):
    assert "poniedzialek 04.01.2027" in desk("report").out
    assert "sroda 16.12.2026" in desk("report", "--day", "2026-12-16").out


@pytest.mark.parametrize(
    ("day", "told"), [((), True), (("--day", "2027-01-05"), True), (("--day", "2026-12-16"), False)]
)
def test_a_report_about_an_old_day_does_not_speak_of_today(desk, db, day, told):
    equity(db, datetime(2026, 12, 16, 15, 0, tzinfo=UTC), 1000)
    shut = board.GateView(mode="DRY_RUN", open=False, blocked_by=["nieznana pozycja"])
    board.post(db, shut, NOW)
    assert ("Nowe pozycje: WSTRZYMANE: nieznana pozycja" in desk("report", *day).out) is told


def test_a_day_that_is_not_over_is_not_reported_as_a_result(desk, db):
    equity(db, NOW, 1000)
    assert "jeszcze trwa" not in desk("report", "--day", "2027-01-04").out
    assert "jeszcze trwa" in desk("report", "--day", "2027-01-05").out
    answer = desk("report", "--day", "2027-01-06")
    assert answer.code == 1
    assert "Wynik" not in answer.text


def recorded(home: Path, market: str, *, lacking: int = 0) -> Path:
    """The broker's bars of seven weeks; Monday, 4 January, lacks so many hours. Returns the last file."""
    bars = random_market(50, start=opening(date(2026, 11, 16)), every="5m")
    noon = datetime(2027, 1, 4, 12, tzinfo=UTC)
    hole = pl.col("t").is_between(noon, noon + timedelta(hours=lacking), closed="left")
    BarStore(home / "data" / "bars").write(BROKER, market, bars.filter(~hole))
    return max((home / "data" / "bars").rglob("*.parquet"))


def test_the_report_tells_whether_the_quotes_of_the_session_are_complete(desk, home):
    assert "Notowania" not in desk("report").out  # there are none, so nobody knows what is usual
    recorded(home, "XAUUSD")
    recorded(home, "GRXEUR", lacking=1)
    line = "Notowania z tej sesji: komplet (najmniej ma GRXEUR, 96% zwyklej liczby minut)"
    assert line in desk("report").out.splitlines()
    assert "Notowania" not in desk("report", "--day", "2027-01-05").out  # it is not over
    assert "Notowania" not in desk("report", "--day", "2027-01-03").out  # a Sunday


def test_the_report_names_the_markets_whose_quotes_have_a_hole(desk, home):
    recorded(home, "XAUUSD")
    recorded(home, "GRXEUR", lacking=6)
    recorded(home, "SPXUSD", lacking=10)
    line = "Notowania z tej sesji NIEPELNE: SPXUSD 57%, GRXEUR 74% zwyklej liczby minut"
    assert line in desk("report").out.splitlines()


def test_quotes_that_cannot_be_read_do_not_cost_the_report(desk, home):
    recorded(home, "XAUUSD").write_bytes(b"to nie sa notowania")
    answer = desk("report")
    assert answer.code == 0
    assert "poniedzialek 04.01.2027" in answer.out
    assert "Notowania z tej sesji: nie moge ich odczytac" in answer.out


# -- experiments, strategies, proposals ------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "allowed", "said"),
    [("on", True, "takze strategie bez dowodu"), ("off", False, "tylko strategie dopuszczone")],
)
def test_experiments_are_switched_on_and_off(desk, db, word, allowed, said):
    switches.set_experiments(db, not allowed, actor="test", now=NOW)
    answer = desk("experiments", word)
    assert answer.code == 0
    assert said in answer.out
    assert switches.experiments(db) is allowed


def strategy(db: Database) -> str:
    trial = trials()[0]
    row = {"id": trial.id, "family": trial.family, "version": 1, "params": "{}", "symbols": "[]"}
    row |= {"fingerprint": "inny-kod", "status": "APPROVED", "reason": "przeszla badania"}
    db.insert("strategies", row | {"evidence": '{"verdict":"APPROVED"}', "updated": iso(NOW)})
    return trial.id


def test_a_strategy_is_listed_suspended_and_brought_back(desk, db):
    assert "Brak" in desk("strategy", "list").out
    name = strategy(db)
    listed = desk("strategy", "list").out
    assert name in listed
    assert "dopuszczona" in listed
    assert "przeszla badania" in listed
    assert "zmienily sie od badan" in listed
    answer = desk("strategy", "suspend", name, "--reason", "slabe", "wyniki")
    assert (answer.code, answer.out) == (0, f"{name}: wstrzymana\n")
    assert "wstrzymana" in desk("strategy", "list").out
    assert db.events(kind="strategy")[0].payload["reason"] == "slabe wyniki"
    assert db.events(kind="strategy")[0].actor == "cli"
    answer = desk("strategy", "resume", name, "--reason", "poprawione")
    assert (answer.code, answer.out) == (0, f"{name}: znowu moze handlowac\n")
    assert "wstrzymana" not in desk("strategy", "list").out


def test_the_reason_of_a_strategy_cannot_steer_the_terminal(desk, db):
    registry.suspend(db, strategy(db), actor="ai:auditor", now=NOW, reason="slabe \x1b[2J wyniki")
    listed = desk("strategy", "list").out
    assert "slabe" in listed
    assert "\x1b" not in listed


def test_an_unknown_strategy_or_a_missing_reason_is_refused(desk, db):
    answer = desk("strategy", "suspend", "cudowna", "--reason", "nie ufam")
    assert answer.code == 1
    assert "cudowna" in answer.err
    assert "Traceback" not in answer.err
    assert desk("strategy", "suspend", strategy(db), "--reason", " ").code == 1
    assert db.events() == []


def proposal(db: Database, status: str = "NEW", reason: str = "zloto lubi ranki") -> str:
    payload = f'{{"family":"noise","params":{{"k":1.5}},"reason":"{reason}"}}'
    row = {"ts": iso(NOW), "source": "ai:scientist", "kind": "hypothesis", "status": status}
    return str(db.insert("proposals", row | {"payload": payload}))


def test_proposals_are_listed_without_tricks_of_the_text(desk, db):
    assert "Brak" in desk("proposals").out
    first = proposal(db, reason="zwykly \\u001b[2Jtekst \\u202e")
    answer = desk("proposals")
    assert answer.code == 0
    assert all(part in answer.out for part in (f"{first} ", "nowa", "ai:scientist", "noise", "1.5", "tekst"))
    assert "\x1b" not in answer.out
    assert "\u202e" not in answer.out


@pytest.mark.parametrize(
    ("word", "status", "said"), [("accept", "ACCEPTED", "przyjeta"), ("reject", "REJECTED", "odrzucona")]
)
def test_a_proposal_is_decided_once(desk, db, word, status, said):
    number = proposal(db)
    answer = desk("proposals", word, number, "--note", "dobry", "pomysl")
    assert answer.code == 0
    assert f"Propozycja {number}: {said}" in answer.out
    row = db.query("SELECT * FROM proposals")[0]
    assert (row["status"], row["decided_by"], row["note"]) == (status, "cli", "dobry pomysl")
    assert row["decided_at"] == iso(NOW)
    (entry,) = db.events()
    assert (entry.actor, entry.kind) == ("cli", "ai")
    again = desk("proposals", "reject", number)
    assert again.code == 1
    assert "juz" in again.err
    assert db.query("SELECT status FROM proposals")[0]["status"] == status
    assert len(db.events()) == 1


def test_accepting_says_that_nothing_starts_by_itself(desk, db):
    assert "niczego nie uruchamia" in desk("proposals", "accept", proposal(db)).out


def test_a_proposal_that_does_not_exist_is_refused(desk):
    answer = desk("proposals", "accept", "7")
    assert answer.code == 1
    assert "nie ma propozycji 7" in answer.err
    assert "Traceback" not in answer.err


# -- the database ----------------------------------------------------------------------------------


def test_a_backup_is_checked_and_does_not_replace_the_daily_ones(desk, home, db):
    db.log("test", "system", {}, now=NOW)
    answer = desk("backup")
    assert answer.code == 0
    (copy,) = (home / "var" / "backup").iterdir()
    assert str(copy) in answer.out
    supervisor._prune(copy.parent)
    with Database(copy) as found:
        assert found.verify_journal() == 3
        assert found.events()[-1].actor == "test"


def tamper(db: Database) -> None:
    db.log("test", "system", {"message": "prawda"}, now=NOW)
    db.query("DROP TRIGGER events_no_update")
    db.query("""UPDATE events SET payload = '{"message":"nieprawda"}'""")


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The directory for temporary files, to see what is left in it."""
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    return tmp_path / "temp"


def test_a_journal_in_order_is_confirmed_and_leaves_nothing_behind(desk, home, db, scratch):
    db.log("test", "system", {}, now=NOW)
    before = set((home / "var").iterdir())
    answer = desk("verify")
    assert answer.code == 0
    assert "wpisow w dzienniku: 1" in answer.out
    assert set((home / "var").iterdir()) == before
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("command", ["verify", "backup"])
def test_an_edited_journal_is_a_failure(desk, db, scratch, command):
    tamper(db)
    answer = desk(command)
    assert answer.code == 1
    assert "wpis 1" in answer.err
    assert "Traceback" not in answer.err
    assert list(scratch.iterdir()) == []


def test_a_backup_without_a_place_is_a_failure_without_a_traceback(desk, home, db):
    (home / "var" / "backup").write_text("plik w miejscu katalogu", encoding="utf-8")
    answer = desk("backup")
    assert answer.code == 1
    assert "Traceback" not in answer.err


# -- the lab and the replay ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "passed"),
    [
        (["lab", "holdout", "--reason", "koniec badan", "--help"], None),
        (["import-histdata", "C:/pobrane", "--workers", "1"], ["import", "C:/pobrane", "--workers", "1"]),
        (["lab"], []),
    ],
)
def test_everything_after_lab_belongs_to_the_lab(desk, home, monkeypatch, words, passed):
    got: list[Any] = []

    def main(argv: list[str], ctx: Any) -> int:
        got.extend([argv, ctx.state_dir])
        return 7

    monkeypatch.setattr("desk.lab.cli.main", main)
    assert desk(*words).code == 7
    assert got == [words[1:] if passed is None else passed, home / "var"]


def play(monkeypatch: pytest.MonkeyPatch, feed: str = "") -> list[Any]:
    """A trader that has a recording of the year 2026 and wins 2.50 on the first day of a replay.

    Its strategy has said something half an hour before.
    """
    calls: list[Any] = []

    def prepare(ctx: Any, *, start: date, days: int) -> Recording:
        if start.year != 2026:
            raise ValueError("nie ma czego odtwarzac")
        sessions = tuple(start + timedelta(days=i) for i in range(days))
        return Recording(feed, sessions, ("XAUUSD",), ("Uwaga.",))

    def replay(ctx: Any, recording: Recording, *, speed: float) -> None:
        start, days = recording.sessions[0], len(recording.sessions)
        calls.append((ctx.state_dir, start, days, speed))
        moment = datetime.combine(start, NOW.time(), UTC)
        equity(ctx.db, moment - timedelta(days=3), 1000)
        equity(ctx.db, moment, 1000)
        decision(ctx.db, moment - timedelta(minutes=30), strategy="noise-1")
        intent(ctx.db, moment, net=2.5)
        if days == 1:
            signal.raise_signal(signal.SIGINT)
        if days == 2:
            raise ValueError("pomylka w srodku")

    module(monkeypatch, "desk.trader", prepare=prepare, replay=replay)
    return calls


@pytest.fixture
def replayed(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    return play(monkeypatch)


def test_a_replay_has_a_directory_of_its_own_and_ends_with_its_result(desk, home, replayed):
    answer = desk("replay", "--start", "2026-06-01", "--days", "3", "--speed", "60")
    assert answer.code == 0
    folder = home / "var" / "replay" / "2027-01-05-150000"
    assert replayed == [(folder, date(2026, 6, 1), 3, 60.0)]
    before, result = answer.out.split("poniedzialek 01.06.2026")
    assert before.startswith("Odtwarzam notowania z HistData")  # whose prices they are comes first of all
    assert "Uwaga." in before
    assert f'desk --state "{folder}" serve --port 8001' in before  # while the live panel has its own port
    assert "Wynik dnia: +2.50" in result
    assert f'desk --state "{folder}" report --day' in result
    assert "dziennik" not in result  # the journal of the desk comes from other prices
    assert not (home / "var" / "desk.db").exists()


@pytest.mark.parametrize("days", ["1", "3"])
def test_a_replay_of_the_brokers_prices_is_laid_beside_the_journal_of_the_desk(desk, db, monkeypatch, days):
    """One day is interrupted, and whether the strategies were asked in its last minute nobody knows."""
    play(monkeypatch, BROKER)
    heard = datetime(2026, 6, 1, 14, 30, tzinfo=UTC)
    work(db, heard - timedelta(hours=1), heard + timedelta(hours=1))
    decision(db, heard, strategy="noise-1")
    decision(db, heard + timedelta(minutes=30), strategy="noise-1")
    answer = desk("replay", "--start", "2026-06-01", "--days", days)
    assert answer.code == 0
    _, result = answer.out.split("Wynik dnia: +2.50")
    assert "Sygnaly zgodne z dziennikiem pracujacego systemu: wspolnych 1." in result
    assert "z dziennika:" not in result


def test_a_replay_says_when_there_is_no_journal_of_the_desk_to_compare_with(desk, home, monkeypatch):
    play(monkeypatch, BROKER)
    answer = desk("replay", "--start", "2026-06-01")
    assert answer.code == 0
    assert "nie ma z czym porownac" in answer.out
    assert not (home / "var" / "desk.db").exists()


def test_a_replay_tells_a_journal_that_cannot_be_read_from_none(desk, damaged, monkeypatch):
    play(monkeypatch, BROKER)
    answer = desk("replay", "--start", "2026-06-01")
    assert answer.code == 1
    assert "Wynik dnia: +2.50" in answer.out
    assert "nie da sie porownac" in answer.err
    assert f"katalogu {damaged} nie dziala" in answer.err


def test_an_interrupted_replay_shows_what_has_been_played(desk, replayed):
    answer = desk("replay", "--start", "2026-06-01", "--days", "1")
    assert answer.code == 0
    assert "Wynik dnia: +2.50" in answer.out
    assert replayed[0][-1] == 0.0  # without waiting, unless somebody asks for a speed


def test_a_replay_with_broken_settings_is_refused(desk, home, replayed):
    (home / "config" / "desk.toml").write_text("[agents\n", encoding="utf-8")
    answer = desk("replay", "--start", "2026-06-01")
    assert answer.code == 1
    assert "desk.toml" in answer.err
    assert replayed == []


def test_a_replay_never_writes_into_the_books_of_another_desk(desk, home, tmp_path, replayed):
    live, other = home / "config" / ".." / "var", tmp_path / "drugi"
    with Database(other / "desk.db") as books:
        equity(books, NOW, 1000)
    for folder in (live, other):
        answer = desk("--state", str(folder), "replay", "--start", "2026-06-01")
        assert answer.code == 1
        assert "podaj inny --state" in answer.err
        assert "Traceback" not in answer.err
    new = tmp_path / "trzeci"  # it has just been started and has written nothing yet
    with exclusive(new / "trader.lock", FakeClock(NOW)):
        answer = desk("--state", str(new), "replay", "--start", "2026-06-01")
    assert answer.code == 1
    assert "juz dziala" in answer.err
    assert replayed == []


def test_a_replay_of_nothing_is_refused_and_a_mistake_of_the_program_is_not_hidden(desk, home, replayed):
    answer = desk("replay", "--start", "2016-06-01")
    assert (answer.code, answer.err) == (1, "BLAD: nie ma czego odtwarzac\n")
    answer = desk("--state", str(home / "inny"), "replay", "--start", "2026-06-01", "--days", "2")
    assert answer.code == 1
    assert "Traceback" in answer.err
    assert "pomylka w srodku" in answer.err


# -- the processes ---------------------------------------------------------------------------------

MODULES = {
    "run": "desk.trader",
    "collect": "desk.collector",
    "agents": "desk.ai.runner",
    "serve": "desk.api.app",
}


@pytest.mark.parametrize("command", MODULES)
def test_every_process_runs_its_module_and_holds_its_lock(desk, home, monkeypatch, command):
    names = {word: name for name, word in supervisor.WORKERS.items()}
    lock = home / "var" / f"{names[command]}.lock"
    seen: list[Any] = []

    def run(ctx: Any) -> None:
        seen.append(ctx.state_dir)
        with pytest.raises(supervisor.AlreadyRunning), exclusive(lock, FakeClock(NOW)):
            pass

    module(monkeypatch, MODULES[command], run=run)
    assert desk(command).code == 0
    assert seen == [home / "var"]
    with exclusive(lock, FakeClock(NOW)):
        answer = desk(command)
    assert answer.code == 1
    assert "juz dziala" in answer.err
    assert len(seen) == 1


def test_the_modules_accept_what_the_command_gives_them():
    # they are imported by name, so no other check would notice a change
    for _, name in cli.PROCESSES.values():
        inspect.signature(import_module(name).run).bind(object())


def test_a_second_panel_can_have_another_port(desk, monkeypatch):
    ports: list[int] = []
    module(monkeypatch, "desk.api.app", run=lambda ctx: ports.append(ctx.settings.api.port))
    assert desk("serve").code == 0
    for port in ("8001", "1024", "65535"):
        assert desk("serve", "--port", port).code == 0
    assert ports == [8000, 8001, 1024, 65535]


def test_a_crash_leaves_a_traceback_without_secrets_and_ends_with_its_cause(desk, monkeypatch):
    def run(_: Any) -> None:
        raise ValueError(f"POST {ALERTS} dla rachunku {LOGIN}")

    module(monkeypatch, "desk.trader", run=run)
    answer = desk("run")
    assert answer.code == 1
    assert "Traceback" in answer.err
    assert "in run" in answer.err
    assert "ValueError: POST *** dla rachunku ***67" in answer.err.splitlines()[-1]
    assert ALERTS not in answer.text
    assert LOGIN not in answer.text


@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM"])
def test_every_request_to_stop_ends_a_process_in_order_and_only_once(desk, monkeypatch, name):
    number, order = getattr(signal, name), []
    before = signal.getsignal(number)

    def run(_: Any) -> None:
        try:
            signal.raise_signal(number)
            order.append("nie doszlo")
        finally:
            signal.raise_signal(number)  # an impatient owner presses Ctrl+C again
            order.append("posprzatane")

    module(monkeypatch, "desk.trader", run=run)
    assert desk("run").code == 0
    assert order == ["posprzatane"]
    assert signal.getsignal(number) is before


def test_up_hands_the_desk_to_the_supervisor(desk, home, monkeypatch):
    seen: list[Any] = []
    monkeypatch.setattr(supervisor, "run", lambda ctx, config: seen.append((ctx.state_dir, config)))
    answer = desk("up")
    assert answer.code == 0
    assert seen == [(home / "var", (home / "config" / "desk.toml").resolve())]
    assert "http://localhost:8000" in answer.out


def test_up_needs_no_window_to_print_in(home, monkeypatch):
    # pythonw.exe, which the scheduled task starts, has neither an output nor a place for errors
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    seen: list[Path] = []
    monkeypatch.setattr(supervisor, "run", lambda ctx, config: seen.append(config))
    config = home / "config" / "desk.toml"
    assert cli.main(["--config", str(config), "up"]) == 0
    assert seen == [config.resolve()]
    assert cli.main(["--config", str(home / "brak.toml"), "up"]) == 1
    with pytest.raises(SystemExit, match="2"):
        cli.main(["upp"])


def test_a_second_up_is_refused_with_a_hint(desk, home):
    with exclusive(home / "var" / "supervisor.lock", FakeClock(NOW)):
        answer = desk("up")
    assert answer.code == 1
    assert "juz dziala" in answer.err
    assert "desk status" in answer.err


# -- a desk whose database cannot be opened --------------------------------------------------------


@pytest.fixture
def orphan(terminal: FakeMt5) -> FakeMt5:
    """The trader has died and left a position at the broker. Beside it lies one of the owner."""
    assert terminal.initialize()
    order = {"action": 1, "symbol": "XAUUSD", "type": 0, "volume": 0.01, "type_filling": 0}
    for magic in (BrokerSettings().magic, 0):
        assert terminal.order_send(order | {"magic": magic, "comment": "", "sl": 3590.0}).retcode == 10009
    terminal.sent.clear()
    terminal.shutdown()
    return terminal


def spoil(monkeypatch: pytest.MonkeyPatch, trouble: str, clock: ManualClock, heals: int = 99) -> list[Any]:
    """The database cannot be opened, at least not the first times. Lists the attempts."""
    opened, tried = Database.__init__, []

    def broken(self: Database, *args: Any, **options: Any) -> None:
        tried.append(args)
        if len(tried) > heals:
            opened(self, *args, **options)
        elif trouble == "damaged":
            raise sqlite3.DatabaseError("file is not a database")
        elif trouble == "no drive":
            raise FileNotFoundError("D:")
        else:
            clock.advance(seconds=15)  # so long it waits for the other one
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Database, "__init__", broken)
    return tried


@pytest.mark.parametrize("trouble", ["damaged", "locked", "no drive"])
@pytest.mark.parametrize("command", ["up", "run"])  # Windows starts the first, the supervisor the second
def test_without_a_database_nothing_stays_open(desk, home, orphan, monkeypatch, command, trouble):
    if trouble == "no drive":
        (home / "var").write_text("not even a lock can be made here", encoding="utf-8")
    spoil(monkeypatch, trouble, orphan.clock)
    monkeypatch.setattr(supervisor, "run", lambda *_: pytest.fail("the supervisor has started"))
    answer = desk(command, clock=orphan.clock)
    assert answer.code == 1
    first, last = answer.err.splitlines()
    assert "dwie minuty" in first
    assert {"damaged": "kopie", "locked": "locked", "no drive": "D:"}[trouble] in last
    assert "nic nie jest otwarte" in last
    assert orphan.positions_get() is None  # the terminal has been let go
    assert [p.magic for p in left_open(orphan)] == [0]
    # the supervisor would replace a process that says nothing for five minutes
    assert timedelta(minutes=2) <= orphan.clock.now() - NOW <= timedelta(minutes=3)


def broken_hours(api: FakeMt5) -> None:
    api.broken["copy_rates_range"] = -1


def another_name_for_gold(api: FakeMt5) -> None:
    api.symbols["GOLD.x"] = api.symbols.pop("XAUUSD") | {"name": "GOLD.x"}
    api._quotes["GOLD.x"] = api._quotes.pop("XAUUSD")
    for position in api._open:
        position.symbol = "GOLD.x"


def old_quotes(api: FakeMt5) -> None:
    api.freeze()
    api.clock.advance(minutes=30)


def a_wrong_clock(api: FakeMt5) -> None:
    api.skew = timedelta(minutes=20)


@pytest.mark.parametrize("trouble", [broken_hours, another_name_for_gold, old_quotes, a_wrong_clock])
def test_without_a_database_the_time_of_the_server_does_not_matter(desk, orphan, monkeypatch, trouble):
    """Closing needs a ticket and a price, but no time."""
    trouble(orphan)
    spoil(monkeypatch, "damaged", orphan.clock)
    answer = desk("up", clock=orphan.clock)
    assert "nic nie jest otwarte" in answer.err
    assert [p.magic for p in left_open(orphan)] == [0]


def test_a_desk_without_an_account_of_its_own_closes_nothing(desk, home, orphan, monkeypatch):
    """The second copy on a computer may find the positions of the first one in the terminal."""
    config = home / "config" / "desk.toml"
    text = config.read_text(encoding="utf-8")
    assert text.count(f"login = {LOGIN}") == 1
    config.write_text(text.replace(f"login = {LOGIN}", "login = 0"), encoding="utf-8")
    spoil(monkeypatch, "damaged", orphan.clock)
    answer = desk("up", clock=orphan.clock)
    assert "NIE UDALO SIE" in answer.err
    assert "nie wybrano rachunku" in answer.err
    assert len(left_open(orphan)) == 2
    assert orphan.sent == []


def test_a_database_that_comes_back_in_time_costs_no_position(desk, orphan, monkeypatch):
    spoil(monkeypatch, "locked", orphan.clock, heals=3)
    ran: list[Any] = []
    monkeypatch.setattr("desk.trader.run", ran.append)
    assert desk("run", clock=orphan.clock).code == 0
    assert len(ran) == 1
    assert len(left_open(orphan)) == 2


def test_closing_without_a_database_is_tried_again(desk, orphan, monkeypatch):
    spoil(monkeypatch, "damaged", orphan.clock)
    for _ in range(2):
        orphan.script(retcode=10021)
    assert "nic nie jest otwarte" in desk("up", clock=orphan.clock).err
    assert [p.magic for p in left_open(orphan)] == [0]


def test_a_position_that_cannot_be_closed_without_a_database_is_told(desk, orphan, monkeypatch):
    spoil(monkeypatch, "damaged", orphan.clock)
    orphan.terminal["trade_allowed"] = False
    answer = desk("up", clock=orphan.clock)
    assert answer.code == 1
    assert "NIE UDALO SIE" in answer.err
    assert "XAUUSD" in answer.err
    orphan.start_error = -10003
    answer = desk("up", clock=orphan.clock)
    assert "nie wiadomo jakich" in answer.err
    assert LOGIN not in answer.text


def test_one_more_request_to_stop_gives_a_closing_without_a_database_no_more_time(desk, orphan, monkeypatch):
    """The supervisor ends it by force fifteen seconds after its first request."""
    spoil(monkeypatch, "damaged", orphan.clock)
    orphan.terminal["trade_allowed"] = False
    begun, sleep, start = list[datetime](), orphan.clock.sleep, orphan.initialize

    def started(**options: Any) -> bool:
        begun.append(orphan.clock.now())
        return start(**options)

    def asked(seconds: float) -> None:
        sleep(seconds)
        if begun and orphan.clock.now() - begun[0] >= timedelta(seconds=10):
            monkeypatch.setattr(orphan.clock, "sleep", sleep)
            signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(orphan, "initialize", started)
    monkeypatch.setattr(orphan.clock, "sleep", asked)
    assert "NIE UDALO SIE" in desk("run", clock=orphan.clock).err
    assert timedelta(seconds=11) < orphan.clock.now() - begun[0] < timedelta(seconds=15)


def test_a_trader_that_works_keeps_its_positions(desk, home, orphan, monkeypatch):
    """It has its own patience with the database, and two may never close the same thing."""
    spoil(monkeypatch, "locked", orphan.clock)
    with exclusive(home / "var" / "trader.lock", FakeClock(NOW)):
        answer = desk("up", clock=orphan.clock)
    assert answer.code == 1
    assert "juz dziala" in answer.err
    assert len(left_open(orphan)) == 2


def test_whoever_stops_a_desk_that_waits_for_its_database_leaves_nothing_open(desk, orphan, monkeypatch):
    spoil(monkeypatch, "damaged", orphan.clock)
    sleep = orphan.clock.sleep

    def asked(seconds: float) -> None:
        sleep(seconds)
        signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(orphan.clock, "sleep", asked)
    desk("run", clock=orphan.clock)
    assert orphan.clock.now() - NOW < timedelta(seconds=30)
    assert [p.magic for p in left_open(orphan)] == [0]


def test_a_stop_while_the_positions_are_closed_without_the_database_changes_nothing(
    desk, orphan, monkeypatch
):
    spoil(monkeypatch, "damaged", orphan.clock)
    orphan.script(retcode=10018)
    sleep = orphan.clock.sleep

    def asked(seconds: float) -> None:
        sleep(seconds)
        if seconds < 5:  # a pause between two orders, and not between two tries of the database
            signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(orphan.clock, "sleep", asked)
    answer = desk("run", clock=orphan.clock)
    assert [p.magic for p in left_open(orphan)] == [0]
    assert "nic nie jest otwarte" in answer.err


@pytest.mark.parametrize("command", ["collect", "agents", "serve"])
def test_who_holds_nothing_does_not_touch_the_terminal(desk, orphan, monkeypatch, command):
    tried = spoil(monkeypatch, "damaged", orphan.clock)
    assert desk(command, clock=orphan.clock).code == 1
    assert len(tried) == 1
    assert len(left_open(orphan)) == 2


# -- the whole thing, with real processes ----------------------------------------------------------

#: Python runs this file at every start, also in the processes that the supervisor starts. It takes the
#: date of the tests for today, makes the desk smaller, one process next to the supervisor, and gives it a
#: trader that only shows signs of life.
STAND_IN = """
import os, sys, types
from datetime import timedelta
from desk import board, context, supervisor

class Clock(context.SystemClock):
    def now(self):
        return super().now() - timedelta(seconds=AHEAD)

def run(ctx):
    print("handel ruszyl", flush=True)
    while True:
        board.beat(ctx.db, "trader", ctx.clock.now(), pid=os.getpid())
        ctx.clock.sleep(0.1)

context.SystemClock = Clock
supervisor.WORKERS = {"trader": "run"}
trader = sys.modules["desk.trader"] = types.ModuleType("desk.trader")
trader.run = run
"""


@pytest.fixture
def up(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], Any]]:
    """Starts a real `desk up`; whatever is left of it when the test ends is stopped."""
    folder = tmp_path / "python"
    folder.mkdir()
    ahead = time.time() - NOW.timestamp()
    (folder / "sitecustomize.py").write_text(f"AHEAD = {ahead}\n{STAND_IN}", encoding="utf-8")
    (home / ".env").unlink()  # nothing here may talk to the outside
    monkeypatch.setenv("PYTHONPATH", str(folder))
    command = [sys.executable, "-m", "desk", "--config", str(home / "config" / "desk.toml"), "up"]
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    started: list[subprocess.Popen[bytes]] = []

    def start() -> subprocess.Popen[bytes]:
        with (tmp_path / "up.log").open("ab") as output:
            started.append(
                subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, creationflags=flags)
            )
        return started[-1]

    yield start
    for process in started:
        process.kill()
        process.wait(10)
    for left in of_this_desk(home):
        with contextlib.suppress(psutil.NoSuchProcess):
            left.kill()
            left.wait(10)


def of_this_desk(home: Path) -> list[psutil.Process]:
    config = str(home / "config" / "desk.toml")
    return [p for p in psutil.process_iter(["cmdline"]) if config in (p.info["cmdline"] or [])]


def trader(home: Path) -> int:
    """Process id in the trader's latest sign of life, zero before the first."""
    if not (home / "var" / "desk.db").exists():
        return 0
    with contextlib.suppress(sqlite3.Error), Database(home / "var" / "desk.db") as db:
        beat = board.beats(db).get("trader")
        return beat.pid if beat else 0
    return 0


def test_up_starts_real_processes_and_takes_them_along_when_asked_to_stop(home, up):
    process = up()
    until(lambda: trader(home), 40)
    process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
    assert process.wait(40) == 0, (home / "up.log").read_text(encoding="utf-8")
    assert of_this_desk(home) == []
    with Database(home / "var" / "desk.db") as db:
        events = db.events(kind="system")
    assert [e.payload["message"] for e in (events[-1], events[0])] == ["desk uruchomiony", "desk zatrzymany"]
    assert {e.ts.date() for e in events} == {NOW.date()}
    assert "handel ruszyl" in (home / "var" / "logs" / "trader.log").read_text(encoding="utf-8")


def test_a_new_supervisor_replaces_the_trader_of_one_that_was_killed(home, up):
    process = up()
    until(lambda: trader(home), 40)
    survivor = trader(home)
    process.kill()
    process.communicate()
    assert psutil.pid_exists(survivor)
    up()
    until(lambda: trader(home) not in (0, survivor), 40)
    traders = {p.pid for p in of_this_desk(home) if p.info["cmdline"][-1] == "run"}
    assert len(traders) <= 2  # on Windows also the launcher of Python
    assert survivor not in {p.pid for p in of_this_desk(home)}
