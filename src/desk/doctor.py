"""Everything that has to hold before the desk may trade, asked in a fixed order and answered in Polish.

A detail that begins with "uwaga" belongs to a check that has passed and still deserves a look: the
desk is safe like this, but it will do less than its owner may expect.
"""

from __future__ import annotations

import os
import shutil
import socket
import sqlite3
import struct
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cached_property
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import NamedTuple

import anthropic
import numpy as np
import polars as pl

from desk import registry, riskbook, scanner, switches, tryout
from desk.ai.client import AiUnavailable, connect, introduce, strange
from desk.broker.base import Broker, BrokerError
from desk.broker.choose import Choice, choose
from desk.broker.mt5 import masked
from desk.clock import Clock, is_session, trading_day
from desk.context import Context
from desk.domain import Account, Check, Mode, Side, Terminal
from desk.history import reaches
from desk.lab import stops
from desk.lab.report import LabReport, load
from desk.lab.stops import Stops
from desk.markets import MARKETS
from desk.quant.bars import Bars, Floats, resample, to_micros
from desk.quant.daily import average_range
from desk.quant.strategies.common import RANGE_DAYS, calendar_days
from desk.quant.strategy import code_fingerprint
from desk.releases import missing, official
from desk.risk import RiskState, allowance
from desk.store.db import JournalBroken

NAMES = (
    "python",
    "config",
    "disk",
    "database",
    "strategies",
    "calendar",
    "clock",
    "terminal",
    "build",
    "account",
    "login",
    "server_time",
    "symbols",
    "spreads",
    "sizing",
    "history",
    "foreign_positions",
    "try_order",
    "mcp_ports",
    "session",
    "ai",
    "alerts",
)
GOLD = "XAUUSD"
#: Of December 2026. With builds around 6230 several users could not connect from Python (-10005).
OLDEST_BUILD = 6380
HISTORY = timedelta(days=200)

_FREE_BYTES = 5e9
_CLOCK_SECONDS = 2.0
_TOLERANCE = 0.05
#: A small account cannot follow every signal, but with clearly less than half of them it does little.
_FEW = 0.4
#: The studied strategies earn little. With twice the costs hardly anything is left on the indices.
_DEAR = 2.0
#: A part that has outgrown `capital` by less than a tenth risks hardly more than its owner has chosen.
_MORE = 1.1
#: Sessions that may be missing in the history: a broker can stay closed on a local holiday.
_HOLES = 3
#: What to do when the terminal has minutes of only a short time.
_LENGTHEN = "ustaw Tools > Options > Charts > Max. bars in chart na Unlimited i uruchom terminal ponownie"
#: Local servers through which any program, also a language model, could place orders past the desk.
_MCP_PORTS = {
    22345: "w MetaEditorze (Tools > Options > MCP)",
    22346: "w terminalu (Tools > Options > MCP, Enable internal server)",
}
#: Troubles of the service of the language models that need nobody's help.
_PASSES = {"connection", "timeout", "rate_limit", "overloaded", "server"}
_TIME_SERVERS = (("time.cloudflare.com", 123), ("time.google.com", 123), ("time.windows.com", 123))
_SECONDS_1900_TO_1970 = 2_208_988_800


class Probe:
    """The questions to the computer itself, apart so that tests can answer them."""

    def python(self) -> tuple[int, int, int]:
        return sys.version_info[:3]

    def package(self, name: str) -> str:
        """Installed version; raises `PackageNotFoundError`."""
        return version(name)

    def free_bytes(self, path: Path) -> float:
        """Free space on the disk of a path that need not exist yet."""
        there = next((p for p in (path, *path.parents) if p.exists()), None)
        if there is None:  # Windows itself would not say what is missing
            raise OSError(f"nie ma dysku, na ktorym ma byc {path}")
        return shutil.disk_usage(there).free

    def clock_error(self, clock: Clock) -> float:
        """Seconds by which our clock runs ahead of the first time server that answers."""
        problems = []
        for address in _TIME_SERVERS:
            try:
                return _ahead_of(address, clock)
            except OSError as exc:
                problems.append(f"{address[0]}: {exc}")
        raise OSError(
            "zaden serwer czasu nie odpowiedzial, sprawdz internet i czy zapora przepuszcza UDP 123"
            f" ({'; '.join(problems)})"
        )

    def port_open(self, port: int) -> bool:
        """Does a program on this computer listen there? Without a clear answer an `OSError`."""
        try:
            # Windows can knock at a closed port for two seconds before it reports the refusal
            with socket.create_connection(("127.0.0.1", port), timeout=6):
                return True
        except ConnectionRefusedError:
            return False

    def models(self, key: str, names: Iterable[str]) -> None:
        """Does the key open these language models? Costs nothing. Raises `AiUnavailable`."""
        with anthropic.DefaultHttpxClient(follow_redirects=False) as line:
            introduce(connect(key, lambda: None, line), names)

    def interactive(self) -> bool | None:
        """Do we run on somebody's desktop, without which the terminal does not work? Windows only."""
        if sys.platform != "win32":
            return None
        import ctypes

        session = ctypes.c_ulong()
        if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
            raise ctypes.WinError()
        return session.value != 0  # session 0 belongs to services


