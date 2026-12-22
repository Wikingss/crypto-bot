"""The Windows scripts and the workflow, as far as a computer without Windows can judge them.

What the scripts do is tested in PowerShell, by `tests/deploy/run.ps1` with stand-ins for Windows and by
`tests/deploy/on-windows.ps1` for real.
"""

import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path

import pytest

from desk import board
from desk.context import open_context
from desk.doctor import NAMES
from desk.reports import LABELS, status
from desk.store.db import Database
from tests.factories import intent
from tests.test_doctor import ASK_THE_BROKER

ROOT = Path(__file__).parents[1]
FOLDERS = (ROOT / "deploy" / "windows", ROOT / "tests" / "deploy")
SCRIPTS = {path.name: path.read_text(encoding="utf-8") for path in sorted(FOLDERS[0].glob("*.ps1"))}
INSTALL = SCRIPTS["install.ps1"]
NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def found(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.MULTILINE | re.DOTALL)
    assert match, pattern
    return match[1]


# -- the scripts -----------------------------------------------------------------------------------


def test_windows_powershell_reads_every_character():
    """Version 5.1 takes a file without a byte order mark for one in the code page of the computer."""
    for path in (path for folder in FOLDERS for path in folder.iterdir()):
        assert path.read_bytes().isascii(), path.name


def test_every_script_meets_a_failure_in_the_same_way():
    shared = {found(r"^(# --- the same in every script.+?^# ---)$", text) for text in SCRIPTS.values()}
    assert len(shared) == 1


@pytest.mark.parametrize("name", ["install.ps1", "update.ps1", "uninstall.ps1", "harden.ps1"])
def test_every_script_explains_itself_and_offers_a_rehearsal(name):
    text = SCRIPTS[name]
    assert "-WhatIf" in found(r"\A<#\n\.SYNOPSIS\n(.+?)^#>\n\[CmdletBinding\(SupportsShouldProcess\)\]", text)


def test_no_script_asks_for_a_password_or_keeps_one():
    wrong = (
        r"Read-Host|Credential|SecureString|cmdkey|DefaultPassword|AutoAdminLogon|-Password|/rp\b|net user"
    )
    assert not re.findall(wrong, "".join(SCRIPTS.values()), re.IGNORECASE)


def test_the_only_download_has_a_known_checksum():
    text = "".join(SCRIPTS.values())
    assert not re.findall(
        r"Invoke-Expression|\biex\b|DownloadString|DownloadFile|BitsTransfer|RestMethod", text
    )
    assert not re.findall(r"http://(?!127\.0\.0\.1)", text)
    assert re.findall(r"Invoke-WebRequest .*?-Uri (\S+)", text) == ["$source"]
    assert re.fullmatch(r"[0-9a-f]{64}", found(r"^\$UvSha256 = '(.+?)'$", INSTALL))


def test_the_announced_python_is_the_one_that_gets_installed():
    version = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert f"Write-Step 'Python {version} i biblioteki" in INSTALL


