"""The panel's web server. It listens on this computer only and answers questions; the one thing it can
change is to engage the kill switch.

There is no password: only this computer and the owner's private network (Tailscale) reach the port.
Two gaps remain in such a setup, and both are closed here. A web page can point its own name at
127.0.0.1, so foreign host names are refused. And it can send requests blindly, so the kill switch
needs a header that a foreign page is not allowed to send.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import mimetypes
import os
import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Concatenate, Literal

import h11
import uvicorn
from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import H11Protocol

from desk import board, switches
from desk.api import models, queries
from desk.context import Context
from desk.reports import discreet, private
from desk.store.db import Database

#: The built dashboard, see `dashboard/` in the repository.
STATIC = Path(__file__).parent / "static"
#: Seconds between two signs of life.
BEAT = 10
#: Threads for queries, and seconds that one waits for a locked database: the panel asks again anyway.
THREADS = 4
PATIENCE = 3.0
#: Seconds for which a silent connection is kept. The panel asks every 5 and every 60 seconds; if the server
#: hung up just then, a question would get lost, and Tailscale does not repeat the one that stops the desk.
KEEP_ALIVE = 75
#: Connections at a time, and seconds in which a whole request has to arrive.
LINES = 200
REQUEST = 10
#: The only thing anybody has to send is the reason for a stop.
MOST_BYTES = 64 * 1024

HARDENING = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'; object-src 'none'",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}

NOT_BUILT = """<!doctype html>
<html lang="pl">
<head><meta charset="utf-8"><title>Panel nie jest zbudowany</title></head>
<body>
<h1>Panel nie jest zbudowany</h1>
<p>Serwer działa, ale w programie brakuje plików panelu (katalog src/desk/api/static).</p>
<p>Zaktualizuj program jeszcze raz, a potem odśwież tę stronę. System handlowy pracuje niezależnie
od panelu; jego stan pokaże polecenie <code>desk status</code>.</p>
</body>
</html>
"""

Limit = Annotated[int, Query(ge=1, le=500, description="Ile wierszy najwyżej")]
BeforeId = Annotated[
    int | None, Query(ge=1, le=2**63 - 1, description="Tylko wpisy starsze niż ten numer; patrz next")
]
ModeOf = Annotated[
    models.Mode | None, Query(description="Wyniki którego trybu; domyślnie tego, który jest włączony")
]

_log = logging.getLogger(__name__)


class Workers:
    """Threads that last as long as the process. Everything that they answer is cleaned of secrets.

    The framework's own threads end after ten idle seconds. Every thread opens a database connection
    that is closed only at the end of the process, so with those the open files would pile up for months.
    """

    def __init__(self, ctx: Context, count: int) -> None:
        self._ctx = ctx
        self._pool = ThreadPoolExecutor(count, thread_name_prefix="api")

    async def __call__[**P, T](
        self, work: Callable[Concatenate[Context, P], T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        def answer() -> T:
            return queries.hushed(work(self._ctx, *args, **kwargs), private(self._ctx))

        return await asyncio.get_running_loop().run_in_executor(self._pool, answer)

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)


class Pulse:
    """The process's sign of life. The server sends it through the threads that answer the panel, so it
    stops when they hang."""

    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx

    def step(self) -> None:
        built = _built()
        board.beat(
            self._ctx.db,
            "api",
            self._ctx.clock.now(),
            status="ok" if built else "degraded",
            detail="" if built else "brak plikow panelu, dziala tylko API",
            pid=os.getpid(),
        )


class Line(H11Protocol):
    """A connection to the panel. On Windows the event loop takes 512 of them and one more ends the process,
    so there are never that many. Lines that are never given back would lock the owner out all the same, so
    whoever leaves a request unfinished or an answer untaken is hung up on; uvicorn waits for ever."""

    _seconds = 0.0
    _timer: asyncio.TimerHandle | None = None

    def connection_made(self, transport: Any) -> None:
        super().connection_made(transport)
        if len(self.connections) > LINES:
            self.transport.abort()
            return
        self.transport.set_write_buffer_limits(0)  # writing pauses until everything has been taken
        self._allow(REQUEST)

    def handle_events(self) -> None:
        super().handle_events()
        self._watch()

    def send_400_response(self, msg: str) -> None:
        """A question that ends in nonsense has its answer already, or is about to get it. A second one would
        be an error of ours, with a long trace in the log."""
        if self.conn.our_state is h11.IDLE:
            super().send_400_response(msg)
        else:
            self.transport.abort()

    def pause_writing(self) -> None:
        super().pause_writing()
        self._watch()

    def resume_writing(self) -> None:
        super().resume_writing()
        self._watch()

    def connection_lost(self, exc: Exception | None) -> None:
        self._allow(0)
        super().connection_lost(exc)

    def _watch(self) -> None:
        asking = self.conn.their_state
        if self.flow.write_paused:
            self._allow(KEEP_ALIVE)
        elif asking is h11.SEND_BODY or (asking is h11.IDLE and self.conn.trailing_data[0]):
            self._allow(REQUEST)
        else:
            self._allow(0)

    def _allow(self, seconds: float) -> None:
        """Time for the other end, none for our own work. What is running already does not begin anew."""
        if seconds == self._seconds:
            return
        if self._timer is not None:
            self._timer.cancel()
        self._seconds = seconds
        self._timer = self.loop.call_later(seconds, self.transport.abort) if seconds else None


class Shield:
    """Refuses foreign host names, stops reading what is too large to be the reason for a stop, and puts
    the security headers on every answer that passes."""

    def __init__(self, app: ASGIApp, *, port: int, refuse: Callable[[], Response]) -> None:
        self._app, self._refuse = app, refuse
        self._names = re.compile(
            rf"(?:127\.0\.0\.1|localhost|\[::1\]):{port}|(?:[a-z0-9-]+\.)+ts\.net(?::[0-9]{{1,5}})?"
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        extra, size = _headers(scope["path"]), 0

        async def limited() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MOST_BYTES:
                raise HTTPException(413)
            return message

        async def hardened(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(extra)
            await send(message)

        known = self._names.fullmatch(Headers(scope=scope).get("host", "").lower())
        await (self._app if known else self._refuse())(scope, limited, hardened)


def create_app(ctx: Context) -> FastAPI:
    read = Workers(ctx, THREADS)
    stop = Workers(ctx, 1)  # nobody who asks for numbers may keep the kill switch waiting

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        beats = asyncio.create_task(_beats(read, Pulse(ctx)))
        yield
        beats.cancel()
        with suppress(asyncio.CancelledError):
            await beats
        read.close()
        stop.close()

    app = FastAPI(
        title="Desk",
        description="Dane panelu. Wszystkie czasy są w UTC, kwoty w walucie z pola origin.",
        # the interactive pages would load scripts from the internet; the schema comes from desk.api.export
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        # a redirect would lead from the encrypted address of Tailscale to one without encryption
        redirect_slashes=False,
        lifespan=lifespan,
        generate_unique_id_function=lambda route: route.name,
        responses={
            "default": {
                "model": models.Problem,
                "description": "Każda odmowa i każda awaria ma tę samą postać",
            }
        },
    )

    def problem(status: int, text: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
        body = models.Problem(now=ctx.clock.now(), error=text)
        return JSONResponse(body.model_dump(mode="json"), status, headers)

    def refuse() -> Response:
        home = f"http://127.0.0.1:{ctx.settings.api.port}"
        text = f"Nieznana nazwa serwera. Otwórz panel pod adresem {home} albo przez Tailscale."
        return problem(421, text)

    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
    app.add_middleware(Shield, port=ctx.settings.api.port, refuse=refuse)
    _answer_failures(app, problem)

    @app.get("/api/overview")
    async def overview() -> models.Overview:
        """State of the desk at a glance; meant to be asked every few seconds."""
        return await read(queries.overview)

    @app.get("/api/health")
    async def health() -> models.Health:
        """Short form of the overview for scripts."""
        return await read(queries.health)

    @app.get("/api/positions")
    async def positions() -> models.Positions:
        """Open positions as the trader last saw them, and orders whose fate is not settled."""
        return await read(queries.positions)

    @app.get("/api/trades", responses={404: {"model": models.Problem, "description": "Nieznane before"}})
    async def trades(
        limit: Limit = 50,
        before: Annotated[
            str | None, Query(max_length=100, description="Tylko starsze niż ta transakcja; patrz next")
        ] = None,
        mode: ModeOf = None,
    ) -> models.Trades:
        """Closed trades, newest first."""
        return await read(queries.trades, mode, before, limit)

    @app.get("/api/equity")
    async def equity(
        days: Annotated[int, Query(ge=1, le=3650, description="Ile ostatnich dni")] = 30, mode: ModeOf = None
    ) -> models.Equity:
        """The account over time, thinned to what a screen can show."""
        return await read(queries.equity, mode, days)

    @app.get("/api/daily")
    async def daily(
        sessions: Annotated[int, Query(ge=1, le=500, description="Ile ostatnich sesji")] = 60,
        mode: ModeOf = None,
    ) -> models.Daily:
        """Result of every session with the running averages."""
        return await read(queries.daily, mode, sessions)

    @app.get("/api/costs")
    async def costs(mode: ModeOf = None) -> models.CostCheck:
        """What trades have cost lately, beside what the study reckons with."""
        return await read(queries.costs, mode)

    @app.get("/api/monthly")
    async def monthly(mode: ModeOf = None) -> models.Monthly:
        """Result of every month."""
        return await read(queries.monthly, mode)

    @app.get("/api/strategies")
    async def strategies(mode: ModeOf = None) -> models.Strategies:
        """The register of strategies with their results in this desk."""
        return await read(queries.strategies, mode)

    @app.get("/api/lab")
    async def lab() -> models.Lab:
        """The published research report."""
        return await read(queries.lab)

    @app.get("/api/decisions")
    async def decisions(
        limit: Limit = 50,
        before: BeforeId = None,
        only: Annotated[
            Literal["refused", "accepted"] | None, Query(description="Tylko odrzucone albo tylko przyjęte")
        ] = None,
    ) -> models.Decisions:
        """Verdicts of the gate with every check, newest first."""
        return await read(queries.decisions, before, limit, only)

    @app.get("/api/markets")
    async def markets() -> models.Markets:
        """Quotes of the trader and the latest scan."""
        return await read(queries.markets)

    @app.get("/api/calendar")
    async def calendar() -> models.Calendar:
        """Scheduled releases and the windows in which nothing is opened."""
        return await read(queries.calendar)

    @app.get("/api/ai")
    async def ai() -> models.Ai:
        """Spending, latest reports and proposals of the AI agents."""
        return await read(queries.ai)

    @app.get("/api/reports")
    async def reports(
        role: Annotated[models.Agent, Query(description="Raporty którego agenta")],
    ) -> models.AiReports:
        """The last reports of one AI agent, newest first."""
        return await read(queries.reports, role)

    @app.get("/api/alerts")
    async def alerts(limit: Limit = 50, before: BeforeId = None) -> models.Alerts:
        """Warnings and critical events, newest first."""
        return await read(queries.alerts, before, limit)

    @app.post("/api/kill")
    async def kill(order: models.KillRequest, x_desk: Annotated[Literal["kill"], Header()]) -> models.Killed:
        """Engage the kill switch. Only `desk unkill` on the server can release it."""
        return await stop(_kill, order.reason)

    _serve_dashboard(app)
    return app


def run(ctx: Context) -> None:
    api = ctx.settings.api
    # the connections of `ctx` have the patience of a program, here somebody sits in front of a screen
    with _own_log(ctx), Database(ctx.db.path, patience=PATIENCE) as db:
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(replace(ctx, db=db)),
                host=api.host,
                port=api.port,
                # the usual loop of Windows stops listening for good when a visitor hangs up on his way in
                loop="asyncio:SelectorEventLoop",
                http=Line,
                ws="none",
                log_config=None,
                log_level="error",  # its warnings are about the mistakes of visitors
                access_log=False,
                server_header=False,
                proxy_headers=False,
                timeout_keep_alive=KEEP_ALIVE,
                timeout_graceful_shutdown=5,
            )
        )
        try:
            server.run()
        except KeyboardInterrupt:
            return
        except SystemExit:
            if server.started:
                raise
            raise SystemExit(
                f"Panel nie wystartowal: port {api.port} jest zajety albo zablokowany. Zamknij drugi panel"
                " albo zmien port w config/desk.toml, sekcja [api]."
            ) from None


@contextmanager
def _own_log(ctx: Context) -> Iterator[None]:
    """What the server and its libraries report is written down without secrets, tracebacks included."""

    class Discreet(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            return discreet(super().format(record), private(ctx))

    handler = logging.StreamHandler()
    handler.setFormatter(Discreet("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(handler)
    try:
        yield
    finally:
        logging.getLogger().removeHandler(handler)


class Files(StaticFiles):
    """The built dashboard."""

    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        try:
            return super().lookup_path(path)
        except OSError as exc:
            if exc.errno != errno.EINVAL:
                raise
            return "", None  # Windows says so of a name that no file can have, for example one too long


class NotStopped(RuntimeError):
    """The kill switch was pressed and nothing took it."""


def _kill(ctx: Context, reason: str) -> models.Killed:
    """The file or the database alone stops the desk, so one of the two may fail."""
    now = ctx.clock.now()
    journaled = True
    try:
        switches.kill(ctx.db, ctx.state_dir, actor="panel", now=now, reason=reason)
    except sqlite3.Error:
        journaled = False  # the file was written first
    except OSError:
        try:
            ctx.db.set_control("kill", "on", actor="panel", now=now, reason=reason)
        except sqlite3.Error as exc:
            # on a full disk the file is there but empty, and nobody looks into it
            if not switches.kill_files(ctx.state_dir):
                raise NotStopped from exc
            journaled = False
    kill = models.Kill(engaged=True, reason=reason, since=now, actor="panel")
    return models.Killed(now=now, kill=kill, journaled=journaled)


async def _beats(read: Workers, pulse: Pulse) -> None:
    while True:
        try:
            await read(lambda _: pulse.step())
        except sqlite3.Error as exc:
            _log.warning("brak znaku zycia w bazie: %s", exc)
        await asyncio.sleep(BEAT)


def _headers(path: str) -> dict[str, str]:
    # the dashboard's files may be kept, but every time the server is asked whether they changed
    kept = "no-store" if f"{path}/".startswith("/api/") else "no-cache"
    return HARDENING | {"Cache-Control": kept}


def _answer_failures(app: FastAPI, problem: Callable[..., JSONResponse]) -> None:
    """Every failure becomes a sentence for the owner in the same form, without any inner detail."""

    @app.exception_handler(sqlite3.Error)
    async def database(_: Request, exc: sqlite3.Error) -> Response:
        # the lowest byte is the kind of error; errors that Python raises by itself have neither code nor name
        kind = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if kind in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return problem(
                503, "Baza danych jest chwilowo zajęta. Panel spróbuje ponownie.", {"Retry-After": "5"}
            )
        name = getattr(exc, "sqlite_errorname", type(exc).__name__)
        return problem(503, f"Baza danych jest uszkodzona albo niedostępna ({name}).")

    @app.exception_handler(NotStopped)
    async def not_stopped(_: Request, __: NotStopped) -> Response:
        return problem(
            503,
            "Wyłącznik NIE zadziałał: nie da się zapisać ani pliku, ani bazy. Zatrzymaj system na serwerze: "
            "wyłącz handel automatyczny w MetaTraderze (przycisk Algo Trading).",
        )

    @app.exception_handler(queries.NotFound)
    async def missing(_: Request, exc: queries.NotFound) -> Response:
        return problem(404, str(exc))

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> Response:
        # the only request with a body is the kill switch, and all it holds is the reason
        names = sorted({"powód" if e["loc"][0] == "body" else str(e["loc"][-1]) for e in exc.errors()})
        return problem(422, f"Brakująca albo niepoprawna wartość: {', '.join(names)}.")

    @app.exception_handler(HTTPException)
    async def refused(_: Request, exc: HTTPException) -> Response:
        texts = {
            400: "Treści zapytania nie da się odczytać.",
            404: "Nie ma takiego adresu.",
            405: "Ten adres nie przyjmuje takiego zapytania.",
            413: "Zapytanie jest za duże.",
        }
        return problem(exc.status_code, texts.get(exc.status_code, "Serwer odmówił odpowiedzi."), exc.headers)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, _: Exception) -> Response:
        # this answer leaves outside of `Shield`; the details go to the server's log
        return problem(
            500, "Błąd programu panelu. Szczegóły są w dzienniku serwera.", _headers(request.url.path)
        )


def _built() -> bool:
    return (STATIC / "index.html").is_file()


def _serve_dashboard(app: FastAPI) -> None:
    # Windows takes the types from the registry, where other programs leave wrong entries, and a browser
    # refuses to run a script that is served as text/plain
    kinds = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
    for suffix, kind in kinds.items():
        mimetypes.add_type(kind, suffix)
    if _built():
        app.mount("/", Files(directory=STATIC, html=True))
        return

    @app.get("/", include_in_schema=False)
    async def not_built() -> HTMLResponse:
        return HTMLResponse(NOT_BUILT, status_code=503)
