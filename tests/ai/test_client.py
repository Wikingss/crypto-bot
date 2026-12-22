"""One question to a model, through the real SDK and a transport that never leaves the computer.

Whatever comes back, the call must end up settled in the books, and the caller must get either checked
data or one stable reason.
"""

import json
import logging

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from desk.ai.auditor import Audit
from desk.ai.budget import Budget
from desk.ai.client import REASONS, AiUnavailable, ClaudeModel, connect, introduce
from desk.ai.researcher import Briefing
from desk.ai.scientist import Ideas
from desk.config import OPUS, AiSettings
from desk.store.db import Database
from tests.ai.doubles import KEY, Claude, ManualClock, error, message, tokens

HAIKU = "claude-haiku-5-5"
MILLION = 1_000_000


class Mood(BaseModel):
    text: str
    score: int


GOOD = {"text": "spokojnie", "score": 3}


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """The SDK waits between its attempts; here the waits are written down instead."""
    seen: list[float] = []
    monkeypatch.setattr("anthropic._base_client.time.sleep", seen.append)
    return seen


class Desk:
    """A model on the real SDK, with the service of the test behind it."""

    def __init__(self, db, *answers, daily=5.0, hide=()):
        self.db, self.claude, self.signs_of_life = db, Claude(*answers), []
        self.budget = Budget(db, AiSettings(daily_usd=daily, monthly_usd=100), ManualClock())
        client = connect(KEY, lambda: self.signs_of_life.append(1), self.claude.http)
        self.model = ClaudeModel(client, self.budget, hide)

    def ask(self, content="Jak nastroj?", *, model=OPUS, max_tokens=1000, effort="low"):
        return self.model.ask(
            "auditor", "Badz zwiezly.", content, Mood, model=model, max_tokens=max_tokens, effort=effort
        )

    def fail(self, **more) -> AiUnavailable:
        with pytest.raises(AiUnavailable) as caught:
            self.ask(**more)
        return caught.value

    @property
    def rows(self):
        return [dict(r) for r in self.db.query("SELECT * FROM ai_calls ORDER BY id")]


@pytest.mark.parametrize(
    "shown", [KEY, f"{KEY[:8]}...", f"(ending in {KEY[-4:]})", f"{KEY[:15]}\n{KEY[15:]}", "x" * 280 + KEY]
)
@pytest.mark.parametrize("status", [400, 401, 403, 429])
def test_an_error_that_shows_the_key_or_a_part_of_it_is_kept_without_its_text(db, status, shown):
    desk = Desk(db, error(status, "some_error", f"The key {shown} has no access"))
    failed = desk.fail()
    assert desk.rows[0]["error"] == f"HTTP {status} some_error req_02"
    assert str(failed) == f"{REASONS[failed.reason]}: {desk.rows[0]['error']}"


# -- the request ---------------------------------------------------------------------------------


def test_the_request_asks_for_the_schema_and_allows_a_stand_in_after_a_refusal(db):
    desk = Desk(db, message(GOOD))
    desk.ask(effort="high")
    (request,), (body,) = desk.claude.requests, desk.claude.bodies
    assert str(request.url).startswith("https://api.anthropic.com/v1/messages")
    assert request.headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    schema = body["output_config"].pop("format")
    assert body == {
        "model": OPUS,
        "max_tokens": 1000,
        "system": "Badz zwiezly.",
        "messages": [{"role": "user", "content": "Jak nastroj?"}],
        "output_config": {"effort": "high"},
        "fallbacks": "default",
    }
    assert schema["type"] == "json_schema"
    assert schema["schema"]["additionalProperties"] is False
    assert schema["schema"]["required"] == ["text", "score"]
    assert request.extensions["timeout"] == {"connect": 10, "read": 120, "write": 120, "pool": 120}