_THIS_COMPUTER = Probe()


def examine(
    ctx: Context, broker: Broker | None, *, for_demo: bool, probe: Probe = _THIS_COMPUTER
) -> list[Check]:
    """Every check of `NAMES`, whatever happens. Connects the broker itself and leaves it connected.

    With `for_demo` the answers decide whether orders may be sent, so what is only a remark for the
    simulated account becomes a refusal. It can take minutes: the terminal may have to start first and to
    download half a year of bars.
    """
    exam = _Exam(ctx, broker, for_demo, probe)
    return [_answer(name, getattr(exam, name)) for name in NAMES]


class _Problem(Exception):
    """The answer is no, for this reason."""


@dataclass(frozen=True)
class _Stake:
    """What the desk plays with on the connected demo account."""

    account: Account
    begun: bool
    """It has looked at this account before. Otherwise the amounts are those of its first look."""
    part: float
    """Its share of the balance."""
    beyond: float
    free: float
    """Its margin that no position blocks."""
    limit: float
    """Money that one trade may risk now."""
    eased: bool
    """That is half of the usual risk, after losses."""


class _Past(NamedTuple):
    """The history of one market."""

    bars: Bars
    """Hourly ones."""
    first: datetime
    """Its first minute."""
    reason: str
    """Why the terminal did not go further."""


def _answer(name: str, question: Callable[[], str]) -> Check:
    passed = False
    try:
        text, passed = question(), True
    except (_Problem, BrokerError, JournalBroken) as exc:
        text = str(exc)
    except Exception as exc:  # noqa: BLE001 - what cannot be checked has not passed
        text = f"nie udalo sie sprawdzic: {type(exc).__name__}: {exc}"
    return Check(name, passed, " ".join(text.split()))


