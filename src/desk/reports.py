"""What the owner reads outside the panel: short Polish texts for the phone and the command line.

A text about money begins with the kind of account. What is not known is called missing, and what
the trader posted a while ago is marked as old.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from desk import board, performance, switches
from desk.clock import flat_deadline, is_session, trading_day
from desk.context import Context
from desk.domain import Mode
from desk.store.db import Database, Event, iso, parse

WARSAW = ZoneInfo("Europe/Warsaw")
LABELS = {
    "trader": "handel",
    "collector": "zbieranie notowan",
    "agents": "agenci AI",
    "api": "panel",
    "supervisor": "nadzorca",
}
#: All processes share the clock of one computer, so a later time means that the clock was moved back.
AHEAD = timedelta(seconds=5)
#: Beginning of `ref` of the journal entry that holds the summary of a session; its date follows.
SUMMARY = "phone:summary:"

_STATES = {"ok": "pracuje", "busy": "zajety", "degraded": "dziala czesciowo", "error": "zglasza blad"}
_ORIGIN = {"mt5": "RACHUNEK DEMO", "paper": "SYMULACJA", "replay": "ODTWARZANIE HISTORII"}
_WEEKDAYS = ("poniedzialek", "wtorek", "sroda", "czwartek", "piatek", "sobota", "niedziela")
#: So many different troubles are named one by one.
_NAMED = 5

# Six digits and more standing alone: an account or a ticket. Prices, amounts, fractions of a second
# and strategy names (noise-123456) are none of these.
_NUMBER = re.compile(r"(?<![\w.])(?<![A-Za-z]-)\d{4,}(\d\d)(?!\w|\.\d)")


def daily(db: Database, mode: Mode, day: date, *, now: datetime | None = None) -> str:
    """The result of one trading day, short enough for a phone.

    With the present time it also says what holds the desk back since: a day without problems and without
    trades looks the same when nothing may be opened.
    """
    source, currency = _origin(db, mode)
    head = f"{_ORIGIN[source]}, {_WEEKDAYS[day.weekday()]} {day:%d.%m.%Y}"
    if not is_session(day):
        return f"{head}\nTego dnia rynki byly zamkniete"
    period = performance.days(db, mode, day, performance.WINDOWS[0])
    if not period:
        return f"{head}\nWynik: brak danych, desk jeszcze wtedy nie pracowal"

    start, end = performance.opening(day), performance.opening(day + timedelta(days=1))
    result = f"Wynik dnia: {_result(period[-1], currency)}"
    if count := len(unsettled(db, mode, end)):
        result += f", nierozliczone: {count} (wynik niepelny)"
    lines = [head, result, f"Srednio na sesje: {_average(period, performance.WINDOWS[0], currency)}"]
    if costs := performance.costs(db, mode, day, performance.WINDOWS[0]):
        lines.append(_costs(costs, currency))
    if not _watched(db, mode, start, end):
        lines.append("Uwaga: brak zapisow rachunku z tego dnia, desk mogl nie pracowac")
    signals = dict[str, bool]()
    for e in _during(db, start, end, kind="gate"):
        if e.payload.get("mode") == mode.value:  # when it was asked twice about one, the last answer holds
            signals.setdefault(e.ref, e.payload.get("ok") is True)
    taken = sum(signals.values())
    lines.append(f"Sygnaly: {len(signals)}, przyjete: {taken}" if signals else "Sygnaly: brak")
    gate = _last_view(db, board.GateView)
    if now and gate and _fresh(gate.time, now) and not gate.value.open:
        lines.append(_shut(gate.value))

    found = list(problems(db, *_since_the_last(db, day, now)))
    alarms = [e for e in found if e.severity == "critical"]
    warnings = [e for e in found if e.severity != "critical"]
    lines.append(f"Problemy: {f'alarmy {len(alarms)}, ostrzezenia {len(warnings)}' if found else 'brak'}")
    lines += [f"- {text}" for text in _named(alarms + warnings, day)]
    return "\n".join(lines)


def _since_the_last(db: Database, day: date, now: datetime | None) -> tuple[datetime, datetime]:
    """From the summary before to the one of this day, so that no evening and no weekend is left out.

    Where none was sent, a session ends with its trading day. One that is being written reaches to `now`.
    """
    before = db.one(
        "SELECT ts FROM events WHERE ref >= ? AND ref < ? ORDER BY ref DESC LIMIT 1",
        (SUMMARY, f"{SUMMARY}{day}"),
    )
    last = performance.sessions(day - timedelta(days=10), day - timedelta(days=1))[-1]
    start = parse(before["ts"]) if before else performance.opening(last + timedelta(days=1))
    if sent := db.events(ref=f"{SUMMARY}{day}", limit=1):
        return start, sent[0].ts
    end = performance.opening(day + timedelta(days=1))
    return start, max(end, now or end)


def _named(found: Iterable[Event], today: date) -> Iterator[str]:
    """Different troubles in the given order with their Polish time, each one once however often it came."""
    same: dict[str, list[datetime]] = {}
    for event in found:
        same.setdefault(_short(event), []).append(event.ts.astimezone(WARSAW))
    for text, times in list(same.items())[:_NAMED]:
        often = f" ({len(times)} razy)" if len(times) > 1 else ""
        yield f"{times[0]:{'%H:%M' if times[0].date() == today else '%d.%m %H:%M'}} {text}{often}"
    if len(same) > _NAMED:
        yield f"i jeszcze {len(same) - _NAMED}, wszystkie sa w panelu, na stronie Alerty"


def _costs(paid: performance.Costs, currency: str) -> str:
    about = f"srednio z {paid.trades}{f', w {currency}' if currency else ''}"
    return (
        f"Koszty transakcji ({about}): spread {paid.spread:.3f}, w badaniu {paid.studied_spread:.3f};"
        f" poslizg i prowizja {paid.rest:.3f}, w badaniu {paid.studied_rest:.3f}"
    )


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    fine: bool = True


def status(ctx: Context, now: datetime) -> str:
    """The desk at a glance; lines that need the owner's attention begin with an exclamation mark."""
    account = _last_view(ctx.db, board.AccountView)
    if account is not None and account.value.source == "replay":
        # nothing works here any more, and by today's clock everything would be silent for months
        now, verdict = account.time, f"{_ORIGIN['replay']}, a nie pracujacy system"
        lines = [*_permission(ctx, now), *_account(ctx.db, now), *_results(ctx.db, now)]
    else:
        lines = [*_permission(ctx, now), *_processes(ctx.db, now), *_account(ctx.db, now)]
        lines += [*_results(ctx.db, now), *_trouble(ctx, now)]
        calm = all(line.fine for line in lines)
        verdict = "wszystko pracuje" if calm else "WYMAGA UWAGI (wiersze ze znakiem !)"
    head = f"Stan z {now.astimezone(WARSAW):%d.%m.%Y %H:%M} (czas polski): {verdict}"
    body = [f"{' ' if line.fine else '!'} {line.text}" for line in lines]
    return discreet("\n".join([head, *body]), private(ctx))