TOPIC, LOGIN = "https://ntfy.sh/desk-4f1c9a27b0", "5012345"
#: Entries of the journal, prices and amounts, some of them with the digits of the login inside.
ORDINARY = f"events 1501234, 1{LOGIN}, {LOGIN}0; 3612.45, 1.{LOGIN}, {LOGIN}.50 USD, 100000 USD; noise-136f"


@pytest.mark.parametrize(
    ("text", "sent"),
    [
        (f"klucz {KEY}, adres {TOPIC}/json", "klucz ***, adres ***/json"),
        (
            f"{LOGIN}: (#{LOGIN}), acc{LOGIN}, konto.{LOGIN}-demo.",
            "***45: (#***45), acc***45, konto.***45-demo.",
        ),
        (f"rachunek {LOGIN}. {ORDINARY}", f"rachunek ***45. {ORDINARY}"),
    ],
)
def test_a_question_leaves_without_the_secrets_and_with_every_other_number(db, text, sent):
    desk = Desk(db, message(GOOD), hide=(KEY, TOPIC, "", LOGIN))  # one of the addresses is not set
    desk.model.ask("auditor", text, text, Mood, model=OPUS, max_tokens=1000, effort="low")
    (body,) = desk.claude.bodies
    assert (body["system"], body["messages"][0]["content"]) == (sent, sent)


@pytest.mark.parametrize("schema", [Briefing, Audit, Ideas])
def test_no_object_of_a_list_ends_with_a_long_text(schema):
    """After such an object the newer models may end the whole list."""
    objects = anthropic.transform_schema(schema)["$defs"].values()
    assert {list(o["properties"])[-1] for o in objects} <= {"item_id", "severity", "family", "name"}
    assert all(o["required"] == list(o["properties"]) for o in objects)


@pytest.mark.parametrize(
    "model", ["claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5"]
)
def test_every_other_model_that_may_refuse_has_a_stand_in_too(db, model):
    desk = Desk(db, message(GOOD, model=model))
    desk.ask(model=model)
    assert desk.claude.requests[0].headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert desk.claude.bodies[0]["fallbacks"] == "default"


@pytest.mark.parametrize("model", [HAIKU, "claude-opus-4-8", "claude-sonnet-5"])
def test_a_model_without_stand_ins_is_asked_without_the_beta(db, model):
    desk = Desk(db, message(GOOD, model=model))
    desk.ask(model=model)
    assert "anthropic-beta" not in desk.claude.requests[0].headers
    assert "fallbacks" not in desk.claude.bodies[0]


def test_the_environment_cannot_send_the_key_to_another_address(db, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.org")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-another")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "another-token")
    desk = Desk(db, message(GOOD))
    desk.ask()
    (request,) = desk.claude.requests
    assert request.url.host == "api.anthropic.com"
    assert KEY in request.headers.get("authorization", "") + request.headers.get("x-api-key", "")
    assert not any("another" in value for value in request.headers.values())


# -- a good answer -------------------------------------------------------------------------------


def test_a_good_answer_is_data_and_is_paid_for(db):
    desk = Desk(db, message(GOOD, usage=tokens(1000, 100)))
    answer = desk.ask()
    assert answer.data == Mood(text="spokojnie", score=3)
    assert (answer.model, answer.call_id, answer.cost_usd) == (OPUS, 1, pytest.approx(6000 / MILLION))
    (row,) = desk.rows
    assert (row["status"], row["error"], row["input_tokens"], row["output_tokens"]) == ("ok", "", 1000, 100)
    assert row["cost_usd"] == answer.cost_usd
    assert row["reserved_usd"] > row["cost_usd"]


