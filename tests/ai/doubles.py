"""Stand-ins for the outside world: a clock, the service of the models behind the real SDK, and the web."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import httpx
import httpx2

from desk.ai.budget import Budget
from desk.ai.client import ClaudeModel, connect
from desk.config import OPUS, AiSettings

#: A Tuesday during New York winter time: 07:00 there is 12:00 UTC.
NOW = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)
KEY = "sk-ant-test-0123456789"


class ManualClock:
    """Moves only when told to, or when somebody sleeps."""

    def __init__(self, now: datetime = NOW) -> None:
        self.time = now

    def now(self) -> datetime:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += timedelta(seconds=seconds)


class Claude:
    """Gives the prepared answers one after another and keeps the requests.

    An answer is a response, an exception, or a function that makes one of them from the request.
    """

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []
        self.http = httpx2.Client(transport=httpx2.MockTransport(self._handle))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        assert self.answers, "a request nobody expected"
        answer = self.answers.pop(0)
        if not isinstance(answer, httpx2.Response | BaseException):
            answer = answer(request)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


def tokens(given=1000, made=100, model=None, **more) -> dict:
    counts = {"input_tokens": given, "output_tokens": made}
    counts |= {"cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    return counts | ({"model": model} if model else {}) | more


def message(content, /, *, stop="end_turn", model=OPUS, usage=None, **more) -> httpx2.Response:
    """An answer of the service. `content` is the object the model wrote, or its raw text."""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    body = {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [
            {"type": "thinking", "thinking": "", "signature": "c2ln"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": usage or tokens(),
    }
    return httpx2.Response(200, json=body | more, headers={"request-id": "req_01"})


def error(status: int, kind: str, text="something went wrong", code=None, **headers) -> httpx2.Response:
    details = {"details": {"error_code": code}} if code else {}
    body = {"type": "error", "error": {"type": kind, "message": text, **details}, "request_id": "req_02"}
    names = {name.replace("_", "-"): value for name, value in headers.items()}
    return httpx2.Response(status, json=body, headers={"request-id": "req_02", **names})


class Web:
    """The internet: prepared answers by address. Everything else cannot be reached."""

    def __init__(self, pages: dict[str, httpx.Response | Exception | bytes]) -> None:
        self.pages, self.requests = pages, []
        self.client = httpx.Client(transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        page = self.pages.get(str(request.url), httpx.ConnectError("unreachable"))
        if isinstance(page, Exception):
            raise page
        if isinstance(page, bytes):
            return httpx.Response(200, stream=httpx.ByteStream(page))
        if page.is_stream_consumed:  # built from a text; a network would deliver it as a stream
            return httpx.Response(
                page.status_code, headers=page.headers, stream=httpx.ByteStream(page.content)
            )
        return page


SAMPLES = Path(__file__).parent / "samples"
FEEDS = {
    "https://www.federalreserve.gov/feeds/press_all.xml": "fed_press.xml",
    "https://www.federalreserve.gov/feeds/speeches.xml": "fed_speeches.xml",
    "https://www.ecb.europa.eu/rss/press.xml": "ecb_press.xml",
    "https://apps.bea.gov/rss/rss.xml": "bea.xml",
}


def recorded() -> dict[str, bytes]:
    """The feeds as they were on 2026-12-22, cut to their first items."""
    return {url: (SAMPLES / name).read_bytes() for url, name in FEEDS.items()}


def feed(*items: str) -> bytes:
    return f"<rss version='2.0'><channel><title>x</title>{''.join(items)}</channel></rss>".encode()


def entry(title: str, text="", *, link="https://www.federalreserve.gov/a.htm", date="") -> str:
    """One item of a feed. The texts are escaped, so they arrive exactly as given."""
    return (
        f"<item><title>{escape(title)}</title><link>{escape(link)}</link>"
        f"<description>{escape(text)}</description><pubDate>{escape(date)}</pubDate></item>"
    )


def asked(db, *answers, clock=None, daily=0.5, monthly=100.0) -> tuple[ClaudeModel, Claude]:
    """A model on the real SDK with the default daily limit, and the service behind it."""
    claude = Claude(*answers)
    settings = AiSettings(daily_usd=daily, monthly_usd=monthly)
    budget = Budget(db, settings, clock or ManualClock())
    return ClaudeModel(connect(KEY, lambda: None, claude.http), budget, (KEY,)), claude


def tables(db) -> dict[str, list[tuple]]:
    """The whole content of the database, to see what an action has changed."""
    names = [r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    return {n: [tuple(r) for r in db.query(f"SELECT * FROM {n}")] for n in names}


def changed(before: dict[str, list[tuple]], after: dict[str, list[tuple]]) -> set[str]:
    return {name for name in after if before[name] != after[name]}
