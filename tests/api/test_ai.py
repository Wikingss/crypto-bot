"""What the language models cost and what they wrote."""

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from desk.ai import auditor, researcher, scientist
from desk.ai.budget import Budget, Usage
from desk.ai.client import Answer, RoleContext
from desk.api import queries
from desk.api.app import create_app
from desk.config import OPUS
from desk.context import Context
from desk.reports import discreet
from desk.store.db import dumps, iso
from tests.api.conftest import HOME, NOW, StoppedClock, lab_report, publish


def written(
    ctx: Context,
    role: str,
    content: str,
    *,
    sources: str = "[]",
    moment: datetime = NOW,
    call: int | None = None,
) -> int:
    row = {"ts": iso(moment), "role": role, "model": OPUS, "content": content, "sources": sources}
    return ctx.db.insert("ai_reports", row | {"call_id": call})


def test_a_desk_without_a_key_says_so(client: TestClient):
    data = client.get("/api/ai").json()
    assert (data["enabled"], data["key_present"]) == (True, False)
    assert data["spending"] == {"today": 0.0, "today_limit": 0.5, "month": 0.0, "month_limit": 5.0}
    assert (data["usage"], data["runs"], data["reports"], data["proposals"]) == ([], [], [], [])


def test_agents_that_are_switched_off_are_shown_as_off(ctx: Context):
    off = ctx.settings.model_copy(update={"ai": ctx.settings.ai.model_copy(update={"enabled": False})})
    client = TestClient(create_app(replace(ctx, settings=off)), base_url=HOME)
    assert client.get("/api/ai").json()["enabled"] is False


def test_the_key_itself_never_leaves_the_server(ctx: Context):
    rich = replace(ctx, secrets=replace(ctx.secrets, anthropic_api_key="sk-ant-tajne"))
    answer = TestClient(create_app(rich), base_url=HOME).get("/api/ai")
    assert answer.json()["key_present"] is True
    assert "tajne" not in answer.text


def test_spending_is_what_the_budget_counts(ctx: Context, client: TestClient, clock: StoppedClock):
    budget = Budget(ctx.db, ctx.settings.ai, ctx.clock)
    clock.moment = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    budget.reserve("auditor", OPUS, 0.4, "a")  # last month
    clock.moment = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    budget.reserve("auditor", OPUS, 0.3, "b")  # never finished, so it counts in full
    clock.moment = NOW
    call = budget.reserve("researcher", OPUS, 0.2, "c")
    budget.settle(call, [Usage(OPUS, input=1000, output=500, cache_read=2000, cache_write=100)], "ok")
    failed = budget.reserve("researcher", OPUS, 0.1, "d")
    budget.settle(failed, None, "timeout", "brak odpowiedzi")

    data = client.get("/api/ai").json()
    cost = 0.1 + (1000 * 4 + 500 * 20 + 2000 * 0.2 + 100 * 5) / 1e6
    assert data["spending"]["today"] == pytest.approx(cost)
    assert data["spending"]["month"] == pytest.approx(cost + 0.3)
    assert data["usage"] == [
        {
            "role": "auditor", "model": OPUS, "calls": 1, "failed": 0, "input_tokens": 0, "output_tokens": 0,
            "cost": 0.3,
        },
        {
            "role": "researcher", "model": OPUS, "calls": 2, "failed": 1, "input_tokens": 3100,
            "output_tokens": 500, "cost": pytest.approx(cost),
        },
    ]  # fmt: skip


def test_the_last_run_of_every_agent_tells_why_a_report_is_old(ctx: Context, client: TestClient):
    def ran(role: str, moment: datetime, **payload: Any) -> None:
        ctx.db.log("agents", "ai", payload, now=moment, ref=role)

    ran("researcher", NOW - timedelta(days=1), message="researcher: raport 1", ok=True)
    ran("researcher", NOW, message="researcher: nie bylo nic do zrobienia", ok=True)
    ran("auditor", NOW, message="auditor: model nie odpowiedzial, rachunek 1234567", ok=False)
    ran("sources", NOW, message="zrodlo Fed pominiete")
    ran("scientist", NOW - timedelta(days=9), something="else")
    assert client.get("/api/ai").json()["runs"] == [
        {
            "role": "auditor", "time": "2027-01-05T15:00:00Z", "ok": False,
            "text": "auditor: model nie odpowiedzial, rachunek ***67",
        },
        {
            "role": "researcher", "time": "2027-01-05T15:00:00Z", "ok": True,
            "text": "researcher: nie bylo nic do zrobienia",
        },
        {"role": "scientist", "time": "2026-12-27T15:00:00Z", "ok": None, "text": "something: else"},
    ]  # fmt: skip