def test_after_a_refusal_the_model_that_answered_is_stored_and_both_are_paid_for(db):
    usage = tokens(
        1200,
        300,
        iterations=[
            {"type": "message", **tokens(1000, 50, model=OPUS)},
            {"type": "fallback_message", **tokens(1200, 300, model="claude-opus-5")},
        ],
    )
    change = {"type": "fallback", "from": {"model": OPUS}, "to": {"model": "claude-opus-5"}}
    change["trigger"] = {"type": "refusal", "category": "cyber", "explanation": None}
    content = [change, {"type": "text", "text": json.dumps(GOOD)}]
    desk = Desk(db, message("", content=content, model="claude-opus-5", usage=usage))
    answer = desk.ask()
    assert answer.data == Mood(**GOOD)
    assert answer.model == desk.rows[0]["model"] == "claude-opus-5"
    assert answer.cost_usd == pytest.approx((4000 + 1000 + 6000 + 7500) / MILLION)
    assert (desk.rows[0]["input_tokens"], desk.rows[0]["output_tokens"]) == (2200, 350)


def test_for_a_while_after_a_refusal_the_stand_in_answers_alone_and_only_it_is_paid_for(db):
    attempts = [{"type": "fallback_message", **tokens(1000, 100, model="claude-opus-5")}]
    desk = Desk(db, message(GOOD, model="claude-opus-5", usage=tokens(iterations=attempts)))
    answer = desk.ask()
    assert (answer.model, answer.cost_usd) == ("claude-opus-5", pytest.approx(7500 / MILLION))


@pytest.mark.parametrize("nameless", [{}, {"model": None}])
def test_an_attempt_without_a_model_name_is_paid_at_the_price_of_the_model_that_was_asked(db, nameless):
    attempts = [
        {"type": "message", **tokens(1000, 0), **nameless},
        {"type": "fallback_message", **tokens(1000, 0, model="claude-opus-5")},
    ]
    desk = Desk(db, message(GOOD, model="claude-opus-5", usage=tokens(iterations=attempts)))
    assert desk.ask().cost_usd == pytest.approx((4000 + 5000) / MILLION)


def test_the_hash_tells_whether_two_requests_were_the_same(db):
    desk = Desk(db, message(GOOD), message(GOOD), message(GOOD), message(GOOD))
    desk.ask()
    desk.ask()
    desk.ask("Inne pytanie")
    desk.ask(effort="high")
    first, second, other_text, other_effort = (r["request_hash"] for r in desk.rows)
    assert first == second
    assert len({first, other_text, other_effort}) == 3
    assert len(first) == 64


# -- answers that are not accepted ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("stop", "reason"),
    [
        ("refusal", "refusal"),
        ("max_tokens", "max_tokens"),
        ("schema_enforcement_failed", "schema_enforcement_failed"),
        ("pause_turn", "unfinished"),
        ("something_new", "unfinished"),
        (None, "unfinished"),
    ],
)
def test_only_a_finished_answer_is_accepted_even_when_its_text_looks_right(db, stop, reason):
    desk = Desk(db, message(GOOD, stop=stop))
    assert desk.fail().reason == reason
    assert (desk.rows[0]["status"], desk.rows[0]["cost_usd"]) == (reason, pytest.approx(6000 / MILLION))
    assert len(desk.claude.requests) == 1


def test_a_refusal_names_its_category(db):
    details = {"type": "refusal", "category": "cyber", "explanation": None}
    desk = Desk(db, message("", stop="refusal", stop_details=details))
    assert str(desk.fail()) == f"{REASONS['refusal']}: cyber"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "to nie jest JSON",
        '{"text": "uciete',
        '{"text": "bez oceny"}',
        '{"text": "x", "score": "duzo"}',
        "[]",
    ],
)
def test_an_answer_that_does_not_fit_the_schema_is_refused_but_paid_for(db, text):
    desk = Desk(db, message(text))
    assert desk.fail().reason == "invalid_answer"
    assert (desk.rows[0]["status"], desk.rows[0]["cost_usd"]) == (
        "invalid_answer",
        pytest.approx(6000 / MILLION),
    )


@pytest.mark.parametrize("content", [[], [{}], [{"type": "text"}], [{"type": "text", "text": None}]])
def test_an_answer_without_any_text_is_refused(db, content):
    desk = Desk(db, message("", content=content))
    assert desk.fail().reason == "invalid_answer"
    assert desk.rows[0]["cost_usd"] == pytest.approx(6000 / MILLION)