def test_the_desk_knows_every_command_that_the_scripts_use():
    calls = re.findall(
        r"""desk(?:', ')? ?--config(?:', \$config, '| `"\$config`" )(\w+)""", "".join(SCRIPTS.values())
    )
    assert sorted(calls) == ["backup", "doctor", "up"]
    config = str(ROOT / "config" / "desk.toml")
    for command in calls:
        words = [sys.executable, "-m", "desk", "--config", config, command, "--help"]
        done = subprocess.run(words, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr


# -- the workflow ----------------------------------------------------------------------------------


def test_the_workflow_may_only_read_the_repository_and_knows_no_secret():
    assert re.findall(r"permissions:(.*\n(?: +.+\n)*)", WORKFLOW) == ["\n  contents: read\n"]
    assert "secrets" not in WORKFLOW
    assert WORKFLOW.count("persist-credentials: false") == WORKFLOW.count("actions/checkout@")


def test_every_action_is_pinned_to_one_commit():
    actions = re.findall(r"uses: (.+)", WORKFLOW)
    assert actions
    for action in actions:
        assert re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", action), action


def test_no_run_goes_on_for_hours_or_after_a_newer_push():
    assert WORKFLOW.count("timeout-minutes: ") == WORKFLOW.count("runs-on: ")
    assert "cancel-in-progress: true" in WORKFLOW


def test_a_command_that_fails_ends_its_step():
    """The shell goes on after `test -z "$(git status)"` when git fails, but not after an assignment."""
    for line in WORKFLOW.splitlines():
        assert "$(" not in line or re.fullmatch(r' +\w+="\$\([^()]+\)"', line), line


def test_the_workflow_calls_only_what_exists():
    assert set(re.findall(r" version: (.+)", WORKFLOW)) == {found(r"^\$UvVersion = '(.+?)'$", INSTALL)}
    scripts = re.findall(r"run: \./(.+)", WORKFLOW)
    assert scripts == [f"tests/deploy/{name}.ps1" for name in ("analyze", "run", "on-windows")]
    assert all((ROOT / name).is_file() for name in scripts)
    package = json.loads((ROOT / "dashboard" / "package.json").read_text(encoding="utf-8"))
    used = re.findall(r"npm (?:run )?(?!ci\b)(\w+)$", WORKFLOW, re.MULTILINE)
    assert set(used) == {"types", "check", "test", "build"}
    assert set(used) <= set(package["scripts"])


def test_the_real_run_knows_the_words_of_the_desk(config):
    """Otherwise only the run on Windows would tell, many minutes after the push."""
    real = (ROOT / "tests" / "deploy" / "on-windows.ps1").read_text(encoding="utf-8")
    failing = re.findall(r"'(\w+)'", found(r"^    \$wanted = ('terminal', .+?)$", real))
    lacking = {"terminal", "ai"} | ASK_THE_BROKER - {"login"}  # nobody has chosen an account there
    assert failing == [name for name in NAMES if name in lacking]

    alive, missing = (found(rf"\$Status -{operator} '(.+?)'", real) for operator in ("match", "notmatch"))
    with open_context(config) as ctx:
        never = status(ctx, NOW)
        for process in board.SILENCE:
            board.beat(ctx.db, process, NOW)
        now, later = status(ctx, NOW), status(ctx, NOW + timedelta(hours=1))
    assert [bool(re.search(alive, text)) for text in (never, now)] == [False, True]
    assert [bool(re.search(missing, text)) for text in (never, now, later)] == [True, False, True]


# -- the questions of install.ps1 to the desk -------------------------------------------------------

QUESTION = found(r"^    @'\n([^@]+)\n'@ \| & \$python - \$config$", INSTALL)
SIGNS_OF_LIFE = found(r"^    @'\n([^@]+)\n'@ \| & \$python - \$config \$Since 180$", INSTALL)
IT_STARTS = found(r"^    @'\n([^@]+)\n'@ \| & \$python - \$config \| Out-Null$", INSTALL)
STATES = re.findall(
    r"'(\w+)'",
    found(r"CHECK \(state IN\s+\((.+?)\)", files("desk.store").joinpath("schema.sql").read_text("utf-8")),
)
FINISHED = {"CLOSED", "REJECTED", "ABANDONED"}


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "moj desk" / "config" / "desk.toml"
    path.parent.mkdir(parents=True)
    path.write_text('[paths]\nstate = "stan"\n', encoding="utf-8")
    return path


def ask(config: Path, *more: object, question: str = QUESTION) -> subprocess.CompletedProcess[str]:
    words = [sys.executable, "-", str(config), *map(str, more)]
    return subprocess.run(words, input=question, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("mode", ["DRY_RUN", "DEMO"])
def test_everything_that_is_not_finished_keeps_the_desk_from_being_stopped(config, mode):
    assert set(STATES) > FINISHED
    with Database(config.parents[1] / "stan" / "desk.db") as db:
        for state in FINISHED:
            intent(db, state=state, mode=mode)
        assert ask(config).stdout == "0\n"
        for state in set(STATES) - FINISHED:
            intent(db, state=state, mode=mode)
        assert ask(config).stdout == f"{len(STATES) - len(FINISHED)}\n"


def test_a_desk_that_never_ran_has_nothing_open_and_gets_no_database_by_the_question(config):
    assert ask(config).stdout == "0\n"
    assert not (config.parents[1] / "stan").exists()


def test_a_database_that_cannot_be_read_is_no_reason_to_say_zero(config):
    state = config.parents[1] / "stan"
    state.mkdir()
    (state / "desk.db").write_bytes(b"to nie jest baza danych" * 100)
    done = ask(config)
    assert (done.returncode != 0, done.stdout) == (True, "")


def test_wrong_settings_are_named_in_a_sentence_while_the_desk_still_runs(config):
    config.write_text("[risk]\nper_trade = 0.5\n", encoding="utf-8")
    done = ask(config)
    assert done.returncode == 1
    assert done.stderr.startswith("BLAD: desk.toml: risk.per_trade: ")
    assert "Traceback" not in done.stderr


def test_every_process_counts_as_silent_until_it_has_spoken_since_the_stop(config):
    stopped, second = datetime(2026, 12, 22, 12, 0, 5, tzinfo=UTC), timedelta(seconds=1)

    def silent() -> set[str]:
        done = ask(config, int(stopped.timestamp()), 0, question=SIGNS_OF_LIFE)
        assert done.returncode == 0, done.stderr
        return set(filter(None, done.stdout.strip().split(", ")))

    with Database(config.parents[1] / "stan" / "desk.db") as db:
        assert silent() == set(LABELS.values())
        for process in board.SILENCE:
            board.beat(db, process, stopped - second)  # the last word of the desk that was stopped
        assert silent() == set(LABELS.values())
        board.beat(db, "trader", stopped + second, status="degraded", detail="terminal nie odpowiada")
        assert silent() == set(LABELS.values()) - {LABELS["trader"]}
        for process in board.SILENCE:
            board.beat(db, process, stopped)
        assert silent() == set()


def test_a_desk_that_cannot_be_asked_is_not_taken_for_a_living_one(config):
    config.write_text("[risk]\nper_trade = 0.5\n", encoding="utf-8")
    done = ask(config, 0, 0, question=SIGNS_OF_LIFE)
    assert (done.returncode, done.stdout) == (1, "")


def test_a_version_that_cannot_work_is_told_from_one_that_only_misses_the_terminal(config):
    assert ask(config, question=IT_STARTS).returncode == 0

    broken = ask(config, question=f'import sys\nsys.modules["desk.trader"] = None\n{IT_STARTS}')
    assert (broken.returncode, "desk.trader" in broken.stderr) == (1, True)

    # after the way back to an older version
    with Database(config.parents[1] / "stan" / "desk.db") as db, db.write() as con:
        con.execute("PRAGMA user_version = 99")
    newer = ask(config, question=IT_STARTS)
    assert (newer.returncode, newer.stderr[:6], "Traceback" in newer.stderr) == (1, "BLAD: ", False)

    config.write_text("[risk]\nper_trade = 0.5\n", encoding="utf-8")
    wrong = ask(config, question=IT_STARTS)
    assert (wrong.returncode, "risk.per_trade" in wrong.stderr) == (1, True)