def _permission(ctx: Context, now: datetime) -> Iterator[_Line]:
    mode = switches.mode(ctx.db)
    if mode is Mode.DEMO:
        yield _Line("Tryb: RACHUNEK DEMO (DEMO), zlecenia trafiaja na rachunek demo u brokera")
        proven = "dozwolone" if switches.experiments(ctx.db) else "wylaczone"
        yield _Line(f"Strategie bez dowodu skutecznosci: {proven}")
    else:
        yield _Line("Tryb: SYMULACJA (DRY_RUN), zlecenia nie trafiaja do brokera")
    risk = _last_view(ctx.db, board.RiskView)
    if risk is not None and risk.value.risky:
        most = f"do {risk.value.per_trade:.2f} na transakcje i {risk.value.day_limit:.2f} straty dziennie"
        yield _Line(f"Ryzyko: TRYB RYZYKOWNY, {most}")
    gate = _last_view(ctx.db, board.GateView)
    if gate is None or not _fresh(gate.time, now):
        yield _Line("Nowe pozycje: nie wiadomo, brak swiezych danych")
    elif gate.value.open:
        yield _Line("Nowe pozycje: dozwolone")
    else:
        over = {risk.value.over} if risk else set()  # that is how a bad day ends, and it ends by itself
        yield _Line(_shut(gate.value), fine=set(gate.value.blocked_by) <= over)
    if reason := switches.killed(ctx.db, ctx.state_dir):
        yield _Line(f"Zatrzymanie: {reason}", fine=False)
    if reason := halted(ctx.db, mode):
        yield _Line(f"Blokada ryzyka: {reason}", fine=False)


def _shut(gate: board.GateView) -> str:
    return f"Nowe pozycje: WSTRZYMANE: {'; '.join(gate.blocked_by)}"