class _Exam:
    """One method for every name. They run in order: `terminal` connects for those after it."""

    def __init__(self, ctx: Context, broker: Broker | None, for_demo: bool, probe: Probe) -> None:
        self._ctx, self._broker, self._for_demo, self._probe = ctx, broker, for_demo, probe
        self._state: Terminal | None = None
        self._clockless = ""
        """Why the connected broker cannot tell any time."""
        self._read: dict[str, _Past] = {}
        """What the terminal has given so far."""

    # -- the computer and the program --------------------------------------------------------

    def python(self) -> str:
        running = self._probe.python()
        name = f"Python {'.'.join(map(str, running))}"
        if not (3, 12) <= running[:2] <= (3, 14):
            raise _Problem(f"{name}, a potrzebny jest 3.12, 3.13 albo 3.14")
        try:
            return f"{name}, MetaTrader5 {self._probe.package('MetaTrader5')}"
        except PackageNotFoundError as exc:
            raise _Problem(f"{name}, ale brak pakietu MetaTrader5 (istnieje tylko dla Windows)") from exc

    def config(self) -> str:
        risk = self._ctx.settings.risk
        each, day = f"{risk.per_trade:.2%} na transakcje", f"najwyzej {risk.daily_loss:.1%} straty dziennie"
        text = f"{'uwaga: TRYB RYZYKOWNY:' if risk.risky else 'ryzyko'} {each}, {day}"
        if risk.drawdown < 1:
            return f"{text} i {risk.drawdown:.0%} od szczytu"
        return f"{text}, zadna strata od szczytu go nie zatrzyma, wiec moze przepasc cale konto"

    def disk(self) -> str:
        free = min(self._probe.free_bytes(p) for p in (self._ctx.settings.data_dir, self._ctx.state_dir))
        if free < _FREE_BYTES:
            raise _Problem(f"wolne tylko {free / 1e9:.1f} GB, potrzeba {_FREE_BYTES / 1e9:.0f} GB")
        return f"wolne {free / 1e9:.0f} GB"

    def database(self) -> str:
        try:
            result = self._ctx.db.query("PRAGMA integrity_check")[0][0]
        except sqlite3.OperationalError:  # busy or not readable now, which is no damage
            raise
        except sqlite3.DatabaseError as exc:
            result = str(exc)
        if result != "ok":
            raise _Problem(
                f"baza jest uszkodzona ({result}): zatrzymaj system i przywroc ostatnia kopie z"
                f" {self._ctx.state_dir / 'backup'}"
            )
        return f"baza zdrowa, dziennik nienaruszony, wpisow: {self._ctx.db.verify_journal()}"

    def strategies(self) -> str:
        try:
            report = self._study
        except ValueError as exc:
            raise _Problem("results.json: raport z badan uszkodzony albo z innej wersji programu") from exc
        except registry.RegistryError as exc:
            raise _Problem(
                f"results.json: {exc}; system tego nie przyjmie i zostaje przy poprzednich wynikach,"
                " przywroc plik, ktory przyszedl z programem"
            ) from exc
        if report is None:
            return "uwaga: brak raportu z badan, wiec zadna strategia nie moze handlowac"
        if report.code != code_fingerprint():
            raise _Problem(
                f"strategie zmienily sie od badan (zbadany kod {report.code}, obecny {code_fingerprint()}):"
                " potrzebna jest zbadana wersja programu albo nowe badania"
            )
        count = Counter(trial.verdict for trial in report.trials)
        text = (
            f"badania z {report.created:%d.%m.%Y}, dopuszczone: {count['APPROVED']},"
            f" eksperymentalne: {count['EXPERIMENT']}"
        )
        if count["APPROVED"] or (count["EXPERIMENT"] and switches.experiments(self._ctx.db)):
            return text
        if count["EXPERIMENT"]:
            return f"uwaga: {text}; na koncie demo zagraja dopiero po poleceniu: desk experiments on"
        return f"uwaga: {text}; system bedzie tylko obserwowal rynek"

    def calendar(self) -> str:
        if lacking := missing(official(), self._ctx.clock.now()):
            raise _Problem(f"brak terminow: {', '.join(lacking)}; zaktualizuj program")
        last = {release.kind: release.time for release in official()}  # the latest of each kind
        return f"terminy publikacji znane do {min(last.values()):%Y-%m-%d}, potem zaktualizuj program"

    def clock(self) -> str:
        error = self._probe.clock_error(self._ctx.clock)
        if abs(error) > _CLOCK_SECONDS:
            raise _Problem(
                f"zegar komputera {'spieszy sie' if error > 0 else 'spoznia sie'} o {abs(error):.1f} s:"
                " wlacz synchronizacje czasu w ustawieniach Windows"
            )
        return f"zegar komputera dokladny do {abs(error):.2f} s"

    # -- the terminal and the account --------------------------------------------------------

    def terminal(self) -> str:
        if self._broker is None:
            raise _Problem("program dziala bez polaczenia z MetaTraderem")
        try:
            self._broker.connect()
        except BrokerError as exc:
            self._clockless = str(exc)
        self._state = self._broker.terminal()  # tells the reason itself when nothing is connected
        if not self._state.connected:
            raise _Problem("terminal nie ma polaczenia z serwerem brokera")
        if not self._state.trade_allowed:
            raise _Problem(
                "handel automatyczny jest wylaczony: wlacz przycisk Algo Trading, a w Tools > Options >"
                " Expert Advisors zezwol na handel z Pythona"
            )
        return f"polaczony z brokerem, handel automatyczny wlaczony, ping {self._state.ping_ms:.0f} ms"

    @property
    def _market(self) -> Broker:
        """The connected broker. The reason why there is none has already been told by `terminal`."""
        if self._broker is None or self._state is None:
            raise _Problem("nie sprawdzono: brak polaczenia z terminalem")
        return self._broker

    @property
    def _timed(self) -> Broker:
        """The same for prices, bars and positions, which nobody can read without the server's clock."""
        broker = self._market
        if self._clockless:
            raise _Problem("nie sprawdzono: nieznany czas serwera brokera")
        return broker

    def build(self) -> str:
        build = self._market.terminal().build
        if build < OLDEST_BUILD:
            raise _Problem(
                f"terminal {build} jest za stary, potrzebny co najmniej {OLDEST_BUILD}: zaloguj sie w nim"
                " do brokera, sam pobierze aktualizacje"
            )
        return f"terminal {build}"

    def account(self) -> str:
        stake, capital = self._stake, self._ctx.settings.risk.capital
        found, plays = stake.account, "gra" if stake.begun else "zagra"
        shown = masked(found.login, found.server)
        if not found.is_demo:
            raise _Problem(f"rachunek {shown} nie jest kontem demo, a system pracuje tylko na demo")
        if not found.trade_allowed:
            raise _Problem(f"na rachunku {shown} programy nie moga handlowac (haslo inwestora?)")
        kind = "hedging" if found.hedging else "netting"
        text = f"konto demo {shown}, saldo {found.balance:.2f} {found.currency}, {kind}"
        if capital is None:
            return text
        if stake.part <= 0:
            text = f"{text}, poza systemem {stake.beyond:.2f}, wiec dla systemu nic nie zostalo"
            return f"uwaga: {text}; po poleceniu desk resume zacznie od nowa"
        wanted = f"niz capital w desk.toml ({capital:.2f})"
        if found.balance < capital and not stake.beyond:
            return f"uwaga: {text}, mniej {wanted}, wiec system {plays} caloscia"
        text = f"{text}, system {plays} kwota {stake.part:.2f}"
        if stake.part > capital * _MORE:
            return f"uwaga: {text}, wiecej {wanted}, bo wplaty i zyski naleza do jego czesci"
        return text

    @cached_property
    def _stake(self) -> _Stake:
        """By the books of the demo account, as the trader reads them. The simulation has its own account."""
        account, limits = self._market.account(), self._ctx.settings.risk
        name = f"{account.login}@{account.server}"
        known = riskbook.seen(self._ctx.db, Mode.DEMO, limits, name, account.equity)
        beyond = known["beyond"] if known else max(account.balance - (limits.capital or account.balance), 0)
        own = account.without(beyond)
        peak = own.equity
        if known:  # money that has come since then raises it, as it will at the trader's next look
            come = riskbook.untraded(self._ctx.db, Mode.DEMO, account.balance) - known["paid_in"]
            peak = known["high_water"] + max(come, 0.0)
        state = RiskState(
            balance=own.balance,
            equity=own.equity,
            day_start=own.equity,
            peak=peak,
            halted="",
            exposures=(),
            trades_today=0,
        )
        limit, usual = allowance(state, limits), limits.per_trade * min(own.balance, own.equity)
        return _Stake(
            account=account,
            begun=known is not None,
            part=own.balance,
            beyond=beyond,
            free=own.margin_free,
            limit=max(limit, 0.0),
            eased=limit < usual,
        )

    def login(self) -> str:
        chosen, where = self._ctx.settings.broker, "w config/desk.toml, sekcja [broker]"
        if chosen.login and not chosen.server:
            raise _Problem(f"podano numer konta bez nazwy serwera: uzupelnij server {where}")
        if not chosen.login:
            todo = f"wpisz numer (login) i serwer (server) konta demo {where}"
            if self._for_demo:
                raise _Problem(todo)
            return f"uwaga: przed wlaczeniem trybu demo {todo}"
        found = self._market.account()
        if (found.login, found.server) != (chosen.login, chosen.server):
            raise _Problem(
                f"w terminalu jest rachunek {masked(found.login, found.server)},"
                f" a wybrany to {masked(chosen.login, chosen.server)}"
            )
        return f"system pracuje tylko na rachunku {masked(chosen.login, chosen.server)}"

    # -- the market --------------------------------------------------------------------------

    def server_time(self) -> str:
        zone = getattr(self._market, "zone", None)
        if zone is None:
            raise _Problem(self._clockless or "nie wiadomo, wedlug jakiej strefy chodzi zegar serwera")
        return f"zegar serwera brokera rozpoznany: {zone.name}"

    @cached_property
    def _choices(self) -> dict[str, Choice]:
        return choose(self._timed, self._ctx.settings.symbols)

    @property
    def _gold(self) -> str:
        if GOLD not in self._choices:
            raise _Problem(
                "broker nie ma zlota pod znana nazwa: wpisz jego nazwe w config/desk.toml,"
                f" sekcja [symbols], jako {GOLD}"
            )
        return self._choices[GOLD].symbol

    def _hours(self, market: str) -> _Past:
        """As far back as the strategies look, or as the terminal answers.

        Asked backwards in steps, because a terminal can answer a period before its first bar with an
        error, and then the shorter history it does have would stay unknown.
        """
        if market in self._read:
            return self._read[market]
        symbol = self._gold if market == GOLD else self._choices[market].symbol
        days = max(calendar_days(scanner.NEEDED_DAYS), self._needed.get(market, 0))
        span = HISTORY if market == GOLD else timedelta(days=days)
        now, parts, reason = self._ctx.clock.now(), list[pl.DataFrame](), ""
        end = now
        while end > now - span:
            try:
                part = self._market.minutes(symbol, end - timedelta(days=28), end)
            except BrokerError as exc:
                reason = str(exc)
                break
            if part.is_empty():
                break
            parts.append(part)
            end -= timedelta(days=28)
        if not parts:
            raise _Problem(reason or f"{symbol}: brak swiec minutowych")
        minutes = pl.concat(reversed(parts))
        self._read[market] = _Past(resample(minutes, market, 60), minutes["t"][0], reason)
        return self._read[market]

    @cached_property
    def _study(self) -> LabReport | None:
        """The published study, read like the desk itself reads it."""
        report = load(self._ctx.settings.home / "research" / "results.json")
        if report is not None:
            registry.check(report)
        return report

    @cached_property
    def _needed(self) -> dict[str, int]:
        """Where the strategies that may trade look for signals, gold first, and how many days back."""
        study, days = None, dict[str, int]()
        with suppress(ValueError, registry.RegistryError):  # told by `strategies`
            study = self._study
        for found in registry.chosen(study) if study else ():
            for unit in found.units:
                days[unit.symbol] = max(days.get(unit.symbol, 0), unit.strategy.history_days)
        return dict(sorted(days.items(), key=lambda item: item[0] != GOLD))

    @cached_property
    def _measured(self) -> Stops | None:
        """What the study has measured in these markets."""
        study = self._study if self._needed else None
        return stops.load(self._ctx.settings.home / "research" / "stops.json", study) if study else None

    def _name(self, market: str) -> str:
        return "zloto" if market == GOLD else f"{market} ({self._choices[market].symbol})"

    def _swing(self, market: str) -> float:
        """What the smallest position loses when the price moves by its present average daily range."""
        symbol = self._choices[market].symbol
        spec = self._market.spec(symbol)
        if not spec.tradable:
            raise _Problem(f"{symbol}: broker nie pozwala teraz otwierac pozycji")
        average = float(average_range(self._hours(market).bars, RANGE_DAYS)[-1])
        if not average > 0:
            raise _Problem(f"{symbol}: za krotka historia, by ocenic zmiennosc")
        return spec.min_risk(average)

    def _blocks(self, market: str) -> float:
        """Margin of the smallest position."""
        symbol = self._choices[market].symbol
        price = float(self._hours(market).bars.c[-1])
        return self._market.margin(symbol, Side.LONG, self._market.spec(symbol).volume_min, price)

    def _fitting(self, limit: float, free: float) -> tuple[dict[str, float], float, list[str], list[str]]:
        """Which share of the studied signals the smallest position can follow within this limit, for every
        market, how many a month they are together, the markets of which nobody can say it, and those in
        which that position blocks more than the `free` margin."""
        shares, monthly = dict[str, float](), 0.0
        unknown, heavy, known = list[str](), list[str](), self._measured
        for market in self._needed:
            signals = [s for s in known.signals if s.symbol == market] if known else []
            offered = sum(s.monthly for s in signals)
            if not offered or market not in self._choices:
                continue
            try:
                reach, blocked = limit / self._swing(market), self._blocks(market)
            except (BrokerError, _Problem) as exc:
                unknown.append(f"{market} ({exc})")
                continue
            if blocked > free:
                shares[self._name(market)] = 0.0
                heavy.append(f"{self._name(market)} {blocked:.2f}")
                continue
            fitting = sum(s.monthly * s.share(reach) for s in signals)
            shares[self._name(market)], monthly = fitting / offered, monthly + fitting
        return shares, monthly, unknown, heavy

    def symbols(self) -> str:
        spec = self._market.spec(self._gold)
        if not spec.tradable:
            raise _Problem(f"{spec.name}: broker nie pozwala teraz otwierac pozycji")
        stake = self._stake
        free = self._ctx.settings.risk.margin * stake.free
        shares, monthly, unknown, heavy = self._fitting(stake.limit, free)
        text = (
            f"zloto to {spec.name}, najmniejsza pozycja {spec.volume_min:g} lota"
            f" ({spec.volume_min * spec.contract_size:g} oz), limit na transakcje"
            f" {stake.limit:.2f} {stake.account.currency}"
        )
        if stake.eased:
            text += ", polowa zwyklego, bo system stracil juz polowe dozwolonego obsuniecia"
        parts, lacking = [text], [market for market in self._needed if market not in self._choices]
        if shares:
            told = _told(shares, monthly, sure=not unknown and not lacking)
            parts.append(f"przy obecnej zmiennosci miesci sie w nim: {told}")
        few = bool(shares) and min(shares.values()) < _FEW
        if few and stake.limit:  # for a part that is gone no contract is small enough
            larger = "wieksze capital w desk.toml" if stake.beyond else "wieksze saldo konta demo"
            rest = "reszta bedzie odrzucana, " if monthly else ""
            parts.append(f"{rest}pomoze mniejszy kontrakt albo {larger}")
        if heavy and stake.limit:
            parts.append(f"za duzy depozyt za najmniejsza pozycje (dozwolone {free:.2f}): {', '.join(heavy)}")
        if lacking:
            parts.append(f"broker nie ma: {', '.join(lacking)}")
        if unknown:
            parts.append(f"nie wiadomo: {', '.join(unknown)}")
        remarkable = stake.eased or few or lacking or unknown
        return f"{'uwaga: ' if remarkable else ''}{'; '.join(parts)}"

    def spreads(self) -> str:
        """The gate compares a spread with the usual one of the same broker, so only this check notices a
        broker that is always dear."""
        choices, known = self._choices, self._measured
        since = to_micros(self._ctx.clock.now() - scanner.SPREAD_SPAN)
        usual, dear = list[str](), list[str]()
        for market in self._needed:
            if known is None or market not in choices:
                continue
            try:
                bars = self._hours(market).bars
            except (BrokerError, _Problem):  # told by `symbols`
                continue
            paid = np.array(known.spreads[market]) + MARKETS[market].commission_bp
            ours, studied = _spreads(bars, paid, since)
            usual.append(f"{self._name(market)} {_plain(ours)} ({_plain(studied)})")
            if ours > _DEAR * studied:
                dear.append(f"{self._name(market)} {_plain(ours)} zamiast {_plain(studied)}")
        if dear:
            return (
                f"uwaga: spread jest zwykle ponad dwa razy wiekszy niz w badaniu: {', '.join(dear)};"
                " koszty moga zjesc caly wynik, poszukaj tanszego brokera"
            )
        if usual:
            return f"zwykly spread, a w nawiasie ten z badania: {', '.join(usual)}"
        return "nie ma czego porownac z badaniem"

    def sizing(self) -> str:
        symbols, wrong = [choice.symbol for choice in self._choices.values()], []
        if not symbols:
            raise _Problem("nie sprawdzono: broker nie ma zadnego rynku, ktory zna system")
        for symbol in symbols:
            spec, price = self._market.spec(symbol), self._market.quote(symbol).mid
            distance = max(1, round(price * 0.01 / spec.tick_size)) * spec.tick_size
            ours = spec.loss_per_lot(distance)
            for side in Side:
                theirs = self._market.loss(symbol, side, 1.0, price, price - side * distance)
                if abs(ours - theirs) > _TOLERANCE * theirs:
                    wrong.append(f"{symbol}: {ours:.2f} zamiast {theirs:.2f}")
                    break
        if wrong:
            raise _Problem(f"strata na lot inna niz w kalkulatorze brokera: {'; '.join(wrong)}")
        return f"kwoty zgodne z kalkulatorem brokera: {', '.join(symbols)}"

    def history(self) -> str:
        bars, _, reason = self._hours(GOLD)
        known, today = set(bars.day.tolist()), trading_day(self._ctx.clock.now()).toordinal()
        length = today - min(known)
        if length < HISTORY.days:
            text = f"terminal ma tylko {length} dni swiec minutowych zlota, potrzeba {HISTORY.days}"
            then = f" ({reason}); gdy to nie minie, " if reason else ": "
            raise _Problem(f"{text}{then}{_LENGTHEN}")
        holes = [d for d in range(min(known), today) if d not in known and is_session(date.fromordinal(d))]
        if len(holes) > _HOLES:
            raise _Problem(
                f"w swiecach minutowych zlota brakuje {len(holes)} sesji, pierwsza to"
                f" {date.fromordinal(holes[0])}: otworz w terminalu wykres M1 zlota i sprobuj za kilka minut"
            )
        text = f"co najmniej {length} dni swiec minutowych zlota"
        others = [market for market in self._needed if market != GOLD and market in self._choices]
        short, unread = self._lengths(others)
        if short:
            found = ", ".join(f"{what} ({why})" if why else what for what, why in short.items())
            text = (
                f"uwaga: {text}, ale na innych rynkach za malo, wiec czesc strategii nie szuka tam sygnalow:"
                f" {found}; {'gdy to nie minie, ' if any(short.values()) else ''}{_LENGTHEN}"
            )
        elif others and not unread:
            text += ", na innych rynkach tez dosyc"
        return f"{text}; nie wiadomo, ile maja: {', '.join(unread)}" if unread else text

    def _lengths(self, markets: Sequence[str]) -> tuple[dict[str, str], list[str]]:
        """What is lacking in these markets by the rule of the trader, with the reason if there is one, and
        the markets of which nobody knows it."""
        now, short, unread = self._ctx.clock.now(), dict[str, str](), list[str]()
        for market in markets:
            days = self._needed[market]
            try:
                _, first, reason = self._hours(market)
            except (BrokerError, _Problem):  # `symbols` tells why
                unread.append(self._name(market))
                continue
            if not reaches(first, days, now):
                short[f"{self._name(market)} {(now - first).days} dni z potrzebnych {days}"] = reason
        return short, unread

    def foreign_positions(self) -> str:
        rows = self._ctx.db.query(
            "SELECT id, position_ticket FROM intents"
            " WHERE mode = 'DEMO' AND state IN ('SENT', 'UNKNOWN', 'OPEN', 'CLOSING')"
        )
        names, tickets = {r["id"] for r in rows}, {r["position_ticket"] for r in rows}
        foreign = [
            f"{p.symbol} {p.volume:g}"
            for p in self._timed.positions()
            if p.comment not in names and p.identifier not in tickets
        ]
        if not foreign:
            return "brak obcych pozycji na rachunku"
        text = f"na rachunku sa pozycje spoza systemu: {', '.join(foreign)}"
        if self._for_demo:
            raise _Problem(f"{text}; zamknij je albo wybierz osobne konto demo")
        return f"uwaga: {text}"

    def try_order(self) -> str:
        if tryout.passed(self._ctx):
            return "zlecenie przeszlo na tym rachunku cala droge"
        todo = "zadne zlecenie nie przeszlo jeszcze calej drogi; gdy rynek jest otwarty: desk try-order"
        if self._for_demo:
            raise _Problem(todo)
        return f"uwaga: {todo}"

    # -- around the desk ---------------------------------------------------------------------

    def mcp_ports(self) -> str:
        if busy := [port for port in _MCP_PORTS if self._probe.port_open(port)]:
            places = "; ".join(f"port {port}, wylacz {_MCP_PORTS[port]}" for port in busy)
            raise _Problem(f"dziala serwer AI MetaTradera, ktory moze skladac zlecenia: {places}")
        return "serwery AI MetaTradera wylaczone"

    def session(self) -> str:
        interactive = self._probe.interactive()
        if interactive is False:
            raise _Problem(
                "program dziala bez pulpitu uzytkownika (jako usluga), a terminal go wymaga:"
                " zaloguj sie i uruchom go zadaniem Desk"
            )
        return "pulpit uzytkownika" if interactive else "nie dotyczy, to nie jest Windows"

    def ai(self) -> str:
        settings = self._ctx.settings.ai
        if not settings.enabled:
            return "agenci AI wylaczeni w ustawieniach"
        key, instead = self._ctx.secrets.anthropic_api_key, "popraw to albo ustaw [ai] enabled = false"
        if not key:
            raise _Problem("brak ANTHROPIC_API_KEY w pliku .env: wpisz klucz albo ustaw [ai] enabled = false")
        if strange(key):
            raise _Problem(f"ANTHROPIC_API_KEY w pliku .env ma niedozwolone znaki: {instead}")
        limit = f"limit {settings.daily_usd:.2f} USD dziennie i {settings.monthly_usd:.2f} USD miesiecznie"
        try:
            self._probe.models(key, [settings.researcher, settings.scientist, settings.auditor])
        except AiUnavailable as exc:
            if exc.reason not in _PASSES:
                raise _Problem(f"{exc}; {instead}") from None
            return f"uwaga: klucza nie udalo sie teraz sprawdzic ({exc}), handel dziala tez bez AI; {limit}"
        return f"klucz dziala, {limit}"

    def alerts(self) -> str:
        lacking = []
        if not self._ctx.secrets.alert_url:
            lacking.append("brak DESK_ALERT_URL, wiec alarmy widac tylko w panelu")
        if not self._ctx.secrets.ping_url:
            lacking.append("brak DESK_PING_URL, wiec nikt nie zauwazy awarii calego komputera")
        return f"uwaga: {'; '.join(lacking)}" if lacking else "adresy powiadomien ustawione"