@pytest.mark.parametrize(
    "body",
    [
        httpx2.Response(200, html="<html><body>Zaloguj sie do sieci hotelowej</body></html>"),
        httpx2.Response(200, json=["nie", "ten", "ksztalt"]),
        httpx2.Response(200, json={"model": OPUS, "stop_reason": "end_turn", "content": []}),
        httpx2.Response(200, content=b""),
        message(GOOD, usage={"input_tokens": -5, "output_tokens": 1}),
    ],
)
def test_when_the_answer_does_not_say_what_was_used_the_whole_reservation_stays_booked(db, body):
    desk = Desk(db, body)
    assert desk.fail().reason == "invalid_answer"
    assert desk.rows[0]["cost_usd"] is None
    assert desk.budget.spent_today() == desk.rows[0]["reserved_usd"] > 0


# -- errors --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (error(400, "invalid_request_error"), "request"),
        (error(401, "authentication_error"), "auth"),
        (error(402, "billing_error"), "billing"),
        (error(403, "permission_error"), "auth"),
        (error(403, "permission_error", code="organization_on_hold"), "billing"),
        (error(404, "not_found_error"), "request"),
        (error(413, "request_too_large"), "request"),
        (error(429, "rate_limit_error"), "rate_limit"),
        (error(429, "rate_limit_error", retry_after="3600"), "rate_limit"),
        (error(429, "rate_limit_error", retry_after="Tue, 05 Jan 2027 13:00:00 GMT"), "rate_limit"),
        (error(429, "rate_limit_error", code="enforced_spend_limit_reached"), "spend_limit"),
        (error(529, "overloaded_error", retry_after="86400"), "overloaded"),
        (error(503, "overloaded_error"), "overloaded"),
        (httpx2.Response(418, text="I am a teapot"), "request"),
    ],
)
def test_a_request_that_was_turned_away_is_free_and_is_not_repeated(db, waits, answer, reason):
    desk = Desk(db, answer)
    assert desk.fail().reason == reason
    assert (desk.rows[0]["status"], desk.rows[0]["cost_usd"]) == (reason, 0)
    assert (len(desk.claude.requests), waits) == (1, [])


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (error(500, "api_error"), "server"),
        (error(500, "timeout_error"), "timeout"),
        (error(504, "timeout_error"), "timeout"),
        (error(408, "timeout_error"), "timeout"),
        (httpx2.Response(502, html="<h1>Bad gateway</h1>"), "server"),
        (error(503, "api_error", retry_after="2"), "server"),  # it does not say that it was overloaded
        (httpx2.Response(503, html="<h1>Service unavailable</h1>"), "server"),
        (httpx2.Response(504, html="<h1>Gateway time-out</h1>"), "timeout"),
        (httpx2.Response(408), "timeout"),
        (error(500, "api_error", x_should_retry="true", retry_after="2"), "server"),
        (httpx2.ReadTimeout("slow"), "timeout"),
        (httpx2.WriteTimeout("slow"), "timeout"),
        (httpx2.ReadError("reset"), "connection"),
        (httpx2.RemoteProtocolError("Server disconnected without sending a response."), "connection"),
    ],
)
def test_a_request_that_may_have_been_worked_on_is_not_repeated_and_counts_in_full(db, waits, answer, reason):
    """Every repetition could be billed again, but only one attempt was reserved."""
    desk = Desk(db, answer)
    assert desk.fail().reason == reason
    assert (desk.rows[0]["status"], desk.rows[0]["cost_usd"]) == (reason, None)
    assert desk.budget.spent_today() == desk.rows[0]["reserved_usd"]
    assert (len(desk.claude.requests), waits) == (1, [])