def _processes(db: Database, now: datetime) -> Iterator[_Line]:
    beats = board.beats(db)
    for name, label in LABELS.items():
        beat = beats.get(name)
        if beat is None:
            yield _Line(f"{label}: jeszcze sie nie zglosil", fine=False)
        elif not alive(beat, now):
            yield _Line(f"{label}: MILCZY od {_span(now - beat.time)}", fine=False)
        else:
            detail = f" ({beat.detail})" if beat.detail else ""
            life = f"{_STATES[beat.status]}{detail}, znak zycia sprzed {_span(now - beat.time)}"
            # the desk trades without the agents, and nobody has to buy a key for them
            optional = name == "agents" and beat.status == "degraded"
            yield _Line(f"{label}: {life}", fine=beat.status in ("ok", "busy") or optional)


def _account(db: Database, now: datetime) -> Iterator[_Line]:
    if (posted := _last_view(db, board.AccountView)) is None:
        yield _Line("Rachunek: brak danych", fine=False)
    else:
        view = posted.value
        broker = view.source == "mt5"
        kind = _ORIGIN[view.source] if view.is_demo or not broker else "TO NIE JEST RACHUNEK DEMO"
        text = f"Rachunek: {kind}, kapital {view.equity:.2f} {view.currency}, saldo {view.balance:.2f}"
        if view.beyond:
            text += f", poza systemem {view.beyond:.2f}"
        if broker:
            text += f", {view.server} {view.login}"
        yield _Line(
            text + _old(posted.time, now), fine=_fresh(posted.time, now) and (view.is_demo or not broker)
        )
    if (listed := _last_view(db, board.PositionsView)) is None:
        yield _Line("Otwarte pozycje: brak danych", fine=False)
        return
    fresh = _fresh(listed.time, now)
    yield _Line(f"Otwarte pozycje: {len(listed.value.rows) or 'brak'}{_old(listed.time, now)}", fine=fresh)
    for p in listed.value.rows:
        side = "kupno" if p.side > 0 else "sprzedaz"
        yield _Line(
            f"  {side} {p.symbol} {p.volume:g} po {p.entry:g}, stop loss {p.sl:g}, wynik {_money(p.profit)}"
        )


def _results(db: Database, now: datetime) -> Iterator[_Line]:
    mode, today = switches.mode(db), trading_day(now)
    currency = _origin(db, mode)[1]
    history = performance.days(db, mode, today, max(performance.WINDOWS) + 1)
    if not history:
        yield _Line("Wyniki: brak danych")
        return
    if history[-1].day == today:
        yield _Line(f"Dzis: {_result(history[-1], currency)}")
    finished = [d for d in history if flat_deadline(d.day) <= now]
    for window in performance.WINDOWS if finished else ():
        average = _average(finished[-window:], window, currency)
        yield _Line(f"Srednio na sesje, {window} sesji: {average}")


def _trouble(ctx: Context, now: datetime) -> Iterator[_Line]:
    reached = "wlaczone" if ctx.secrets.alert_url else "BRAK ADRESU, widac je tylko w panelu"
    yield _Line(f"Alarmy na telefon: {reached}")
    recent = list(problems(ctx.db, now - timedelta(days=1), now + AHEAD))
    yield _Line(f"Alarmy i ostrzezenia z ostatniej doby: {len(recent) or 'brak'}")
    for text in _named(recent, now.astimezone(WARSAW).date()):
        yield _Line(f"  {text}")


# -- facts that others need as well ----------------------------------------------------------------


def alive(beat: board.Beat, now: datetime) -> bool:
    return beat.alive(now) and beat.time <= now + AHEAD


def halted(db: Database, mode: Mode) -> str:
    """Why the risk manager stopped trading in this mode, or an empty text."""
    row = db.one("SELECT halted FROM risk_state WHERE mode = ?", (mode.value,))
    return str(row["halted"]) if row else ""


def unsettled(db: Database, mode: Mode, before: datetime | None = None) -> list[sqlite3.Row]:
    """Trades which are open or in doubt: all of them, or those begun before a moment."""
    open_states = "state IN ('SENT', 'UNKNOWN', 'OPEN', 'CLOSING')"
    sql = f"SELECT id, symbol, state FROM intents WHERE mode = ? AND {open_states}"  # noqa: S608
    if before is None:
        return db.query(sql, (mode.value,))
    return db.query(f"{sql} AND created < ?", (mode.value, iso(before)))


def problems(db: Database, start: datetime, end: datetime) -> Iterator[Event]:
    """Warnings and alarms of a period, newest first, without the decisions of the owner."""
    yield from (e for e in _during(db, start, end, min_severity="warning") if e.kind != "control")


def private(ctx: Context) -> tuple[str, ...]:
    """Everything that `discreet` has to keep out of a text."""
    secrets, login = ctx.secrets, ctx.settings.broker.login
    found = (secrets.anthropic_api_key, secrets.alert_url, secrets.ping_url, str(login or ""))
    return tuple(text.strip() for text in found)


