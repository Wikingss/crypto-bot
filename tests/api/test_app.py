"""How the panel's server behaves whatever is asked: who may ask, what leaks, what happens when it breaks."""

import asyncio
import errno
import logging
import mimetypes
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from dataclasses import replace
from datetime import datetime, timedelta
from http.client import HTTPResponse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from desk import board, scanner, supervisor, switches
from desk.api import app as api
from desk.api import queries
from desk.config import ApiSettings
from desk.context import Context, open_context
from desk.store.db import Database, dumps, iso
from tests.api.conftest import HOME, NOW, StoppedClock
from tests.api.test_overview import ACCOUNT, GATE, QUOTE, RISK, beat_all
from tests.factories import intent


@contextmanager
def locked(ctx: Context) -> Iterator[None]:
    """Another program holds the database and does not let go."""
    other = sqlite3.connect(ctx.db.path, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        yield
    finally:
        other.execute("ROLLBACK")
        other.close()


def seen_at(ctx: Context, moment: datetime) -> bool:
    """Wait for the sign of life of this moment. It comes from another thread, on a slow disk a bit later."""
    for _ in range(1000):
        beat = board.beats(ctx.db).get("api")
        if beat is not None and beat.time == moment:
            return True
        time.sleep(0.01)
    return False


def until(true: Callable[[], object]) -> bool:
    """Wait for something that another thread does."""
    for _ in range(1000):
        if true():
            return True
        time.sleep(0.01)
    return False


def on_port(ctx: Context, port: int) -> Context:
    return replace(ctx, settings=ctx.settings.model_copy(update={"api": ApiSettings(port=port)}))


@contextmanager
def serving(ctx: Context, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[int, uvicorn.Server]]:
    """The real server on a free port, stopped at the end as the supervisor does it."""
    ready, servers = threading.Event(), []

    class Watched(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets)
            servers.append(self)
            ready.set()

    monkeypatch.setattr(uvicorn, "Server", Watched)
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    thread = threading.Thread(target=api.run, args=(on_port(ctx, port),))
    thread.start()
    try:
        assert ready.wait(10)
        yield port, servers[0]
    finally:
        for server in servers:
            server.should_exit = True
        thread.join(10)
    assert not thread.is_alive()


# -- who may ask ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1:8000",
        "localhost:8000",
        "LocalHost:8000",
        "[::1]:8000",
        "pulpit.tail1234.ts.net",
        "pulpit.tail1234.ts.net:8443",
    ],
)
def test_the_panel_answers_under_its_own_names(client: TestClient, host: str):
    assert client.get("/api/health", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "",
        "evil.example",
        "evil.example:8000",
        "127.0.0.1",
        "127.0.0.1:9000",
        "127.0.0.1:8000.evil.example",
        "localhost:8000@evil.example",
        "ts.net",
        "evilts.net",
        "pulpit.tsxnet",
        "pulpit.ts.net.evil.example",
        "evil.example/.ts.net",
        "pulpit.tail1234.ts.net:port",
        "pulpit.tail1234.ts.net.",
        "evil.example@pulpit.tail1234.ts.net",
        "pulpit..ts.net",
        ".ts.net",
        "localhost.:8000",
        "127.0.0.1.:8000",
        "127.0.0.1:08000",
        "127.0.0.1:8000, evil.example",
        "127.1:8000",
        "2130706433:8000",
        "0.0.0.0:8000",
        "[::]:8000",
        "[::ffff:127.0.0.1]:8000",
        "::1:8000",
    ],
)
@pytest.mark.parametrize("path", ["/", "/api/overview"])
def test_a_foreign_host_name_is_refused(client: TestClient, host: str, path: str):
    # a web page can point its own name at 127.0.0.1 and read the answers as if they were its own
    answer = client.get(path, headers={"Host": host})
    assert answer.status_code == 421
    assert "127.0.0.1:8000" in answer.json()["error"]


def test_what_a_proxy_says_about_the_name_does_not_count(client: TestClient):
    names = {"X-Forwarded-Host": "127.0.0.1:8000", "Forwarded": "host=127.0.0.1:8000"}
    assert client.get("/api/health", headers={"Host": "evil.example", **names}).status_code == 421
    foreign = {"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"}
    answer = client.get("/api/health", headers={"Host": "pulpit.tail1234.ts.net", **foreign})
    assert answer.status_code == 200
    assert "evil" not in answer.text + str(answer.headers)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_the_pages_of_the_framework_are_not_there(client: TestClient, path: str):
    # they would load scripts from the internet
    assert client.get(path).status_code == 404