def _spreads(bars: Bars, paid: Floats, since: int) -> tuple[float, float]:
    """The usual spread of a broker, and what the study would have paid at the same hours and prices.

    MetaTrader does not say which spread of its minute a bar holds, the study has the median. If it is the
    smallest one, the broker is dearer than he looks here.
    """
    last = bars.close_time > since
    hour = (bars.ny_minute[last] - bars.minutes) // 60 % 24  # of its beginning, as the study counts
    return float(np.median(bars.spread[last])), float(np.median(paid[hour] / 1e4 * bars.c[last]))


def _plain(price: float) -> str:
    """Three digits, also of a currency pair, whose spread would get an exponent otherwise."""
    return np.format_float_positional(price, 3, unique=False, fractional=False, trim="-")


def _told(shares: dict[str, float], monthly: float, *, sure: bool) -> str:
    """Which part of the signals of every market fits, and how many that makes in a month. Not all of them
    become trades: on a larger account the other limits stop four of ten.

    Without all the markets nobody can be `sure` that there are only a few, or none, and the sum is only
    the least that it can be.
    """
    each = ", ".join(f"{name} {share:.0%}" for name, share in shares.items()).replace("%", "% sygnalow", 1)
    if monthly >= 2:
        about = "okolo" if sure else "co najmniej"
        return f"{each}, razem {about} {monthly:.0f} sygnalow miesiecznie"
    if not sure:
        return each
    if monthly > 0:
        return f"{each}, razem mniej niz dwa sygnaly miesiecznie"
    return f"{each}, wiec system nie zawrze zadnej transakcji"


def _ahead_of(address: tuple[str, int], clock: Clock) -> float:
    """Ask one time server (SNTP, RFC 4330). An answer that is not one to our question is an `OSError`."""
    mark = os.urandom(8)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as line:
        line.settimeout(3)
        line.connect(address)
        sent = clock.now().timestamp()
        line.send(b"\x23" + bytes(39) + mark)
        answer = line.recv(1024)
        received = clock.now().timestamp()
    ours = len(answer) >= 48 and answer[24:32] == mark
    # a server that does not know the time says so with an alarm, with a rank out of range or with zeros
    if not ours or answer[0] >> 6 == 3 or not 0 < answer[1] < 16 or not any(answer[40:48]):
        raise OSError("nieprzydatna odpowiedz")
    arrived, left = (
        seconds + fraction / 2**32 - _SECONDS_1900_TO_1970
        for seconds, fraction in struct.iter_unpack("!II", answer[32:48])
    )
    ahead: float = ((sent - arrived) + (received - left)) / 2
    return ahead