# -- wording ---------------------------------------------------------------------------------------


def discreet(text: str, hide: Iterable[str] = ()) -> str:
    """The text without the given secrets, without full account numbers and without control characters."""
    for secret in hide:
        if secret:
            text = text.replace(secret, f"***{secret[-2:]}" if secret.isdigit() else "***")
    text = "".join(c if c.isprintable() or c == "\n" else " " for c in text)
    return _NUMBER.sub(r"***\1", text)


def describe(event: Event) -> str:
    """The sentence of a journal entry with its subject, or all fields when nobody wrote a sentence."""
    fields = {k: str(v) for k, v in event.payload.items()}
    said = next((fields[k] for k in ("message", "text", "reason", "error", "detail") if fields.get(k)), "")
    if not said:
        return ", ".join(f"{k}: {v}" for k, v in fields.items()) or event.kind
    subject = [fields[k] for k in ("key", "value", "strategy", "symbol", "status") if fields.get(k)]
    subject = [s for s in subject if s not in said]
    return f"{' '.join(subject)}: {said}" if subject else said


def local(moment: datetime, now: datetime) -> str:
    """Polish time of day, with the date when it is not today."""
    here = moment.astimezone(WARSAW)
    same_day = here.date() == now.astimezone(WARSAW).date()
    return here.strftime("%H:%M" if same_day else "%d.%m %H:%M")


def _short(event: Event, length: int = 120) -> str:
    text = " ".join(discreet(describe(event)).split())
    return text if len(text) <= length else text[: length - 3] + "..."


def _money(value: float, currency: str = "") -> str:
    cents = round(value, 2)
    return f"{cents:+.2f} {currency}".strip() if cents else f"0.00 {currency}".strip()


def _result(day: performance.Day, currency: str) -> str:
    text = _money(day.net, currency)
    if not day.trades:
        return f"{text}, bez transakcji"
    return f"{text}, transakcje: {day.trades}, w tym na plus: {sum(r.net > 0 for r in day.results)}"


def _average(period: Sequence[performance.Day], window: int, currency: str) -> str:
    count = len(period)
    noun = "sesja" if count == 1 else "sesje" if 2 <= count <= 4 else "sesji"
    covered = f"ostatnie {count} sesji" if count == window else f"dopiero {count} {noun}"
    return f"{_money(performance.metrics(period).daily_mean or 0.0, currency)} ({covered})"


def _span(length: timedelta) -> str:
    seconds = max(length.total_seconds(), 0)
    for size, unit in ((86400, "dni"), (3600, "godz."), (60, "min")):
        if seconds >= 2 * size:
            return f"{int(seconds // size)} {unit}"
    return f"{int(seconds)} s"


def _old(moment: datetime, now: datetime) -> str:
    return "" if _fresh(moment, now) else f" [STARE DANE sprzed {_span(now - moment)}]"


# -- reading ---------------------------------------------------------------------------------------


def _fresh(moment: datetime, now: datetime) -> bool:
    return -AHEAD <= now - moment <= board.SILENCE["trader"]


def _last_view[V: (board.AccountView, board.GateView, board.PositionsView, board.RiskView)](
    db: Database, view: type[V]
) -> board.Posted[V] | None:
    """The last view of the trader; one written by another version of the program counts as missing."""
    try:
        return board.read(db, view)
    except ValidationError:
        return None


def _origin(db: Database, mode: Mode) -> tuple[str, str]:
    """Kind of the account that results of this mode belong to, and its currency if known."""
    source, posted = "mt5" if mode is Mode.DEMO else "paper", _last_view(db, board.AccountView)
    if posted is not None and posted.value.source == "replay":
        source = "replay"
    same = posted is not None and posted.value.source == source
    return source, posted.value.currency if posted is not None and same else ""


def _during(
    db: Database, start: datetime, end: datetime, *, kind: str | None = None, min_severity: str = "debug"
) -> Iterator[Event]:
    """Entries of a period, newest first."""
    before: int | None = None
    while page := db.events(kind=kind, min_severity=min_severity, before_id=before):
        yield from (e for e in page if start <= e.ts < end)
        if page[-1].ts < start:
            return
        before = page[-1].id


def _watched(db: Database, mode: Mode, start: datetime, end: datetime) -> bool:
    """Did the trader record the account at least once?"""
    sql = "SELECT 1 FROM equity WHERE mode = ? AND ts >= ? AND ts < ?"
    return db.one(sql, (mode.value, iso(start), iso(end))) is not None