def test_other_websites_get_no_permission_to_read_or_to_send(client: TestClient):
    foreign = {"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}
    for answer in (
        client.get("/api/health", headers=foreign),
        client.options("/api/kill", headers={**foreign, "Access-Control-Request-Headers": "x-desk"}),
    ):
        assert not [name for name in answer.headers if name.startswith("access-control")]
    assert client.options("/api/kill", headers=foreign).status_code == 405


# -- what every answer carries -------------------------------------------------------------------


def test_every_answer_is_hardened_also_the_failures(ctx: Context, monkeypatch: pytest.MonkeyPatch):
    def boom(_: Context) -> None:
        raise RuntimeError("tajny szczegol")

    monkeypatch.setattr(queries, "calendar", boom)
    client = TestClient(api.create_app(ctx), base_url=HOME, raise_server_exceptions=False)
    answers = {
        200: client.get("/api/health"),
        404: client.get("/api/nic"),
        421: client.get("/api/health", headers={"Host": "evil.example"}),
        422: client.get("/api/trades?limit=0"),
        500: client.get("/api/calendar"),
    }
    for status, answer in answers.items():
        assert answer.status_code == status
        policy = answer.headers["content-security-policy"].split("; ")
        assert policy[0] == "default-src 'self'"
        assert {"base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"} <= set(policy)
        assert "unsafe" not in "".join(policy)
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["x-frame-options"] == "DENY"
        assert answer.headers["referrer-policy"] == "no-referrer"
        assert answer.headers["cross-origin-resource-policy"] == "same-origin"
        assert answer.headers["cross-origin-opener-policy"] == "same-origin"
        assert "camera=()" in answer.headers["permissions-policy"]
        assert answer.headers["cache-control"] == "no-store"
        assert answer.headers["content-type"] == "application/json"
        assert answer.json()["now"] == "2027-01-05T15:00:00Z"


@pytest.mark.parametrize("path", ["/api", "/api/", "/api/overview/", "/api/kill/", "/api//overview"])
def test_an_address_next_to_a_real_one_is_refused_like_any_other(
    ctx: Context, built: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
):
    # a redirect would lead from the encrypted address of Tailscale to one without encryption
    for static in (built, tmp_path / "nie-ma"):
        monkeypatch.setattr(api, "STATIC", static)
        answer = TestClient(api.create_app(ctx), base_url=HOME, follow_redirects=False).get(path)
        assert answer.status_code == 404
        assert set(answer.json()) == {"now", "error"}
        assert answer.headers["cache-control"] == "no-store"


def test_long_answers_travel_compressed(client: TestClient):
    # the owner reads the panel on a phone, and it asks again every few seconds
    answer = client.get("/api/overview", headers={"Accept-Encoding": "gzip"})
    assert answer.headers["content-encoding"] == "gzip"


# -- failures ------------------------------------------------------------------------------------


def test_an_unexpected_error_is_told_without_its_details(ctx: Context, monkeypatch: pytest.MonkeyPatch):
    def boom(_: Context) -> None:
        raise RuntimeError("tajny szczegol")

    monkeypatch.setattr(queries, "calendar", boom)
    client = TestClient(api.create_app(ctx), base_url=HOME, raise_server_exceptions=False)
    answer = client.get("/api/calendar")
    assert answer.status_code == 500
    assert "tajny" not in answer.text
    assert "Traceback" not in answer.text
    assert answer.json()["error"]


@pytest.fixture
def running(ctx: Context, monkeypatch: pytest.MonkeyPatch) -> Iterator[httpx.Client]:
    """The real server, just started, with little patience for a locked database."""
    monkeypatch.setattr(api, "PATIENCE", 0.2)
    with (
        serving(ctx, monkeypatch) as (port, _),
        httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30) as client,
    ):
        assert seen_at(ctx, NOW)  # by itself it writes nothing more in the next ten seconds
        yield client


def test_nobody_waits_longer_than_the_panel_pauses_between_two_questions():
    assert api.PATIENCE < 5


def test_a_locked_database_is_reported_and_not_waited_for(ctx: Context, running: httpx.Client):
    # nobody has asked anything yet, and a full page of the panel asks many things at once
    pages = ["overview", "positions", "trades", "equity", "daily", "monthly", "markets", "alerts"]
    with ThreadPoolExecutor(len(pages)) as panel:
        with locked(ctx):
            asked = [panel.submit(running.get, f"/api/{page}") for page in pages]
            answers = [a.result(timeout=8) for a in asked]
        for answer in answers:
            assert answer.status_code == 503
            assert "zajęta" in answer.json()["error"]
            assert answer.headers["retry-after"] == "5"
        assert {running.get(f"/api/{page}").status_code for page in pages} == {200}


@contextmanager
def slow_reader(ctx: Context) -> Iterator[None]:
    """Another process reads for a long time, as the daily copy does. Until it ends nobody can commit."""
    for _ in range(3):
        ctx.db.log("trader", "system", {}, now=NOW)
    with (
        closing(sqlite3.connect(ctx.db.path, isolation_level=None)) as other,
        closing(other.execute("SELECT * FROM events")) as rows,
    ):
        rows.fetchone()
        yield


def test_a_write_that_gives_up_shuts_nobody_out(ctx: Context, running: httpx.Client):
    # an open transaction of the panel would keep even the trader from reading, until the panel is stopped
    ctx.db.query("PRAGMA busy_timeout = 20")
    with slow_reader(ctx):
        answer = running.post("/api/kill", json={"reason": "stop"}, headers=KILL)
        with pytest.raises(sqlite3.OperationalError):
            api.Pulse(ctx).step()
    assert (answer.status_code, answer.json()["journaled"]) == (200, False)
    with Database(ctx.db.path) as trader:
        trader.log("trader", "system", {}, now=NOW)
    assert running.post("/api/kill", json={"reason": "stop"}, headers=KILL).json()["journaled"] is True
    api.Pulse(ctx).step()


def test_a_damaged_database_is_reported_as_damaged(ctx: Context, running: httpx.Client):
    ctx.db.path.write_bytes(b"to nie jest baza danych" * 1000)
    answer = running.get("/api/overview")
    assert answer.status_code == 503
    assert "uszkodzona" in answer.json()["error"]
    assert "SQLITE_" in answer.json()["error"]
    assert "Traceback" not in answer.text
    assert str(ctx.state_dir) not in answer.text


def test_every_kind_of_busy_counts_as_busy(ctx: Context, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    def busy(_: Context) -> None:
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY | 1 << 8  # SQLite adds the reason in the higher bits
        raise error

    monkeypatch.setattr(queries, "overview", busy)
    assert "zajęta" in client.get("/api/overview").json()["error"]


def test_an_error_without_a_code_is_reported_too(
    ctx: Context, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    def closed(_: Context) -> None:
        raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

    monkeypatch.setattr(queries, "overview", closed)
    answer = client.get("/api/overview")
    assert answer.status_code == 503
    assert "ProgrammingError" in answer.json()["error"]


def test_an_unknown_address_gets_an_answer_in_the_same_form(client: TestClient):
    answer = client.get("/api/nic")
    assert answer.status_code == 404
    assert set(answer.json()) == {"now", "error"}


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("trades?limit=0", "limit"),
        ("trades?limit=501", "limit"),
        ("trades?limit=duzo", "limit"),
        ("trades?mode=REAL", "mode"),
        ("trades?before=" + "x" * 101, "before"),
        ("equity?days=0", "days"),
        ("equity?days=3651", "days"),
        ("daily?sessions=0", "sessions"),
        ("daily?sessions=501", "sessions"),
        ("decisions?before=0", "before"),
        ("decisions?before=99999999999999999999", "before"),
        ("decisions?only=wszystkie", "only"),
        ("alerts?before=-1", "before"),
        ("alerts?limit=1.5", "limit"),
        ("reports", "role"),
        ("reports?role=wszyscy", "role"),
    ],
)
def test_every_parameter_is_checked(client: TestClient, query: str, name: str):
    answer = client.get(f"/api/{query}")
    assert answer.status_code == 422
    assert name in answer.json()["error"]