def test_only_the_latest_report_of_every_agent_is_shown(ctx: Context, client: TestClient):
    written(ctx, "researcher", dumps({"summary": "stare"}), moment=NOW - timedelta(days=1))
    number = written(ctx, "researcher", dumps({"summary": "nowe"}))
    written(ctx, "auditor", dumps({"findings": []}))
    reports = {r["role"]: r for r in client.get("/api/ai").json()["reports"]}
    assert set(reports) == {"auditor", "researcher"}
    assert reports["researcher"] == {
        "id": number, "time": "2027-01-05T15:00:00Z", "role": "researcher", "model": OPUS, "cost": None,
        "session": None, "summary": "nowe", "claims": [], "blackouts": [], "findings": [], "hypotheses": [],
        "caveat": None, "discarded": 0, "items": [], "content": {"summary": "nowe"},
    }  # fmt: skip


def test_the_older_reports_of_an_agent_can_be_read_too(ctx: Context, client: TestClient):
    numbers = []
    for days in range(queries.REPORTS + 5, 0, -1):
        moment = NOW - timedelta(days=days)
        numbers.append(written(ctx, "auditor", dumps({"summary": f"{days} dni temu"}), moment=moment))
        written(ctx, "researcher", dumps({"summary": "inny agent"}), moment=moment)
    data = client.get("/api/reports?role=auditor").json()
    assert data["now"] == "2027-01-05T15:00:00Z"
    assert [r["id"] for r in data["rows"]] == numbers[: -queries.REPORTS - 1 : -1]
    assert {r["role"] for r in data["rows"]} == {"auditor"}
    assert (data["rows"][1]["time"], data["rows"][1]["summary"]) == ("2027-01-03T15:00:00Z", "2 dni temu")
    assert data["rows"][0] in client.get("/api/ai").json()["reports"]
    assert client.get("/api/reports?role=scientist").json()["rows"] == []


def test_a_report_comes_with_what_it_has_cost(ctx: Context, client: TestClient):
    budget = Budget(ctx.db, ctx.settings.ai, ctx.clock)
    paid = budget.reserve("auditor", OPUS, 0.2, "a")
    cost = budget.settle(paid, [Usage(OPUS, input=1000, output=500)], "ok")
    unknown = budget.reserve("auditor", OPUS, 0.1, "b")
    budget.settle(unknown, None, "ok")  # nobody knows its price, so all that was reserved counts
    for call in (None, paid, unknown):
        written(ctx, "auditor", "{}", call=call)
    rows = client.get("/api/reports?role=auditor").json()["rows"]
    assert [r["cost"] for r in rows] == [0.1, pytest.approx(cost), None]
    (latest,) = client.get("/api/ai").json()["reports"]
    assert latest == rows[0]


class Told:
    """A model that is told what to answer to its question."""

    def __init__(self, ctx: Context, answer: Callable[[str], dict[str, Any]]) -> None:
        self._budget, self._answer = Budget(ctx.db, ctx.settings.ai, ctx.clock), answer

    def ask[M: BaseModel](self, role: str, system: str, content: str, schema: type[M], **_: Any) -> Answer[M]:
        call = self._budget.reserve(role, OPUS, 0.01, "")
        return Answer(schema.model_validate(self._answer(content)), OPUS, call, 0.01)


TITLE = "Federal Reserve Board announces an unscheduled meeting"
FEED = f"""<rss version="2.0"><channel><item><title>{TITLE}</title>
<link>https://www.federalreserve.gov/newsevents/unscheduled.htm</link>
<description>The Board will meet on January 6, 2027 at 2:00 p.m.</description>
<pubDate>Tue, 05 Jan 2027 12:00:00 GMT</pubDate></item></channel></rss>"""