def test_a_process_stopped_in_the_middle_of_a_call_leaves_it_booked_in_full(db):
    desk = Desk(db, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        desk.ask()
    assert (desk.rows[0]["status"], desk.rows[0]["cost_usd"]) == ("reserved", None)
    assert desk.budget.spent_today() == desk.rows[0]["reserved_usd"]


def test_an_answer_that_breaks_off_in_the_middle_counts_in_full(db):
    def half():
        yield b'{"id": "msg_01", "type": "mess'
        raise httpx2.ReadError("connection reset")

    desk = Desk(db, httpx2.Response(200, headers={"content-type": "application/json"}, content=half()))
    assert desk.fail().reason == "connection"
    assert (len(desk.claude.requests), desk.rows[0]["cost_usd"]) == (1, None)


@pytest.mark.parametrize(
    "trouble",
    [
        error(529, "overloaded_error"),
        error(429, "rate_limit_error", retry_after="2"),
        error(529, "overloaded_error", retry_after_ms="999999999"),
        httpx2.ConnectError("refused"),
        httpx2.ConnectTimeout("no answer"),
    ],
)
def test_a_request_that_nobody_worked_on_is_repeated_twice_at_most(db, waits, trouble):
    desk = Desk(db, trouble, trouble, message(GOOD))
    assert desk.ask().data.score == 3
    assert (len(desk.claude.requests), len(waits), len(desk.rows)) == (3, 2, 1)
    assert max(waits) <= 30
    assert len(desk.signs_of_life) == 3  # every attempt can take minutes, so each one reports first


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        (error(529, "overloaded_error"), "overloaded"),
        (httpx2.Response(529), "overloaded"),
        (httpx2.ConnectError("refused"), "connection"),
    ],
)
def test_after_three_attempts_it_gives_up_without_any_cost(db, trouble, reason):
    desk = Desk(db, trouble, trouble, trouble)
    assert desk.fail().reason == reason
    assert (len(desk.claude.requests), desk.rows[0]["cost_usd"]) == (3, 0)


def test_what_the_service_said_is_kept_for_whoever_looks_for_the_cause(db):
    said = "You have reached your specified API usage limits.\n" + "x" * 1000
    desk = Desk(db, error(400, "invalid_request_error", said))
    failure = desk.fail()
    expected = "HTTP 400 invalid_request_error req_02: You have reached your specified API usage limits. xxx"
    assert desk.rows[0]["error"].startswith(expected)
    assert str(failure) == f"{REASONS['request']}: {desk.rows[0]['error']}"
    assert len(desk.rows[0]["error"]) <= 300


@pytest.mark.parametrize(
    ("level", "answer"),
    [
        (logging.DEBUG, error(401, "authentication_error", f"invalid key {KEY}")),
        (logging.INFO, httpx2.ReadError(f"Bearer {KEY}")),  # DEBUG would show the traceback of the SDK
    ],
)
def test_the_key_is_written_nowhere(db, caplog, level, answer):
    caplog.set_level(level)
    failure = Desk(db, answer).fail()
    assert "sk-ant" not in f"{failure!r} {failure}"
    assert b"sk-ant" not in db.path.read_bytes()
    assert "sk-ant" not in caplog.text


def test_neither_the_question_nor_the_answer_gets_into_the_books_or_the_log(db, caplog):
    caplog.set_level(logging.INFO)
    desk = Desk(db, message(GOOD), message("spokojnie, ale to nie jest JSON"))
    desk.ask("Tajne pytanie")
    failure = desk.fail(content="Tajne pytanie")
    written = f"{failure} {desk.rows} {caplog.text}"
    assert "HTTP Request" in written
    assert "Tajne" not in written
    assert "spokojnie" not in written


# -- the limits ----------------------------------------------------------------------------------


def test_nothing_is_sent_when_the_worst_case_does_not_fit_in_the_budget(db):
    desk = Desk(db, daily=0.04)
    failure = desk.fail(max_tokens=1000)  # 1000 tokens of the model and 1000 of its stand-in: 0.045
    assert failure.reason == "budget"
    assert "dzienny limit" in str(failure)
    assert (desk.claude.requests, desk.rows) == ([], [])


