"""The `desk` command: what the owner can ask and decide from a terminal.

Every library is imported inside the command that needs it. So the help answers at once, and `desk kill`
works while the settings, the libraries or the database are broken.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import math
import re
import signal
import sqlite3
import sys
import tempfile
import tomllib
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from desk import switches
from desk.domain import Mode
from desk.store.db import Database, dumps, iso, log, parse

if TYPE_CHECKING:
    from desk.broker.base import Broker
    from desk.clock import Clock
    from desk.context import Context
    from desk.domain import Check

CONFIG = Path("config") / "desk.toml"
#: Command of each process, its name among the signs of life, and the module that does the work.
PROCESSES = {
    "run": ("trader", "desk.trader"),
    "collect": ("collector", "desk.collector"),
    "agents": ("agents", "desk.ai.runner"),
    "serve": ("api", "desk.api.app"),
}

#: A desk that cannot open its database tries this often and this long before it closes everything.
_TRIES, _PATIENCE = 9, timedelta(minutes=2)

_BY_HAND = "Handel zatrzymasz tez recznie: w terminalu MetaTrader 5 wylacz przycisk Algo Trading"
_CLOSING = (
    "Otwarte pozycje zamyka proces handlu, sprawdz to: desk status\n"
    "Gdy handel nie pracuje, zamknij je recznie w terminalu MetaTrader 5."
)
_STRATEGY = {"APPROVED": "dopuszczona", "EXPERIMENT": "eksperyment", "SUSPENDED": "wstrzymana"}
_PROPOSAL = {"NEW": "nowa", "ACCEPTED": "przyjeta", "REJECTED": "odrzucona"}


class _Refused(Exception):
    """The command does not do it, or could not; the message tells the owner why."""


class _NoDatabase(_Refused):
    """The database cannot be opened."""


def main(argv: Sequence[str] | None = None, clock: Clock | None = None) -> int:
    """Returns 0 when all is well and 1 when something was refused or failed. Wrong usage exits with 2."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")  # not every window can show every letter
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs addresses, and ours are secrets
    parser = _parser()
    args, rest = parser.parse_known_args(argv)
    if args.run is _kill and not any(word.startswith("--") for word in rest):
        args.reason, rest = [*args.reason, *rest], []  # a loss of "-5%" is no option
    if rest and args.run is not _lab:
        parser.error(f"nie rozumiem: {' '.join(rest)}")
    if args.run is None:
        parser.print_help()
        return 2
    args.rest, args.clock = rest, clock
    try:
        code: int | None = args.run(args)
    except _Refused as exc:
        print(f"BLAD: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("przerwano", file=sys.stderr)
        return 1
    return code or 0


# -- which desk ------------------------------------------------------------------------------------


def _config(given: Path | None) -> Path:
    """The settings file, which also tells where the desk lives.

    The project that this program is installed for comes first, wherever the command is typed. A missing file
    is refused. Otherwise a wrong directory would quietly get an empty desk of its own, and the kill switch
    of that one stops nothing.
    """
    for path in [given] if given else [Path(sys.prefix).parent / CONFIG, CONFIG]:
        if path.is_file():
            return path.resolve()
    raise _Refused(
        f"nie ma pliku ustawien {given or CONFIG} (katalog {Path.cwd()}):"
        " przejdz do katalogu projektu albo dodaj --config PLIK przed poleceniem"
    )


def state_of(config: Path) -> Path:
    """The state directory, read without judging the rest of the settings."""
    try:
        paths = tomllib.loads(config.read_text(encoding="utf-8-sig")).get("paths", {})
    except ValueError as exc:
        raise _Refused(f"{config}: niepoprawny plik TOML: {exc}") from exc
    return config.resolve().parent.parent / str(paths.get("state", "var"))


@contextmanager
def _desk(args: argparse.Namespace) -> Iterator[Context]:
    """Settings, secrets and database. An unexpected error inside is printed in full, but without secrets."""
    from desk.context import open_context

    config = _config(args.config)
    with ExitStack() as stack:
        try:
            ctx = stack.enter_context(open_context(config, state=args.state, clock=args.clock))
        except sqlite3.Error as exc:
            raise _NoDatabase(_no_database(args.state or state_of(config), exc)) from exc
        except UnicodeDecodeError as exc:  # the one in the settings file is a `RuntimeError` by now
            raise _Refused(f"plik .env nie jest zapisany w UTF-8, zapisz go jeszcze raz ({exc})") from exc
        except RuntimeError as exc:  # wrong settings, a database of a newer version
            raise _Refused(str(exc)) from exc
        except OSError as exc:  # no access, no such drive
            raise _NoDatabase(str(exc)) from exc
        try:
            yield ctx
        except _Refused:
            raise
        except Exception as exc:  # noqa: BLE001 - Python itself would print it with the secrets
            from desk.reports import discreet, private

            hide = private(ctx)
            print(discreet(traceback.format_exc(), hide), file=sys.stderr)
            if isinstance(exc, sqlite3.Error):
                what = _no_database(ctx.state_dir, exc)
            else:
                what = f"nieoczekiwany blad programu: {type(exc).__name__}: {exc}"
            raise _Refused(discreet(what, hide)) from None


def _no_database(state: Path, problem: sqlite3.Error) -> str:
    text = f"baza danych w katalogu {state} nie dziala ({problem})"
    if isinstance(problem, sqlite3.OperationalError):
        # locked, full or out of reach: nobody shall replace healthy books with an old copy
        return f"{text}; sprobuj jeszcze raz za minute"
    return f"{text}; kopie z ostatnich sesji: {state / 'backup'}"


def _say(ctx: Context, text: str) -> None:
    """Print what others have written: without secrets, and without characters that steer the terminal."""
    from desk.reports import discreet, private

    print(discreet(text, private(ctx)))


def _now(args: argparse.Namespace) -> datetime:
    """The time for commands that need it without a desk, or before they have one."""
    from desk.clock import SystemClock

    clock: Clock = args.clock or SystemClock()
    return clock.now()


def _reason(args: argparse.Namespace) -> str:
    if reason := " ".join(args.reason).strip():
        return reason
    raise _Refused("podaj powod, zostanie zapisany w dzienniku")


# -- stopping and allowing -------------------------------------------------------------------------


def _kill(args: argparse.Namespace) -> None:
    """The file alone stops the desk, and so does the entry in the database, so one of them may fail."""
    reason = " ".join([*args.words, *args.reason]).strip()
    try:
        state, doubt = _place_of_kill(args)
    except _Refused as exc:
        raise _Refused(f"wylacznik NIE jest wcisniety: {exc}. {_BY_HAND}") from exc

    def write_file() -> None:
        state.mkdir(parents=True, exist_ok=True)
        file = state / switches.KILL_FILE
        try:
            file.write_text(reason, encoding="utf-8")
        except (OSError, ValueError):
            if not file.is_file():  # an empty one stops the desk too: a full disk has no room for reasons
                raise

    def write_entry() -> None:
        with Database(state / "desk.db") as db:
            db.set_control("kill", "on", actor="cli", now=_now(args), reason=reason)

    ways = {f"plik {switches.KILL_FILE}": write_file}
    if (state / "desk.db").exists():
        ways["baza danych"] = write_entry
    elif not doubt:
        doubt = f"w katalogu {state} nie ma bazy danych, sprawdz --config i --state"
    pressed, problems = False, []
    for name, write in ways.items():
        try:
            write()
        except Exception as exc:  # noqa: BLE001 - whatever is broken, the other way may still work
            problems.append(f"{name}: {exc}")
            continue
        if not pressed:
            # at once: a locked database takes its time, and nobody should think meanwhile that it failed
            print("Wylacznik awaryjny jest wcisniety: nowe pozycje sie nie otworza.", flush=True)
        pressed = True
    if not pressed:
        raise _Refused(f"wylacznik NIE jest wcisniety ({'; '.join(problems)}). {_BY_HAND}")

    print(_CLOSING)
    if problems:
        print(f"Jedno z dwoch miejsc zapisu zawiodlo, drugie wystarcza ({problems[0]})")
    if doubt:
        raise _Refused(f"nie ma pewnosci, ze to ten desk: {doubt}. {_BY_HAND}")


def _place_of_kill(args: argparse.Namespace) -> tuple[Path, str]:
    """The state directory, and why it may be the wrong one. Broken settings must not protect the desk."""
    if args.state is not None:
        return args.state, ""
    config = _config(args.config)
    try:
        return state_of(config), ""
    except Exception as exc:  # noqa: BLE001 - the usual place is better than none
        usual = config.parent.parent / "var"
        return usual, f"{exc}; uzyto zwyklego katalogu {usual}"


def _unkill(args: argparse.Namespace) -> None:
    from desk.reports import halted

    with _desk(args) as ctx:
        if not switches.killed(ctx.db, ctx.state_dir):
            print("Wylacznik awaryjny nie jest wcisniety.")
            return
        reason = _reason(args)
        try:
            switches.release(ctx.db, ctx.state_dir, actor="cli", now=ctx.clock.now(), reason=reason)
        except ValueError as exc:
            raise _Refused(str(exc)) from exc
        print("Wylacznik awaryjny zwolniony.")
        if why := halted(ctx.db, switches.mode(ctx.db)):
            print(f"Dziala jeszcze blokada ryzyka: {why}. Zdejmuje ja: desk resume --reason ...")


def _resume(args: argparse.Namespace) -> None:
    from desk import riskbook

    with _desk(args) as ctx:
        try:
            peak = riskbook.resume(
                ctx.db, switches.mode(ctx.db), actor="cli", now=ctx.clock.now(), reason=_reason(args)
            )
        except ValueError as exc:
            raise _Refused(str(exc)) from exc
        since = f"nadal od szczytu {peak:.2f}" if peak else "od nowa, od obecnego kapitalu"
        print(f"Blokada ryzyka zdjeta. Obsuniecie liczy sie {since}.")


def _doctor(args: argparse.Namespace) -> None:
    with _desk(args) as ctx:
        if not _examined(ctx, for_demo=False):
            raise _Refused("nie wszystko jest gotowe, popraw to, co oznaczono BLAD")


def _examined(ctx: Context, *, for_demo: bool) -> bool:
    """Print every check. True when there are any and all of them hold."""
    from desk import doctor

    print("Sprawdzam, to moze potrwac kilka minut.", flush=True)
    with _broker(ctx) as broker:
        checks = doctor.examine(ctx, broker, for_demo=for_demo)
    for check in checks:
        _show(ctx, check)
    return bool(checks) and all(check.ok for check in checks)


@contextmanager
def _broker(ctx: Context) -> Iterator[Broker]:
    from desk.broker.mt5 import Mt5Broker
    from desk.doctor import GOLD

    broker = Mt5Broker(ctx.settings.broker, ctx.clock, gold=ctx.settings.symbols.get(GOLD, ""))
    try:
        yield broker
    finally:
        broker.close()


def _show(ctx: Context, check: Check) -> None:
    _say(ctx, f"{'ok' if check.ok else 'BLAD':<5} {check.name:<18} {check.detail}")


def _try_order(args: argparse.Namespace) -> None:
    from desk import tryout
    from desk.supervisor import AlreadyRunning, exclusive

    passed = None
    with _desk(args) as ctx:
        print("Otwieram i od razu zamykam najmniejsza pozycje na koncie demo.", flush=True)
        try:
            with (
                exclusive(ctx.state_dir / f"{tryout.KEY}.lock", ctx.clock),
                _until_stopped(),  # however often it is asked for, it cannot disturb the closing
                _broker(ctx) as broker,
            ):
                passed = tryout.attempt(ctx, broker, partial(_show, ctx), market=args.market)
        except AlreadyRunning as exc:
            raise _Refused(str(exc)) from exc
        if passed is None:
            raise _Refused("przerwano; sprawdz w terminalu, czy na rachunku nie ma otwartej pozycji")
        if not passed:
            raise _Refused("zlecenie nie przeszlo calej drogi, powod jest wyzej")
    print("Cala droga zlecenia dziala: program, terminal, broker i z powrotem.")


def _mode(args: argparse.Namespace) -> None:
    from desk.reports import unsettled

    with _desk(args) as ctx:
        if args.value == "demo":
            _allow_demo(ctx)
            return
        switches.set_mode(ctx.db, Mode.DRY_RUN, actor="cli", now=ctx.clock.now(), reason="desk mode dry")
        print("Tryb: SYMULACJA (DRY_RUN). Zlecenia nie trafiaja do brokera.")
        if count := len(unsettled(ctx.db, Mode.DEMO)):
            print(f"Uwaga: niezamkniete transakcje na rachunku demo: {count}. {_CLOSING}")


def _allow_demo(ctx: Context) -> None:
    """The only way to orders at a broker: every check holds and a person types the number of the account."""
    from desk.broker.mt5 import masked

    broker = ctx.settings.broker
    shown, account = masked(broker.login, broker.server), switches.mark(broker.login, broker.server)
    if _works_with_another(ctx, account):
        raise _Refused(
            "system pracuje jeszcze na poprzednim rachunku: uruchom system ponownie (install.ps1)"
            " i powtorz desk mode demo; tryb bez zmian"
        )
    if not _examined(ctx, for_demo=True):
        raise _Refused("popraw to, co oznaczono BLAD; tryb bez zmian")
    print(f"\nSystem bedzie sam skladal zlecenia na rachunku demo {shown}.")
    try:
        typed = input("Przepisz caly numer tego rachunku, zeby potwierdzic: ").strip()
    except (EOFError, RuntimeError):  # nobody is there to type: the input has ended or never was
        typed = ""
    if not broker.login or typed != str(broker.login):
        raise _Refused("to nie jest numer tego rachunku; tryb bez zmian")
    reason = f"po kontroli, {shown}"
    switches.set_mode(ctx.db, Mode.DEMO, actor="cli", now=ctx.clock.now(), reason=reason, account=account)
    print("Tryb: RACHUNEK DEMO (DEMO). Powrot do symulacji: desk mode dry")
    print("Zmiany w pliku ustawien dzialaja dopiero po ponownym uruchomieniu systemu.")
    if why := switches.killed(ctx.db, ctx.state_dir):
        print(f"Uwaga: handel jest nadal zatrzymany, {why}")


def _works_with_another(ctx: Context, account: str) -> bool:
    """A trader from before a change of the settings would take the consent for a mistake and undo it."""
    from desk import board

    trader, known = board.beats(ctx.db).get("trader"), board.read(ctx.db, board.SettingsView)
    return (
        trader is not None
        and trader.alive(ctx.clock.now())
        and known is not None
        and (known.value.account != account)
    )


def _experiments(args: argparse.Namespace) -> None:
    with _desk(args) as ctx:
        on = args.value == "on"
        switches.set_experiments(ctx.db, on, actor="cli", now=ctx.clock.now())
        who = "takze strategie bez dowodu skutecznosci" if on else "tylko strategie dopuszczone przez badania"
        print(f"Na rachunku demo moga handlowac {who}.")


# -- looking ---------------------------------------------------------------------------------------


def _status(args: argparse.Namespace) -> None:
    from desk.reports import status

    with _desk(args) as ctx:
        print(status(ctx, ctx.clock.now()))


def _report(args: argparse.Namespace) -> None:
    from desk.clock import is_session, trading_day
    from desk.quality import describe
    from desk.reports import daily
    from desk.supervisor import last_session

    with _desk(args) as ctx:
        now = ctx.clock.now()
        day, today = args.day or last_session(now), trading_day(now)
        if day > today:
            raise _Refused(f"dzien {day:%d.%m.%Y} jeszcze sie nie zaczal")
        # what holds the desk back now says nothing about a day in the past
        present = now if day in (today, last_session(now)) else None
        _say(ctx, daily(ctx.db, switches.mode(ctx.db), day, now=present))
        if day == today and is_session(day):
            print("Ten dzien jeszcze trwa, wynik moze sie zmienic.")
        elif quotes := describe(ctx.store, day):
            print(quotes)


# -- strategies and proposals ----------------------------------------------------------------------


def _strategies(args: argparse.Namespace) -> None:
    from desk import registry

    with _desk(args) as ctx:
        entries = registry.entries(ctx.db)
        if not entries:
            print("Brak strategii. Wczytuje je z badania proces handlu, gdy pierwszy raz sie polaczy.")
        for entry in entries:
            changed = "" if entry.current else "; kod albo rynki zmienily sie od badan, wiec nie handluje"
            _say(ctx, f"{_STRATEGY[entry.status]:<12} {entry.id:<28} {entry.reason}{changed}")


def _change_strategy(args: argparse.Namespace) -> None:
    from desk import registry

    change = registry.suspend if args.change == "suspend" else registry.resume
    with _desk(args) as ctx:
        try:
            change(ctx.db, args.id, actor="cli", now=ctx.clock.now(), reason=_reason(args))
        except registry.RegistryError as exc:
            raise _Refused(str(exc)) from exc
        print(f"{args.id}: {'wstrzymana' if args.change == 'suspend' else 'znowu moze handlowac'}")


def _proposals(args: argparse.Namespace) -> None:
    with _desk(args) as ctx:
        rows = ctx.db.query("SELECT * FROM proposals ORDER BY status != 'NEW', id DESC LIMIT 50")
        if not rows:
            print("Brak propozycji.")
        for row in rows:
            content = json.loads(row["payload"])
            reason = content.pop("reason", "")
            day = f"{date.fromisoformat(row['ts'][:10]):%d.%m.%Y}"
            text = " ".join(f"{day} {row['source']} {row['kind']}: {dumps(content)} {reason}".split())
            _say(ctx, f"{row['id']:<4} {_PROPOSAL[row['status']]:<9} {text}")


def _decide(args: argparse.Namespace) -> None:
    note = " ".join(args.note).strip()
    with _desk(args) as ctx, ctx.db.write() as con:
        now = ctx.clock.now()
        row = con.execute("SELECT status FROM proposals WHERE id = ?", (args.id,)).fetchone()
        if row is None:
            raise _Refused(f"nie ma propozycji {args.id}")
        if row["status"] != "NEW":
            raise _Refused(f"propozycja {args.id} jest juz {_PROPOSAL[row['status']]}")
        con.execute(
            "UPDATE proposals SET status = ?, decided_at = ?, decided_by = 'cli', note = ? WHERE id = ?",
            (args.status, iso(now), note, args.id),
        )
        payload = {"message": f"propozycja {args.id} {_PROPOSAL[args.status]}", "note": note}
        log(con, "cli", "ai", payload, now=now, ref=f"proposal:{args.id}")
    print(f"Propozycja {args.id}: {_PROPOSAL[args.status]}.")
    if args.status == "ACCEPTED":
        print("To niczego nie uruchamia: strategie trzeba dopisac do programu i zbadac.")


# -- the database ----------------------------------------------------------------------------------


def _backup(args: argparse.Namespace) -> None:
    with _desk(args) as ctx:
        target = ctx.state_dir / "backup" / f"desk-{ctx.clock.now():%Y-%m-%d-%H%M%S}.db"
        print(f"Kopia sprawdzona, wpisow w dzienniku: {_copy(ctx, target)}\n{target}")


def _verify(args: argparse.Namespace) -> None:
    # Windows may still be holding a file that was just closed, for example for its virus scanner
    temporary = tempfile.TemporaryDirectory(prefix="desk-", ignore_cleanup_errors=True)
    with _desk(args) as ctx, temporary as folder:
        count = _copy(ctx, Path(folder) / "kopia.db")
        print(f"Baza zdrowa, dziennik nienaruszony, wpisow w dzienniku: {count}")


def _copy(ctx: Context, target: Path) -> int:
    from desk.supervisor import Damaged, checked_copy

    try:
        return checked_copy(ctx.db, target, ctx.clock.now())
    except Damaged as exc:
        raise _Refused(f"{exc}; dobre kopie sa w {ctx.state_dir / 'backup'}") from exc
    except (OSError, sqlite3.Error) as exc:
        raise _Refused(f"nie udalo sie zrobic kopii bazy: {exc}") from exc


# -- the lab and the replay ------------------------------------------------------------------------


def _lab(args: argparse.Namespace) -> int:
    from desk.lab import cli

    with _desk(args) as ctx:
        return cli.main([*args.first, *args.rest], ctx)


def _replay(args: argparse.Namespace) -> None:
    """Simulated trades must never get into the books of a desk that works."""
    from desk.clock import trading_day
    from desk.performance import opening
    from desk.recordings import describe
    from desk.reports import daily
    from desk.supervisor import AlreadyRunning, exclusive
    from desk.trader import prepare, replay

    live, elsewhere = state_of(_config(args.config)), "podaj inny --state albo zadnego"
    args.state = args.state or live / "replay" / f"{_now(args):%Y-%m-%d-%H%M%S}"
    if args.state.resolve() == live.resolve():
        raise _Refused(f"odtwarzanie nie moze pisac do bazy pracujacego systemu: {elsewhere}")
    with _desk(args) as ctx:
        if _played(ctx):
            raise _Refused(f"w katalogu {ctx.state_dir} sa juz zapisane wyniki: {elsewhere}")
        this = f'desk --state "{ctx.state_dir}"'
        with _until_stopped():
            try:
                with exclusive(ctx.state_dir / "trader.lock", ctx.clock):
                    try:
                        recording = prepare(ctx, start=args.start, days=args.days)
                    except ValueError as exc:
                        raise _Refused(str(exc)) from exc
                    print(describe(recording))
                    print("Jedna sesja moze potrwac kilka minut, przerywa Ctrl+C.")
                    panel = f"{this} serve --port {ctx.settings.api.port + 1}"
                    print(f"Podglad w panelu, z drugiego okna: {panel}", flush=True)
                    replay(ctx, recording, speed=args.speed)
            except AlreadyRunning as exc:
                raise _Refused(str(exc)) from exc
        if last := _played(ctx):
            _say(ctx, f"\n{daily(ctx.db, Mode.DRY_RUN, trading_day(last))}")
            print(f"Inne dni: {this} report --day RRRR-MM-DD")
            if recording.feed:  # the desk has seen the prices of its broker, and no others
                # who was interrupted may not have asked the strategies in the last minute any more
                _compare(ctx, live, opening(recording.sessions[0]), last)


def _compare(ctx: Context, live: Path, start: datetime, end: datetime) -> None:
    """Has the desk that lives there heard the same signals as this replay?"""
    from desk.comparison import compare, describe

    try:
        found = compare(ctx.db.path, live / "desk.db", start, end)
    except sqlite3.Error as exc:
        raise _Refused(f"sygnalow nie da sie porownac, {_no_database(live, exc)}") from exc
    _say(ctx, f"\n{describe(found)}")


def _played(ctx: Context) -> datetime | None:
    """The latest moment that the books in this directory know."""
    row = ctx.db.one("SELECT MAX(ts) AS last FROM equity")
    return parse(row["last"]) if row and row["last"] else None


# -- processes -------------------------------------------------------------------------------------


def _up(args: argparse.Namespace) -> None:
    from desk import supervisor

    with _until_stopped():
        _demand_database(args)
        with _desk(args) as ctx:
            panel = f"http://localhost:{ctx.settings.api.port}"
            print(f"Uruchamiam. Panel: {panel}, zatrzymanie: Ctrl+C", flush=True)
            try:
                supervisor.run(ctx, _config(args.config))
            except supervisor.AlreadyRunning as exc:
                raise _Refused(f"{exc}. Jego stan pokazuje: desk status") from exc


def _demand_database(args: argparse.Namespace) -> None:
    """Without its database the desk cannot look after a position, and an earlier start may have left one.

    What cannot be opened for two minutes closes them all, as it does while the desk is running.
    """
    from desk.clock import SystemClock
    from desk.config import load

    config, clock = _config(args.config), args.clock or SystemClock()
    try:
        settings = load(config)
    except (RuntimeError, OSError) as exc:
        raise _Refused(str(exc)) from exc
    began, trouble = clock.now(), ""
    for _ in range(_TRIES):
        try:
            with _desk(args):
                return
        except _NoDatabase as exc:
            if not trouble:
                print(f"{exc}; probuje dalej przez dwie minuty", file=sys.stderr, flush=True)
            trouble = str(exc)
        if clock.now() - began >= _PATIENCE:
            break
        try:
            clock.sleep(_PATIENCE.total_seconds() / (_TRIES - 1))
        except KeyboardInterrupt:  # asked to stop: then at once
            break

    from desk.supervisor import AlreadyRunning, exclusive
    from desk.trader import rescue

    with ExitStack() as stack:
        try:
            stack.enter_context(
                exclusive((args.state or state_of(config)) / "trader.lock", clock, patience=10)
            )
        except AlreadyRunning as exc:  # it does the same by itself
            raise _Refused(f"{trouble}; {exc}") from exc
        except OSError:  # where nobody can write, no other desk works either
            pass
        raise _Refused(f"{trouble}; pozycje na rachunku: {rescue(settings, clock)}")


def _work(args: argparse.Namespace) -> None:
    from desk.supervisor import AlreadyRunning, exclusive

    process, module = PROCESSES[args.process]
    with _until_stopped():
        if process == "trader":
            _demand_database(args)
        with _desk(args) as ctx:
            if port := getattr(args, "port", None):
                panel = ctx.settings.api.model_copy(update={"port": port})
                ctx = replace(ctx, settings=ctx.settings.model_copy(update={"api": panel}))
            try:
                # a predecessor that is just being stopped needs a moment
                with exclusive(ctx.state_dir / f"{process}.lock", ctx.clock, patience=10):
                    import_module(module).run(ctx)
            except AlreadyRunning as exc:
                raise _Refused(str(exc)) from exc


@contextmanager
def _until_stopped() -> Iterator[None]:
    """Every polite request to stop ends the work in the same way, and further ones do not disturb it."""
    names = ("SIGINT", "SIGTERM", "SIGBREAK", "SIGHUP")
    requests = [getattr(signal, name) for name in names if hasattr(signal, name)]

    def stop(*_: object) -> None:
        for request in requests:
            signal.signal(request, signal.SIG_IGN)
        raise KeyboardInterrupt

    before = {request: signal.signal(request, stop) for request in requests}
    try:
        yield
    except KeyboardInterrupt:
        pass
    finally:
        for request, handler in before.items():
            signal.signal(request, handler)


# -- the command line ------------------------------------------------------------------------------

#: What argparse says, and what the owner reads instead.
_ERRORS = (
    (r"the following arguments are required: (.+)", r"brakuje: \1"),
    (r"argument .+?: invalid choice: (.+?) \(choose from (.+)\)", r"nieznane slowo \1, mozliwe: \2"),
    (r"argument (.+?): expected .+", r"\1: podaj wartosc"),
    (r"argument (.+?): invalid .+ value: (.+)", r"\1: nieprawidlowa wartosc \2"),
)


class _Formatter(argparse.HelpFormatter):
    def add_usage(self, usage: Any, actions: Any, groups: Any, prefix: str | None = None) -> None:
        super().add_usage(usage, actions, groups, "uzycie: " if prefix is None else prefix)


class _Parser(argparse.ArgumentParser):
    """argparse speaks English and the owner reads Polish."""

    def __init__(self, *, add_help: bool = True, **options: Any) -> None:
        super().__init__(add_help=False, formatter_class=_Formatter, **options)
        self._positionals.title, self._optionals.title = "argumenty", "opcje"
        if add_help:
            self.add_argument("-h", "--help", action="help", help="pokaz ten opis")

    def error(self, message: str) -> NoReturn:
        for english, polish in _ERRORS:
            message = re.sub(english, polish, message)
        self.exit(2, f"BLAD: {message}\nOpis: {self.prog} --help\n")


def _parser() -> _Parser:
    parser = _Parser(prog="desk", description="Day trading na rachunku demo w MetaTrader 5.")
    parser.add_argument("--config", type=Path, metavar="PLIK", help="ustawienia, domyslnie config/desk.toml")
    parser.add_argument(
        "--state", type=Path, metavar="KATALOG", help="baza i logi, domyslnie wedlug ustawien"
    )
    parser.set_defaults(run=None)
    commands = parser.add_subparsers(title="polecenia", metavar="POLECENIE")

    def add(name: str, run: Callable[[argparse.Namespace], int | None], text: str, **more: Any) -> _Parser:
        command = commands.add_parser(name, help=text, description=f"{text[0].upper()}{text[1:]}.")
        command.set_defaults(run=run, **more)
        return command

    add("status", _status, "stan systemu na jednym ekranie")
    report = add("report", _report, "podsumowanie dnia, domyslnie ostatniej zakonczonej sesji")
    report.add_argument("--day", type=date.fromisoformat, metavar="RRRR-MM-DD", help="wybrany dzien")
    add("doctor", _doctor, "sprawdz, czy wszystko jest gotowe do pracy")
    trial = add("try-order", _try_order, "otworz i od razu zamknij najmniejsza pozycje na koncie demo")
    trial.add_argument("market", nargs="?", default="", metavar="RYNEK", help="domyslnie zloto")

    kill = add("kill", _kill, "WYLACZNIK AWARYJNY: zatrzymaj handel natychmiast")
    kill.add_argument("words", nargs="*", metavar="POWOD", help="to samo co --reason")
    kill.add_argument("--reason", nargs="*", default=[], metavar="POWOD", help="mozna go pominac")
    _with_reason(add("unkill", _unkill, "zwolnij wylacznik awaryjny"))
    _with_reason(add("resume", _resume, "zdejmij blokade handlu, ktora sama nie mija"))
    mode = add("mode", _mode, "tryb: dry to symulacja, demo to zlecenia na rachunku demo (po kontroli)")
    mode.add_argument("value", choices=("dry", "demo"), metavar="dry|demo")
    experiments = add("experiments", _experiments, "czy strategie bez dowodu moga handlowac na rachunku demo")
    experiments.add_argument("value", choices=("on", "off"), metavar="on|off")

    strategy = add("strategy", _strategies, "lista strategii, wstrzymanie i przywrocenie jednej z nich")
    changes = strategy.add_subparsers(title="polecenia", metavar="list|suspend|resume", required=True)
    changes.add_parser("list", help="pokaz strategie")
    for word, text in (("suspend", "wstrzymaj nowe transakcje strategii"), ("resume", "przywroc strategie")):
        change = changes.add_parser(word, help=text)
        change.set_defaults(run=_change_strategy, change=word)
        change.add_argument("id", metavar="STRATEGIA")
        _with_reason(change)

    proposals = add("proposals", _proposals, "propozycje agentow AI: lista, przyjecie, odrzucenie")
    decisions = proposals.add_subparsers(title="polecenia", metavar="accept|reject")
    for word, status in (("accept", "ACCEPTED"), ("reject", "REJECTED")):
        decision = decisions.add_parser(word, help=f"propozycja {_PROPOSAL[status]}")
        decision.set_defaults(run=_decide, status=status)
        decision.add_argument("id", type=int, metavar="NUMER")
        decision.add_argument("--note", nargs="+", default=[], metavar="UZASADNIENIE")

    add("backup", _backup, "zrob i sprawdz kopie bazy danych")
    add("verify", _verify, "sprawdz baze danych i to, czy nikt nie zmienil dziennika")
    add("up", _up, "uruchom caly system i pilnuj go (robi to zadanie Desk w Windows)")
    texts = {"run": "handel", "collect": "zbieranie notowan", "agents": "agenci AI", "serve": "panel"}
    processes = {
        name: add(name, _work, f"sam proces: {text} (zwykle uruchamia go desk up)", process=name)
        for name, text in texts.items()
    }
    port = "inny niz w ustawieniach, dla drugiego panelu"
    processes["serve"].add_argument("--port", type=_number(int, 1024, 65535), metavar="N", help=port)

    for name, first, text in (
        ("lab", [], "laboratorium strategii: import, research, holdout, stops"),
        ("import-histdata", ["import"], "wczytaj archiwa ZIP z histdata.com"),
    ):
        # everything after these words is for the lab to understand
        commands.add_parser(name, help=text, add_help=False).set_defaults(run=_lab, first=first)
    replay = add("replay", _replay, "pokaz prace systemu na danych z przeszlosci, w osobnym katalogu")
    since = "od ktorego dnia"
    replay.add_argument("--start", type=date.fromisoformat, required=True, metavar="RRRR-MM-DD", help=since)
    replay.add_argument("--days", type=_number(int, 1), default=5, metavar="N", help="ile dni, domyslnie 5")
    speed = "ile razy szybciej niz naprawde; 0, czyli domyslnie, bez czekania"
    replay.add_argument("--speed", type=_number(float, 0), default=0.0, metavar="X", help=speed)
    return parser


def _with_reason(command: argparse.ArgumentParser) -> None:
    text = "zostanie zapisany w dzienniku"
    command.add_argument("--reason", nargs="+", required=True, metavar="POWOD", help=text)


def _number(kind: Callable[[str], float], least: float, most: float = math.inf) -> Callable[[str], float]:
    def read(text: str) -> float:
        if not least <= (number := kind(text)) <= most:
            raise ValueError(text)
        return number

    return read