@pytest.fixture
def entrusted(tmp_path: Path, clock: StoppedClock, monkeypatch: pytest.MonkeyPatch) -> Iterator[Context]:
    """A desk with an account and every secret. All of them stand in the sentence `SAID`."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-tajne")
    monkeypatch.setenv("DESK_ALERT_URL", "https://ntfy.example/tajne")
    monkeypatch.setenv("DESK_PING_URL", "https://ping.example/tajne")
    config = tmp_path / "config" / "desk.toml"
    config.parent.mkdir()
    config.write_text("[broker]\nlogin = 10012345\n", encoding="utf-8")
    with open_context(config, clock=clock) as context:
        yield context


SAID = "konto 10012345, sk-ant-tajne, https://ntfy.example/tajne i https://ping.example/tajne"


def test_nothing_secret_leaves_the_server_wherever_it_was_written_down(entrusted: Context):
    # other processes write messages of the broker, of libraries and of the owner into the same database
    said, ctx, db = SAID, entrusted, entrusted.db
    record = {"message": said, "login": 10012345, said: [{"deep": said}, 10012345]}
    beat_all(ctx)
    board.beat(db, "collector", NOW, status="error", detail=said)
    views = (
        ACCOUNT.model_copy(update={"login": "10012345", "server": said}),
        GATE.model_copy(update={"blocked_by": [said]}),
        RISK.model_copy(update={"halted": said}),
        board.SymbolsView(rows=[QUOTE.model_copy(update={"state": said})]),
    )
    board.post_all(db, views, NOW)
    intent(db, state="UNKNOWN", message=said)
    checks = [{"name": "kill", "ok": False, "detail": said}]
    db.log("trader", "gate", {"ok": False, "intent": "t1", "checks": checks}, now=NOW)
    db.log("trader", "order", record | {"intent": "t1"}, now=NOW)
    audited = db.log("trader", "error", record, now=NOW, ref=said, severity="critical")
    db.log("collector", "calendar", record, now=NOW, ref="forexfactory", severity="warning")
    db.log("agents", "ai", record, now=NOW, ref="auditor")
    scanner.store(db, [scanner.Row("XAUUSD", "GOLD.pro", False, 1.0, {}, (said,))], NOW)
    switches.kill(db, ctx.state_dir, actor="cli", now=NOW, reason=said)
    finding = {"text": said, "severity": "high", "events": [audited]}
    content = dumps({"summary": said, "findings": [finding], "record": record})
    report = {"ts": iso(NOW), "role": "auditor", "model": "m", "content": content, "sources": "[]"}
    db.insert("ai_reports", report)
    idea = {"ts": iso(NOW), "source": "scientist", "kind": "x", "payload": dumps(record), "status": "NEW"}
    db.insert("proposals", idea | {"note": said})
    pause = {"start": iso(NOW), "stop": iso(NOW + timedelta(hours=1)), "symbols": "[]", "source": "x"}
    db.insert("blackouts", pause | {"reason": said, "created": iso(NOW)})
    strategy = {"id": "a-1", "family": "a", "version": 1, "params": dumps(record), "fingerprint": "f"}
    strategy |= {"symbols": "[]", "status": "RESEARCH", "reason": said, "updated": iso(NOW)}
    db.insert("strategies", strategy)

    app = api.create_app(ctx)
    client = TestClient(app, base_url=HOME)
    pages = [path for path, methods in app.openapi()["paths"].items() if "get" in methods]
    answers = [client.get(path, params={"role": "auditor"}) for path in pages]
    answers.append(client.post("/api/kill", json={"reason": said}, headers=KILL))
    assert len(answers) == 17
    told = 0
    for answer in answers:
        assert answer.status_code == 200, answer.url
        assert "tajne" not in answer.text, answer.url
        assert "10012345" not in answer.text, answer.url
        told += answer.text.count("konto ***45")
    assert told >= 20  # the sentences themselves are there


def test_nothing_secret_gets_into_the_log_of_the_server(
    entrusted: Context, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
):
    def fail(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError(SAID)

    monkeypatch.setattr(board, "beat", fail)
    damaged = {"ts": SAID, "source": "scientist", "kind": "x", "payload": "{}", "status": "NEW"}
    entrusted.db.insert("proposals", damaged)
    libraries = ("uvicorn", "uvicorn.error", "fastapi", "asyncio", "concurrent.futures")
    with serving(entrusted, monkeypatch) as (port, _):
        assert httpx.get(f"http://127.0.0.1:{port}/api/ai", trust_env=False).status_code == 500
        for name in libraries:
            logging.getLogger(name).error("%s mowi: %s", name, SAID)
    log = "".join(capfd.readouterr())
    assert "Traceback" in log
    assert [name for name in libraries if f"{name} mowi: konto ***45, ***, *** i ***" not in log] == []
    assert "brak znaku zycia w bazie: konto ***45" in log
    assert "tajne" not in log
    assert "10012345" not in log


def test_only_a_whole_secret_is_taken_out_of_a_text(ctx: Context):
    # a placeholder for a key would eat the letters of every text, and a ticket can contain the login
    broker = ctx.settings.broker.model_copy(update={"login": 10012345})
    settings = ctx.settings.model_copy(update={"broker": broker})
    secrets = replace(ctx.secrets, anthropic_api_key="x", ping_url="-")
    texts = ["exclusive: extra-long text", "pozycja 9100123456"]
    board.post(ctx.db, GATE.model_copy(update={"blocked_by": texts}), NOW)
    client = TestClient(api.create_app(replace(ctx, settings=settings, secrets=secrets)), base_url=HOME)
    assert client.get("/api/overview").json()["gate"]["blocked_by"] == texts


# -- the pages of the dashboard ------------------------------------------------------------------


@pytest.fixture
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>Desk</title>", encoding="utf-8")
    (static / "assets" / "index-1a2b.js").write_text("console.log(1)", encoding="utf-8")
    (static / "assets" / "index-1a2b.css").write_text("body{}", encoding="utf-8")
    (tmp_path / "sekret.txt").write_text("nie dla panelu", encoding="utf-8")
    monkeypatch.setattr(api, "STATIC", static)
    return static


def test_a_missing_dashboard_is_explained(ctx: Context, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(api, "STATIC", tmp_path / "nie-ma")
    client = TestClient(api.create_app(ctx), base_url=HOME)
    answer = client.get("/")
    assert answer.status_code == 503
    assert answer.headers["content-type"] == "text/html; charset=utf-8"
    assert "Panel nie jest zbudowany" in answer.text
    assert client.get("/api/health").status_code == 200


def test_the_dashboard_is_served_and_checked_for_updates(ctx: Context, built: Path):
    client = TestClient(api.create_app(ctx), base_url=HOME)
    page = client.get("/")
    assert page.status_code == 200
    assert "<title>Desk</title>" in page.text
    # after an update of the program the browser must not keep the old panel
    assert page.headers["cache-control"] == "no-cache"
    again = client.get("/", headers={"If-None-Match": page.headers["etag"]})
    assert again.status_code == 304


def test_nothing_outside_the_dashboard_can_be_read(ctx: Context, built: Path):
    client = TestClient(api.create_app(ctx), base_url=HOME)
    for path in ("/../sekret.txt", "/%2e%2e/sekret.txt", "/assets/..%2f..%2fsekret.txt", "/..%5csekret.txt"):
        assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/../sekret.txt",
        "/assets/../../sekret.txt",
        "/..\\sekret.txt",
        "/%2e%2e/sekret.txt",
        "/./../sekret.txt",
        "//{outside}/sekret.txt",
        "/{outside}/sekret.txt",
        "/assets/{outside}/sekret.txt",
        "/\x00/sekret.txt",
        "/index.html\x00.js",
        "/index.html/../../sekret.txt",
        "/assets",
        "/assets/",
        "/" + "a" * 5000,
    ],
)
def test_no_way_of_writing_a_path_leads_out_of_the_dashboard(ctx: Context, built: Path, path: str):
    # as the server has decoded it: a client would tidy up such an address before it sends it
    status, headers, body = request(ctx, "GET", path.format(outside=built.parent))
    assert status == 404
    assert b"nie dla panelu" not in body
    assert str(built).encode() not in body
    assert headers["x-content-type-options"] == "nosniff"


def test_a_name_that_no_file_on_windows_can_have_is_not_found(ctx: Context, built: Path, monkeypatch):
    def look_up(self: StaticFiles, path: str) -> None:
        # what Windows answers to a name that is too long: WinError 123, which is no ENAMETOOLONG
        raise OSError(errno.EINVAL, "The filename, directory name, or volume label syntax is incorrect", path)

    monkeypatch.setattr(StaticFiles, "lookup_path", look_up)
    status, _, body = request(ctx, "GET", "/" + "a" * 5000)
    assert status == 404
    assert "Nie ma takiego adresu." in body.decode()


def test_the_files_of_the_dashboard_are_hardened_too(ctx: Context, built: Path):
    client = TestClient(api.create_app(ctx), base_url=HOME)
    page = client.get("/")
    again = client.get("/", headers={"If-None-Match": page.headers["etag"]})
    part = client.get("/assets/index-1a2b.js", headers={"Range": "bytes=0-3"})
    assert [a.status_code for a in (page, again, part)] == [200, 304, 206]
    for answer in (page, again, part, client.get("/assets/index-1a2b.css")):
        for name, value in api.HARDENING.items():
            assert answer.headers[name] == value
        assert not [name for name in answer.headers if name.startswith("access-control")]


def test_scripts_have_the_right_type_even_when_windows_says_otherwise(ctx: Context, built: Path):
    # on Windows the types come from the registry, and other programs leave text/plain there for .js;
    # with nosniff the browser would then refuse to run the panel at all
    before = {suffix: mimetypes.guess_type(f"x{suffix}")[0] for suffix in (".html", ".js", ".css")}
    try:
        for suffix in before:
            mimetypes.add_type("text/plain", suffix)
        client = TestClient(api.create_app(ctx), base_url=HOME)
        page = client.get("/").headers["content-type"]
        script = client.get("/assets/index-1a2b.js").headers["content-type"]
        style = client.get("/assets/index-1a2b.css").headers["content-type"]
    finally:
        for suffix, kind in before.items():
            mimetypes.add_type(kind or "", suffix)
    assert page.startswith("text/html")
    assert script.startswith("text/javascript")
    assert style.startswith("text/css")


# -- kill switch ---------------------------------------------------------------------------------

KILL = {"X-Desk": "kill"}


def test_the_kill_switch_can_be_engaged_from_the_panel(ctx: Context, client: TestClient):
    answer = client.post("/api/kill", json={"reason": "  spread \n oszalał "}, headers=KILL)
    assert answer.status_code == 200
    assert answer.json()["kill"]["engaged"] is True
    assert answer.json()["journaled"] is True
    assert "spread oszalał" in switches.killed(ctx.db, ctx.state_dir)
    (event,) = ctx.db.events(kind="control", ref="kill")
    assert (event.actor, event.payload["reason"], event.ts) == ("panel", "spread oszalał", NOW)


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ('"a\\ud83d"', "a"),  # half of an emoji, as left by a text field that cuts at a fixed length
        ('"a\\u0000b\\u202ec"', "a b c"),
        ('"' + "x" * 5000 + '"', "x" * 500),
    ],
)
def test_an_odd_reason_is_repaired_and_never_a_reason_not_to_stop(
    ctx: Context, client: TestClient, typed: str, kept: str
):
    body = f'{{"reason": {typed}}}'
    answer = client.post("/api/kill", content=body, headers={**KILL, "Content-Type": "application/json"})
    assert answer.status_code == 200
    assert ctx.db.events(kind="control", ref="kill")[0].payload["reason"] == kept


@pytest.mark.parametrize("headers", [{}, {"X-Desk": "tak"}, {"X-Desk": ""}])
def test_the_kill_switch_needs_the_header_that_a_foreign_page_cannot_send(
    ctx: Context, client: TestClient, headers: dict[str, str]
):
    assert client.post("/api/kill", json={"reason": "x"}, headers=headers).status_code == 422
    assert switches.killed(ctx.db, ctx.state_dir) == ""


@pytest.mark.parametrize(
    "body",
    ['{"reason": ""}', '{"reason": " \\n "}', "{}", "[]", "reason=x", '{"reason": 5}', '{"reason": "x"'],
)
def test_the_kill_switch_needs_a_reason(ctx: Context, client: TestClient, body: str):
    answer = client.post("/api/kill", content=body, headers={**KILL, "Content-Type": "application/json"})
    assert answer.status_code == 422
    assert "powód" in answer.json()["error"]
    assert switches.killed(ctx.db, ctx.state_dir) == ""


@pytest.mark.parametrize("body", [b'{"reason": "\xff"}', b'{"reason": ' + b"[" * 30_000])
def test_an_unreadable_request_says_so(ctx: Context, client: TestClient, body: bytes):
    answer = client.post("/api/kill", content=body, headers={**KILL, "Content-Type": "application/json"})
    assert (answer.status_code, answer.json()["error"]) == (400, "Treści zapytania nie da się odczytać.")
    assert switches.killed(ctx.db, ctx.state_dir) == ""


def test_a_form_of_a_foreign_page_cannot_engage_the_kill_switch(ctx: Context, client: TestClient):
    for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", ""):
        answer = client.post("/api/kill", content='{"reason": "x"}', headers={**KILL, "Content-Type": kind})
        assert answer.status_code == 422
    assert client.post("/api/kill", content='{"reason": "x"}', headers=KILL).status_code == 422
    assert switches.killed(ctx.db, ctx.state_dir) == ""


@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_only_a_post_engages_the_kill_switch(ctx: Context, built: Path, method: str):
    client = TestClient(api.create_app(ctx), base_url=HOME)
    answer = client.request(method, "/api/kill", content='{"reason": "x"}', headers=JSON)
    assert answer.status_code in (404, 405)
    assert switches.killed(ctx.db, ctx.state_dir) == ""


JSON = {**KILL, "Content-Type": "application/json"}


def request(
    ctx: Context, method: str, path: str, pieces: list[bytes] | None = None
) -> tuple[int, dict[str, str], bytes]:
    """Ask on the level of the protocol: the test client would tidy up the path and join the pieces.
    Takes from `pieces` what the server reads. Returns status, headers and body of the answer."""
    sent: list[Any] = []
    pieces = [b""] if pieces is None else pieces

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": pieces.pop(0), "more_body": bool(pieces)}

    async def send(message: Any) -> None:
        sent.append(message)

    headers = [(k.lower().encode(), v.encode()) for k, v in {**JSON, "Host": "127.0.0.1:8000"}.items()]
    scope = {"type": "http", "method": method, "path": path, "query_string": b"", "headers": headers}
    asyncio.run(api.create_app(ctx)(scope, receive, send))
    found = {k.decode(): v.decode() for k, v in sent[0]["headers"]}
    return sent[0]["status"], found, b"".join(m.get("body", b"") for m in sent)


def test_a_stop_that_arrives_in_pieces_counts(ctx: Context):
    # a proxy on the way may pass even the smallest request on like this
    assert request(ctx, "POST", "/api/kill", [b'{"reason": ', b'"awaria"}'])[0] == 200
    assert "awaria" in switches.killed(ctx.db, ctx.state_dir)


def test_a_huge_request_is_refused(ctx: Context, client: TestClient):
    answer = client.post("/api/kill", content=b"x" * (api.MOST_BYTES + 1), headers=JSON)
    assert answer.status_code == 413
    assert "za duże" in answer.json()["error"]
    assert answer.headers["X-Frame-Options"] == "DENY"
    assert switches.killed(ctx.db, ctx.state_dir) == ""


def test_a_huge_request_is_not_read_to_its_end(ctx: Context):
    # any page open in a browser of the owner can send one, and reading it would stop the server for seconds
    pieces = [b"x" * 1024] * 1000
    assert request(ctx, "POST", "/api/kill", pieces)[0] == 413
    assert 1000 - len(pieces) == api.MOST_BYTES // 1024 + 1


def test_the_kill_switch_works_while_the_database_is_locked(ctx: Context, running: httpx.Client):
    with locked(ctx), ThreadPoolExecutor(1) as owner:
        pressed = owner.submit(running.post, "/api/kill", json={"reason": "stop"}, headers=KILL)
        answer = pressed.result(timeout=8)  # somebody is waiting for this one
    assert answer.status_code == 200
    assert answer.json()["kill"]["engaged"] is True
    assert answer.json()["journaled"] is False
    assert (ctx.state_dir / switches.KILL_FILE).read_text("utf-8") == "stop"


def test_the_kill_switch_works_when_its_file_cannot_be_written(ctx: Context, client: TestClient):
    (ctx.state_dir / switches.KILL_FILE).mkdir()  # any OSError will do
    answer = client.post("/api/kill", json={"reason": "stop"}, headers=KILL)
    assert answer.status_code == 200
    assert answer.json()["kill"]["engaged"] is True
    assert answer.json()["journaled"] is True
    control = ctx.db.control("kill")
    assert control is not None
    assert control.value == "on"


@pytest.fixture
def full_disk(ctx: Context, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(type(ctx.db), "set_control", fail)


@pytest.mark.usefixtures("full_disk")
def test_the_panel_does_not_claim_a_stop_that_did_not_happen(ctx: Context):
    nowhere = replace(ctx, state_dir=ctx.db.path / "nie-katalog")  # any OSError will do
    client = TestClient(api.create_app(nowhere), base_url=HOME)
    answer = client.post("/api/kill", json={"reason": "stop"}, headers=KILL)
    assert answer.status_code == 503
    assert "NIE zadziałał" in answer.json()["error"]
    assert str(ctx.state_dir) not in answer.text


@pytest.mark.usefixtures("full_disk")
def test_a_file_without_the_reason_is_still_a_stop(
    ctx: Context, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    # on a full disk the file is created and stays empty; the desk only asks whether it is there
    def half(path: Path, *_: object, **__: object) -> None:
        path.touch()
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", half)
    answer = client.post("/api/kill", json={"reason": "stop"}, headers=KILL)
    assert switches.killed(ctx.db, ctx.state_dir)
    assert answer.status_code == 200
    assert answer.json()["kill"]["engaged"] is True
    assert answer.json()["journaled"] is False


@pytest.mark.usefixtures("full_disk")
def test_a_file_that_the_owner_has_made_with_another_ending_is_a_stop_as_well(
    ctx: Context, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    (ctx.state_dir / "KILL.txt").touch()

    def fail(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", fail)
    answer = client.post("/api/kill", json={"reason": "stop"}, headers=KILL)
    assert switches.killed(ctx.db, ctx.state_dir)
    assert answer.status_code == 200


def test_many_fingers_on_the_kill_switch_at_once_do_no_harm(ctx: Context):
    with TestClient(api.create_app(ctx), base_url=HOME) as client, ThreadPoolExecutor(8) as crowd:
        pressed = [
            crowd.submit(client.post, "/api/kill", json={"reason": f"powod {i}"}, headers=KILL)
            for i in range(16)
        ]
        assert {p.result(timeout=20).status_code for p in pressed} == {200}
    reasons = {e.payload["reason"] for e in ctx.db.events(kind="control", ref="kill")}
    assert reasons == {f"powod {i}" for i in range(16)}
    ctx.db.verify_journal()


def test_nothing_but_the_kill_switch_can_be_changed_from_the_panel(ctx: Context):
    paths = api.create_app(ctx).openapi()["paths"]
    changing = {(p, m) for p, methods in paths.items() for m in methods if m != "get"}
    assert changing == {("/api/kill", "post")}
    assert len(paths) == 17


# -- the process ---------------------------------------------------------------------------------


def test_the_process_shows_signs_of_life(ctx: Context, built: Path):
    with TestClient(api.create_app(ctx), base_url=HOME):
        assert seen_at(ctx, NOW)
    beat = board.beats(ctx.db)["api"]
    assert beat.status == "ok"
    assert beat.pid > 0


def test_the_signs_of_life_go_on_also_after_a_failure(
    ctx: Context, clock: StoppedClock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    # the supervisor restarts a panel that has been silent for two minutes
    assert board.SILENCE["api"].total_seconds() > 3 * api.BEAT
    monkeypatch.setattr(api, "BEAT", 0.01)
    troubles, write = [sqlite3.OperationalError("database is locked")], board.beat

    def moody(*args: Any, **kwargs: Any) -> None:
        if troubles:
            raise troubles.pop()
        write(*args, **kwargs)

    monkeypatch.setattr(board, "beat", moody)
    with TestClient(api.create_app(ctx), base_url=HOME) as client:
        assert seen_at(ctx, NOW)
        clock.moment = NOW + timedelta(minutes=1)
        assert seen_at(ctx, clock.moment)
        assert client.get("/api/health").status_code == 200
    assert "database is locked" in caplog.text


def test_a_missing_dashboard_shows_in_the_sign_of_life(
    ctx: Context, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setattr(api, "STATIC", tmp_path / "nie-ma")
    api.Pulse(ctx).step()
    beat = board.beats(ctx.db)["api"]
    assert beat.status == "degraded"
    assert "panel" in beat.detail


def test_slow_questions_hold_up_neither_the_others_nor_the_kill_switch(
    ctx: Context, monkeypatch: pytest.MonkeyPatch
):
    begun, go_on, threads = threading.Semaphore(0), threading.Event(), set()
    answer, before = queries.overview, threading.enumerate()

    def slow(context: Context) -> object:
        threads.add(threading.current_thread())
        begun.release()
        go_on.wait(20)
        return answer(context)

    monkeypatch.setattr(queries, "overview", slow)
    with TestClient(api.create_app(ctx), base_url=HOME) as client, ThreadPoolExecutor(20) as crowd:
        try:
            asked = [crowd.submit(client.get, "/api/overview")]
            assert begun.acquire(timeout=10)
            assert crowd.submit(client.get, "/api/health").result(timeout=10).status_code == 200
            asked += [crowd.submit(client.get, "/api/overview") for _ in range(3 * api.THREADS)]
            assert all(begun.acquire(timeout=10) for _ in range(api.THREADS - 1))
            pressed = crowd.submit(client.post, "/api/kill", json={"reason": "stop"}, headers=KILL)
            assert pressed.result(timeout=10).status_code == 200
        finally:
            go_on.set()
        assert {a.result(timeout=20).status_code for a in asked} == {200}
    # every thread keeps a database connection until the end of the process, so threads that come and go,
    # like those of the framework, would pile up open files for months
    assert len(threads) == api.THREADS
    # whoever closes the database afterwards must not take it away from a query
    assert not [t.name for t in threading.enumerate() if t not in before]


def test_the_server_answers_on_its_port_until_it_is_stopped(ctx: Context, monkeypatch: pytest.MonkeyPatch):
    with serving(ctx, monkeypatch) as (port, server):
        addresses = {s.getsockname()[0] for listener in server.servers for s in listener.sockets}
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
            answer = http.get("/api/health")
            foreign = http.get("/api/health", headers={"Host": "127.0.0.1:8000"})
    assert addresses == {"127.0.0.1"}
    assert answer.status_code == 200
    assert "server" not in answer.headers
    assert foreign.status_code == 421
    assert board.beats(ctx.db)["api"].time == NOW


@pytest.mark.parametrize(
    "hosts", [["127.0.0.1:{port}", "evil.example"], ["evil.example", "127.0.0.1:{port}"], []]
)
def test_a_request_with_two_names_or_none_is_refused(
    ctx: Context, monkeypatch: pytest.MonkeyPatch, hosts: list[str]
):
    with serving(ctx, monkeypatch) as (port, _), socket.create_connection(("127.0.0.1", port), 5) as line:
        names = "".join(f"Host: {host.format(port=port)}\r\n" for host in hosts)
        line.sendall(f"GET /api/health HTTP/1.1\r\n{names}Connection: close\r\n\r\n".encode())
        assert line.recv(100).startswith(b"HTTP/1.1 400")


def test_a_request_under_way_is_answered_before_the_server_ends(
    ctx: Context, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(api, "PATIENCE", 0.5)
    with ThreadPoolExecutor(1) as panel, serving(ctx, monkeypatch) as (port, server), locked(ctx):
        begun = threading.Event()
        original = queries.overview

        def slow(context: Context) -> object:
            begun.set()
            return original(context)

        monkeypatch.setattr(queries, "overview", slow)
        asked = panel.submit(httpx.get, f"http://127.0.0.1:{port}/api/overview", trust_env=False, timeout=20)
        assert begun.wait(10)
        server.should_exit = True
        assert asked.result(timeout=20).status_code == 503


@pytest.fixture
def config(ctx: Context, monkeypatch: pytest.MonkeyPatch) -> uvicorn.Config:
    """How the server is set up, without starting it."""
    kept: list[uvicorn.Config] = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: kept.append(self.config))
    api.run(ctx)
    return kept[0]


def test_a_visitor_who_hangs_up_does_not_close_the_port_on_windows(
    config: uvicorn.Config, monkeypatch: pytest.MonkeyPatch
):
    # the usual event loop there stops listening for good when a connection breaks while it is accepted,
    # and the process goes on giving signs of life
    monkeypatch.setattr("uvicorn.loops.asyncio.sys", SimpleNamespace(platform="win32"))
    assert config.get_loop_factory() is asyncio.SelectorEventLoop


def test_a_connection_outlives_the_pause_between_two_questions_of_the_panel(config: uvicorn.Config):
    # it asks every five and every sixty seconds; if the server hangs up just then, a question gets lost,
    # and Tailscale does not repeat the one that engages the kill switch
    assert config.timeout_keep_alive > 60


def test_the_server_ends_before_the_supervisor_loses_patience(config: uvicorn.Config):
    # half a request, from a phone that lost its network, would hold it up for ever
    assert config.timeout_graceful_shutdown is not None
    assert config.timeout_graceful_shutdown + api.PATIENCE < supervisor.PATIENCE


def test_a_taken_port_is_explained(ctx: Context):
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        with pytest.raises(SystemExit, match=rf"port {port} jest zajety albo zablokowany"):
            api.run(on_port(ctx, port))


# -- open lines ----------------------------------------------------------------------------------

ASK = b"GET /api/health HTTP/1.1\r\nHost: pulpit.tail1234.ts.net\r\n\r\n"
STOP = (
    b"POST /api/kill HTTP/1.1\r\nHost: pulpit.tail1234.ts.net\r\nX-Desk: kill\r\n"
    b"Content-Type: application/json\r\nContent-Length: 18\r\n\r\n"
)
HALVES = {"half of the headers": ASK[:30], "no body": STOP, "half of the body": STOP + b'{"reason"'}


@contextmanager
def lines(port: int, count: int, room: int = 0) -> Iterator[list[socket.socket]]:
    """Connections on which nobody has said anything yet. `room` is for bytes that nobody has read."""
    opened: list[socket.socket] = []
    try:
        for _ in range(count):
            line = socket.socket()
            opened.append(line)
            line.settimeout(10)
            if room:
                line.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, room)
            line.connect(("127.0.0.1", port))
        yield opened
    finally:
        for line in opened:
            line.close()


def answer(line: socket.socket) -> int:
    """Read one whole answer. Returns its status."""
    with HTTPResponse(line) as response:
        response.begin()
        response.read()
        return response.status


def hung_up(line: socket.socket) -> bool:
    """Has the server closed the connection, or does it do so within ten seconds?"""
    try:
        while line.recv(65536):
            pass
    except TimeoutError:
        return False
    except ConnectionError:
        pass
    return True


def test_there_are_never_more_lines_than_the_event_loop_can_bear(
    ctx: Context, monkeypatch: pytest.MonkeyPatch
):
    assert api.LINES < 500  # on Windows it asks select(), which takes 512 sockets
    monkeypatch.setattr(api, "REQUEST", 60)
    with serving(ctx, monkeypatch) as (port, server), lines(port, 300) as silent:
        assert all(hung_up(line) for line in silent[api.LINES :])
        assert len(server.server_state.connections) == api.LINES


def test_silent_lines_shut_the_owner_out_for_a_moment_only(
    ctx: Context, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    assert api.REQUEST <= 10  # the moment, in seconds
    with serving(ctx, monkeypatch) as (port, _), lines(port, 1) as (open_page,):
        open_page.sendall(ASK)
        assert answer(open_page) == 200
        monkeypatch.setattr(api, "REQUEST", 1)
        with lines(port, 300) as silent:
            open_page.sendall(ASK)
            assert answer(open_page) == 200
            assert all(hung_up(line) for line in silent)
            began = time.monotonic()
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as new_page:
                assert new_page.get("/api/health").status_code == 200
                assert new_page.post("/api/kill", json={"reason": "stop"}, headers=KILL).status_code == 200
            assert time.monotonic() - began < 2
    assert "stop" in switches.killed(ctx.db, ctx.state_dir)
    assert capsys.readouterr().err == ""  # nor can anybody fill the disk with them


@pytest.mark.parametrize("half", HALVES.values(), ids=HALVES)
def test_half_a_request_is_not_waited_for(ctx: Context, monkeypatch: pytest.MonkeyPatch, half: bytes):
    with serving(ctx, monkeypatch) as (port, _), lines(port, 3) as (first, later, at_once):
        later.sendall(ASK)
        assert answer(later) == 200
        monkeypatch.setattr(api, "REQUEST", 0.5)
        first.sendall(half)
        later.sendall(half)
        at_once.sendall(ASK + half)
        assert all(hung_up(line) for line in (first, later, at_once))


def test_whoever_asks_wrongly_writes_nothing_into_the_log(
    ctx: Context, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
):
    # he could fill the disk with it, and then the trader cannot write down its trades
    encrypted = b"\x16\x03\x01\x02\x00"
    websocket = ASK[:-2] + b"Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n"
    with serving(ctx, monkeypatch) as (port, _), lines(port, 2) as visitors:
        for line, words in zip(visitors, (encrypted, websocket), strict=True):
            line.sendall(words)
            answer(line)
    assert "".join(capfd.readouterr()) == ""


def test_a_request_that_ends_in_nonsense_writes_nothing_into_the_log(
    ctx: Context, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
):
    # nothing is answered faster than a foreign name, so the answer meets the nonsense
    asked = b"POST / HTTP/1.1\r\nHost: evil.example\r\nTransfer-Encoding: chunked\r\n\r\n"
    with serving(ctx, monkeypatch) as (port, _), lines(port, 2) as (at_once, answered):
        at_once.sendall(asked + b"nonsense\r\n")
        answered.sendall(asked)
        assert answer(answered) == 421
        answered.sendall(b"nonsense\r\n")
        assert all(hung_up(line) for line in (at_once, answered))
    assert "".join(capfd.readouterr()) == ""


def test_a_request_that_trickles_in_does_not_keep_its_line(ctx: Context, monkeypatch: pytest.MonkeyPatch):
    with serving(ctx, monkeypatch) as (port, server), lines(port, 1) as (line,):
        assert until(lambda: server.server_state.connections)
        monkeypatch.setattr(api, "REQUEST", 0.5)
        line.sendall(ASK[:-2] + b"X-Slow: ")
        with suppress(ConnectionError):
            for _ in range(100):
                line.sendall(b"a")
                time.sleep(0.05)
        assert not server.server_state.connections


def test_a_request_that_arrives_in_pieces_is_answered(ctx: Context, monkeypatch: pytest.MonkeyPatch):
    # a phone in a bad network sends it like this
    words = STOP + b'{"reason": "stop"}'
    with serving(ctx, monkeypatch) as (port, _), lines(port, 1) as (line,):
        for start in range(0, len(words), 20):
            line.sendall(words[start : start + 20])
            time.sleep(0.02)
        assert answer(line) == 200
    assert "stop" in switches.killed(ctx.db, ctx.state_dir)


def test_a_browser_keeps_its_lines_between_its_questions(ctx: Context, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(api, "REQUEST", 1)
    with serving(ctx, monkeypatch) as (port, _), lines(port, 6) as browser:
        for pause in (0, 1.2):
            time.sleep(pause)
            for line in browser:
                line.sendall(ASK)
            assert [answer(line) for line in browser] == [200] * 6


def test_a_slow_answer_is_not_cut_off(ctx: Context, monkeypatch: pytest.MonkeyPatch):
    # time is short for the one who asks; a database that is busy is no fault of his
    health = queries.health

    def slow(context: Context) -> object:
        time.sleep(0.6)
        return health(context)

    monkeypatch.setattr(queries, "health", slow)
    with serving(ctx, monkeypatch) as (port, server), lines(port, 1) as (line,):
        assert until(lambda: server.server_state.connections)
        monkeypatch.setattr(api, "REQUEST", 0.2)
        line.sendall(ASK)
        assert answer(line) == 200


def fetch(built: Path, size: int, *more: bytes) -> bytes:
    """Put a file of this size among those of the dashboard. Returns the request for it."""
    file = built / "assets" / f"{size}.js"
    file.write_bytes(b"x" * size)
    return b"\r\n".join([ASK.replace(b"api/health", b"assets/" + file.name.encode())[:-4], *more, b"", b""])


def test_an_answer_that_nobody_takes_does_not_keep_its_line(
    ctx: Context, built: Path, monkeypatch: pytest.MonkeyPatch
):
    # a small one is out of the hands of the program that wrote it, and yet somebody has to take it
    sizes = (50_000, 500_000)
    words = [fetch(built, size, *more) for size in sizes for more in ([], [b"Connection: close"])]
    monkeypatch.setattr(api, "KEEP_ALIVE", 1)
    monkeypatch.setattr(api, "REQUEST", 60)  # an answer has longer: a phone may lose its network for a while
    with serving(ctx, monkeypatch) as (port, server):
        server.servers[0].sockets[0].setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        with lines(port, len(words) + 1, room=4096) as visitors:
            for line, said in zip(visitors, [*words, words[0]], strict=True):
                line.sendall(said)
            assert until(lambda: len(server.server_state.connections) == len(visitors))
            time.sleep(0.2)
            visitors[-1].sendall(ASK)  # who goes on asking must read as well
            assert until(lambda: not server.server_state.connections)


def test_an_answer_that_is_taken_slowly_arrives(ctx: Context, built: Path, monkeypatch: pytest.MonkeyPatch):
    words, part = fetch(built, 2_000_000), 100_000
    monkeypatch.setattr(api, "KEEP_ALIVE", 1)
    with serving(ctx, monkeypatch) as (port, server):
        server.servers[0].sockets[0].setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
        with lines(port, 1, room=65536) as (line,), HTTPResponse(line) as response:
            line.sendall(words)
            response.begin()
            for _ in range(20):
                assert len(response.read(part)) == part
                time.sleep(0.1)