FIGURES = "3612.45, " * 1000  # 8000 tokens for a model that reads every figure and sign on its own


class Explained(Mood):
    __doc__ = FIGURES


@pytest.mark.parametrize(
    "question", [(FIGURES, "Jak nastroj?", Mood), ("Krotko.", FIGURES, Mood), ("Krotko.", "", Explained)]
)
def test_the_reservation_covers_every_part_of_the_question_and_what_the_service_adds(db, question):
    desk = Desk(db, message(GOOD))
    desk.model.ask("auditor", *question, model=OPUS, max_tokens=500, effort="low")
    assert desk.rows[0]["reserved_usd"] >= ((8000 + 1000) * (4 + 5) + 500 * (20 + 25)) / MILLION


def test_a_model_without_a_price_is_refused_before_anything_is_sent(db):
    desk = Desk(db)
    failure = desk.fail(model="claude-unknown-9")
    assert failure.reason == "no_price"
    assert "claude-unknown-9" in str(failure)
    assert (desk.claude.requests, desk.rows) == ([], [])


def test_every_reason_has_words_for_the_owner_that_a_windows_console_can_print():
    assert all(text.isascii() and text for text in REASONS.values())


# -- the question before anything is asked ------------------------------------------------------


def card(model=OPUS, **more) -> httpx2.Response:
    """What the service tells about one of its models."""
    known = {"id": model, "type": "model", "display_name": "Claude", "created_at": "2026-10-01T00:00:00Z"}
    return httpx2.Response(200, json=known | {"lifecycle": "active"} | more, headers={"request-id": "req_03"})


def introduced(*answers, models=(OPUS,)) -> Claude:
    claude = Claude(*answers)
    introduce(connect(KEY, lambda: None, claude.http), models)
    return claude


def test_every_model_is_looked_up_once_and_nothing_is_asked():
    claude = introduced(card(), card(HAIKU), models=[OPUS, HAIKU, OPUS])
    assert [(r.method, r.url.path) for r in claude.requests] == [
        ("GET", f"/v1/models/{OPUS}"),
        ("GET", f"/v1/models/{HAIKU}"),
    ]


@pytest.mark.parametrize(
    ("answer", "reason", "said"),
    [
        (error(401, "authentication_error", "invalid x-api-key"), "auth", "invalid x-api-key"),
        (error(403, "permission_error"), "auth", "ANTHROPIC_API_KEY"),
        (error(404, "not_found_error", "model: claude-opus-5-6"), "request", "claude-opus-5-6"),
        (card(lifecycle="retired"), "request", "claude-opus-5-6"),
        (httpx2.ReadTimeout("slow"), "timeout", ""),
        (httpx2.ReadError("reset"), "connection", ""),
        (httpx2.Response(200, html="<h1>Zaloguj sie do sieci hotelowej</h1>"), "invalid_answer", ""),
        (httpx2.Response(200, json=["nie", "ten", "ksztalt"]), "invalid_answer", ""),
        (httpx2.Response(200, json={"status": "ok"}), "invalid_answer", ""),
    ],
)
def test_a_key_or_a_model_that_does_not_work_is_found_before_anything_is_asked(answer, reason, said):
    with pytest.raises(AiUnavailable) as failed:
        introduced(answer)
    assert failed.value.reason == reason
    assert said in str(failed.value)
    assert KEY not in str(failed.value)


def test_a_service_that_cannot_be_reached_is_no_fault_of_the_key():
    with pytest.raises(AiUnavailable) as failed:
        introduced(*[httpx2.ConnectError("refused")] * 3)
    assert failed.value.reason == "connection"


def test_a_model_without_a_price_is_not_even_looked_up():
    with pytest.raises(AiUnavailable) as failed:
        introduced(models=["claude-opus-99"])
    assert failed.value.reason == "no_price"