@pytest.fixture
def role(ctx: Context) -> Iterator[RoleContext]:
    """What the agents get to work with; of all announcements only one of the Fed can be read."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/feeds/press_all.xml":
            return httpx.Response(200, stream=httpx.ByteStream(FEED.encode()))
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        yield RoleContext(ctx.settings, ctx.db, http, discreet)


def test_a_briefing_comes_with_the_announcements_that_prove_it(
    ctx: Context, client: TestClient, role: RoleContext
):
    def answer(question: str) -> dict[str, Any]:
        number = re.findall(r'<item id="([^"]+)"', question)[0]
        return {
            "summary": "Fed zapowiedział nadzwyczajne posiedzenie.",
            "claims": [
                {"text": "Posiedzenie jest nadzwyczajne.", "quote": TITLE, "item_id": number},
                {"text": "Stopy spadną.", "quote": "rates will certainly fall", "item_id": number},
            ],
            "windows": [
                {
                    "reason": "posiedzenie Fed", "quote": TITLE, "item_id": number,
                    "start": "2027-01-06T18:30:00+00:00", "stop": "2027-01-06T20:30:00+00:00",
                }
            ],
        }  # fmt: skip

    researcher.run(role, Told(ctx, answer), NOW)
    (report,) = client.get("/api/ai").json()["reports"]
    (item,) = report["items"]
    assert item == {
        "id": item["id"], "source": "Fed", "title": TITLE, "published": "2027-01-05T12:00:00Z",
        "url": "https://www.federalreserve.gov/newsevents/unscheduled.htm",
    }  # fmt: skip
    assert report["summary"] == "Fed zapowiedział nadzwyczajne posiedzenie."
    assert report["claims"] == [{"text": "Posiedzenie jest nadzwyczajne.", "quote": TITLE, "item": item}]
    assert report["blackouts"] == [
        {
            "start": "2027-01-06T18:30:00Z", "stop": "2027-01-06T20:30:00Z", "reason": "posiedzenie Fed",
            "quote": TITLE, "item": item,
        }
    ]  # fmt: skip
    assert (report["discarded"], report["session"], report["findings"]) == (1, None, [])


def test_an_audit_comes_with_the_journal_entries_that_prove_it(
    ctx: Context, client: TestClient, role: RoleContext
):
    monday = NOW - timedelta(days=1)
    checks = [
        {"name": "kill", "ok": True, "detail": "wylacznik awaryjny nie jest wcisniety"},
        {"name": "spread", "ok": False, "detail": "spread 0.9, dozwolony 0.6"},
    ]
    refused = ctx.db.log("trader", "gate", {"ok": False, "checks": checks}, now=monday)
    lost = {"message": "brak odpowiedzi dla rachunku 1234567"}
    failed = ctx.db.log("trader", "error", lost, now=monday, severity="warning")
    findings = [
        {"text": "Broker nie odpowiedział.", "severity": "high", "events": [failed, refused]},
        {"text": "Zmyślona uwaga.", "severity": "low", "events": [999]},
    ]
    auditor.run(role, Told(ctx, lambda _: {"summary": "Trudna sesja.", "findings": findings}), NOW)
    (report,) = client.get("/api/ai").json()["reports"]
    assert (report["session"], report["summary"]) == ("2027-01-04", "Trudna sesja.")
    moment = "2027-01-04T15:00:00Z"
    assert report["findings"] == [
        {
            "text": "Broker nie odpowiedział.",
            "severity": "high",
            "events": [
                {
                    "id": refused, "time": moment, "kind": "gate",
                    "text": "sygnał odrzucony: spread 0.9, dozwolony 0.6",
                },
                {"id": failed, "time": moment, "kind": "error", "text": "brak odpowiedzi dla rachunku ***67"},
            ],
        }
    ]  # fmt: skip
    assert (report["discarded"], report["items"], report["claims"], report["blackouts"]) == (1, [], [], [])


def test_ideas_come_with_a_caveat_and_wait_for_a_person(ctx: Context, client: TestClient, role: RoleContext):
    publish(ctx, lab_report("noise-abc123"))
    reason = "Duży ruch przyciąga następnych kupujących."
    ideas = [
        {"family": "noise", "params": [{"name": "band", "value": "1.3"}], "reason": reason},
        {"family": "astrology", "params": [], "reason": "Księżyc jest w pełni."},
    ]
    told = Told(ctx, lambda _: {"summary": "Przewaga jest mała.", "hypotheses": ideas})
    scientist.run(role, told, NOW)
    data = client.get("/api/ai").json()
    (report,), (proposal,) = data["reports"], data["proposals"]
    assert (report["summary"], report["discarded"], report["items"]) == ("Przewaga jest mała.", 1, [])
    assert "tylko pomysły" in report["caveat"]
    assert report["hypotheses"] == [{"family": "noise", "params": {"band": 1.3}, "reason": reason}]
    assert (proposal["kind"], proposal["status"]) == ("hypothesis", "NEW")
    assert (proposal["hypothesis"]["family"], proposal["hypothesis"]["params"]) == ("noise", {"band": 1.3})
    assert proposal["hypothesis"]["reason"].startswith("Duzy ruch")


@pytest.mark.parametrize(
    ("payload", "text"),
    [
        ({"ok": True, "checks": [{"name": "kill", "ok": True}]}, "sygnał przyjęty"),
        ({"ok": False, "checks": [{"name": "spread", "ok": False}]}, "sygnał odrzucony: Spread"),
        ({"ok": False, "checks": "?"}, "sygnał odrzucony"),
        ({"ok": ["?"]}, "decyzja bramki"),
    ],
)
def test_a_decision_of_the_gate_is_told_in_words(
    ctx: Context, client: TestClient, payload: dict[str, Any], text: str
):
    number = ctx.db.log("trader", "gate", payload, now=NOW)
    written(ctx, "auditor", dumps({"findings": [{"text": "x", "severity": "low", "events": [number]}]}))
    (report,) = client.get("/api/ai").json()["reports"]
    assert report["findings"][0]["events"][0]["text"] == text


def test_a_report_of_another_form_does_not_break_the_page(ctx: Context, client: TestClient):
    odd = {
        "session": "wczoraj",
        "summary": ["?"],
        "claims": [1, {"text": "bez cytatu"}, {"text": "dobre", "quote": "q", "item_id": ["?"]}],
        "windows": [{"start": "jutro", "stop": None, "reason": "x", "quote": "q"}],
        "findings": [
            {"text": "x", "severity": "apocalypse"},
            {"text": "y", "severity": "low", "events": "?"},
        ],
        "hypotheses": [{"family": "fade", "params": {}, "reason": "x"}, {"family": "fade", "reason": "x"}],
        "dropped_claims": "dwa",
        "dropped_findings": True,
    }
    written(
        ctx,
        "auditor",
        dumps(odd),
        sources=dumps([5, {"id": "a"}, {"id": "b", "source": "Fed", "title": "T"}]),
    )
    written(ctx, "researcher", "[]", sources="{}")
    written(ctx, "scientist", '{"sharpe": NaN, "deep": [Infinity]}', sources="nic")
    answer = client.get("/api/ai")
    first, second, third = json.loads(answer.text, parse_constant=pytest.fail)["reports"]
    assert (first["session"], first["summary"], first["discarded"], first["content"]) == (None, None, 0, odd)
    assert first["claims"] == [{"text": "dobre", "quote": "q", "item": None}]
    assert first["blackouts"] == []
    assert first["findings"] == [{"text": "y", "severity": "low", "events": []}]
    assert first["hypotheses"] == [{"family": "fade", "params": {}, "reason": "x"}]
    assert first["items"] == [{"id": "b", "source": "Fed", "title": "T", "url": None, "published": None}]
    assert (second["content"], second["items"]) == ({}, [])
    assert (third["content"], third["items"]) == ({"sharpe": None, "deep": [None]}, [])


def test_proposals_wait_for_a_person_newest_first(ctx: Context, client: TestClient):
    def propose(**more: object) -> int:
        row = {
            "ts": iso(NOW), "source": "ai:scientist", "kind": "hypothesis", "status": "NEW",
            "payload": dumps({"family": "noise"}),
        }  # fmt: skip
        return ctx.db.insert("proposals", row | more)

    decided = propose(status="REJECTED", decided_at=iso(NOW), decided_by="cli", note="za podobne")
    waiting = propose()
    first, second = client.get("/api/ai").json()["proposals"]
    assert first == {
        "id": waiting, "time": "2027-01-05T15:00:00Z", "source": "ai:scientist", "kind": "hypothesis",
        "status": "NEW", "decided_at": None, "decided_by": None, "note": "",
        # another version of the program wrote something else
        "hypothesis": None, "payload": {"family": "noise"},
    }  # fmt: skip
    assert (second["id"], second["decided_at"]) == (decided, "2027-01-05T15:00:00Z")
    assert (second["decided_by"], second["note"]) == ("cli", "za podobne")
    for _ in range(queries.PROPOSALS):
        propose()
    assert len(client.get("/api/ai").json()["proposals"]) == queries.PROPOSALS
