"""One question to a language model: booked before, checked and paid for afterwards.

The only way to a model. It has no tools, no memory and no authority: a role gets data that fit its
schema, or `AiUnavailable` with one of `REASONS`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, NoReturn, Protocol

import anthropic
import httpx
import httpx2
from anthropic.types import ModelInfo
from pydantic import BaseModel, Field, ValidationError

from desk.ai.budget import PRICES, STAND_INS, Budget, BudgetExceeded, Usage, estimate_tokens, worst_case
from desk.config import Settings
from desk.store.db import Database, dumps

Effort = Literal["low", "medium", "high"]

#: Everything that is expected to go wrong: a stable code, also the status in `ai_calls`, and its meaning.
REASONS = {
    "budget": "wywolanie nie miesci sie w limicie wydatkow",
    "no_price": "program nie zna ceny modelu, wiec go nie uzywa",
    "refusal": "model odmowil odpowiedzi",
    "max_tokens": "odpowiedz modelu zostala ucieta",
    "schema_enforcement_failed": "model nie utrzymal wymaganego formatu odpowiedzi",
    "unfinished": "model nie dokonczyl odpowiedzi",
    "invalid_answer": "odpowiedz modelu jest nieczytelna",
    "timeout": "model nie odpowiedzial na czas",
    "connection": "brak polaczenia z dostawca modelu",
    "auth": "dostawca modelu nie przyjal klucza ANTHROPIC_API_KEY albo klucz nie daje dostepu do modelu",
    "billing": "konto u dostawcy modelu jest wstrzymane albo wymaga doplaty",
    "spend_limit": "limit wydatkow ustawiony u dostawcy modelu jest wyczerpany",
    "rate_limit": "dostawca modelu odrzucil zapytanie: za duzo naraz",
    "overloaded": "dostawca modelu jest przeciazony",
    "server": "blad po stronie dostawcy modelu",
    "request": "dostawca modelu nie przyjal zapytania",
    "sources": "nie udalo sie odczytac zadnego zrodla wiadomosci",
    "lab_report": "raport z badan strategii jest uszkodzony albo z innej wersji programu",
}
#: These pass by themselves, so the same question may well be answered a little later.
PASSING = frozenset({"timeout", "connection", "rate_limit", "overloaded", "server", "sources"})

_ADDRESS = "https://api.anthropic.com"
_TIMEOUT = anthropic.Timeout(120, connect=10)
_SHORT = anthropic.Timeout(20, connect=10)
_FALLBACK_BETA: Literal["server-side-fallback-2026-07-01"] = "server-side-fallback-2026-07-01"
#: The service adds instructions of its own about the format of the answer.
_ADDED_TOKENS = 1000
#: Longest pause between two attempts, in seconds. The SDK itself would wait for weeks if told to.
_MAX_WAIT = 30.0
_BY_STATUS = {
    401: "auth",
    402: "billing",
    403: "auth",
    408: "timeout",
    429: "rate_limit",
    504: "timeout",
    529: "overloaded",
}


class AiUnavailable(RuntimeError):
    """An expected failure: the role does nothing this time and the desk goes on."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{REASONS[reason]}: {detail}" if detail else REASONS[reason])
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Answer[M: BaseModel]:
    data: M
    model: str
    """The model that answered, which is not always the one that was asked."""
    call_id: int
    cost_usd: float


class Model(Protocol):
    """In a `schema` every object of a list has to end with a short field. After a long text the newer
    models may end the whole list with its first object."""

    def ask[M: BaseModel](
        self,
        role: str,
        system: str,
        content: str,
        schema: type[M],
        *,
        model: str,
        max_tokens: int,
        effort: Effort,
    ) -> Answer[M]: ...


@dataclass(frozen=True, slots=True)
class RoleContext:
    """All that a role may touch. No key, no broker and no market data on purpose."""

    settings: Settings
    db: Database
    http: httpx.Client
    discreet: Callable[[str], str]
    """Takes secrets and account numbers out of the words of others. To be used before such a text is cut:
    of a secret that was cut in two, nobody can tell any more what it is."""


class _Lost(Exception):
    """A request went out and its fate is unknown. Not an error of the SDK, which would repeat it."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


class _Careful(anthropic.Middleware):
    """Keeps the retries of the SDK within what was reserved, and within the patience of the supervisor.

    The reservation covers one attempt. So a request is repeated only when nobody worked on the first
    one: refused connection, too many requests, overload. After a time-out or an internal error the
    first attempt may have to be paid, and the documentation does not say that it need not.
    """

    def __init__(self, alive: Callable[[], None]) -> None:
        self._alive = alive

    def handle(
        self, request: anthropic.APIRequest, call_next: anthropic.CallNext
    ) -> anthropic.APIResponse[Any]:
        self._alive()
        try:
            response = call_next(request)
        except anthropic.APIConnectionError as exc:
            cause = exc.__cause__
            if isinstance(cause, httpx2.ConnectError | httpx2.ConnectTimeout):
                raise
            # only the type of the cause: its text can contain the headers, and with them the key
            reason = "timeout" if isinstance(exc, anthropic.APITimeoutError) else "connection"
            raise _Lost(reason, type(cause).__name__) from None
        headers = response.http_response.headers
        headers.pop("retry-after-ms", None)  # a second way to say the same, which the SDK would prefer
        if response.status_code >= 400 and not _may_repeat(response.status_code, headers.get("retry-after")):
            headers["x-should-retry"] = "false"
        return response


def _may_repeat(status: int, wait: str | None) -> bool:
    if status not in (429, 529):  # only these say that the request was turned away for a moment
        return False
    if wait is None:
        return status == 529  # a rate limit names the pause; a spending limit does not and stays
    try:
        return float(wait) <= _MAX_WAIT
    except ValueError:
        return False


def connect(key: str, alive: Callable[[], None], http_client: httpx2.Client) -> anthropic.Anthropic:
    """`alive` is called before every attempt. The address is fixed, so that no variable of the
    environment can send the key anywhere else."""
    return anthropic.Anthropic(
        api_key=key,
        base_url=_ADDRESS,
        timeout=_TIMEOUT,
        max_retries=2,
        middleware=[_Careful(alive)],
        http_client=http_client,
    )


def strange(key: str) -> bool:
    """Has it signs that no key has? The SDK reports some of these as a lost connection, and a person
    would look in the wrong place."""
    return not (key.isascii() and key.isprintable()) or " " in key


def introduce(client: anthropic.Anthropic, models: Iterable[str]) -> None:
    """Does the key open these models? The question costs nothing. Raises `AiUnavailable`."""
    for model in dict.fromkeys(models):
        if model not in PRICES:
            raise AiUnavailable("no_price", model)
        try:
            found = client.models.retrieve(model, timeout=_SHORT)
        except _Lost as exc:
            raise AiUnavailable(exc.reason, exc.detail) from None
        except anthropic.APIConnectionError as exc:
            raise AiUnavailable("connection", type(exc.__cause__).__name__) from None
        except anthropic.APIStatusError as exc:
            raise AiUnavailable(_reason(exc), _said(exc, client.api_key or "")) from None
        if not isinstance(found, ModelInfo) or found.id != model:
            raise AiUnavailable("invalid_answer", model)
        if found.lifecycle == "retired":
            raise AiUnavailable("request", f"model {model} jest wycofany")


class _Tokens(BaseModel):
    model: str | None = None
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_input_tokens: int | None = Field(None, ge=0)
    cache_creation_input_tokens: int | None = Field(None, ge=0)

    def usage(self, model: str) -> Usage:
        cached = self.cache_read_input_tokens or 0, self.cache_creation_input_tokens or 0
        return Usage(self.model or model, self.input_tokens, self.output_tokens, *cached)


class _AllTokens(_Tokens):
    iterations: list[_Tokens] | None = None
    """One entry per attempt. The totals next to it describe the last attempt only."""


class _Receipt(BaseModel):
    """What must be known of an answer before anything else is done with it: its end and its price."""

    model: str
    stop_reason: str | None
    stop_details: dict[str, Any] | None = None
    content: list[dict[str, Any]]
    usage: _AllTokens

    def attempts(self, asked: str) -> list[Usage]:
        if self.usage.iterations:
            return [i.usage(asked) for i in self.usage.iterations]
        return [self.usage.usage(self.model)]

    def why_unfinished(self) -> tuple[str, str]:
        """Reason and detail for any end other than a complete answer."""
        if self.stop_reason in ("refusal", "max_tokens", "schema_enforcement_failed"):
            return self.stop_reason, str((self.stop_details or {}).get("category") or "")
        return "unfinished", str(self.stop_reason)


def _without(text: str, hide: Iterable[str]) -> str:
    """Only what has to be hidden is replaced. Any other long number may be an amount, or belong to a
    journal entry, and by these numbers the auditor names its proof."""
    for secret in filter(None, hide):
        if secret.isdigit():  # an account: the same digits inside a longer number or a price mean nothing
            text = re.sub(rf"(?<!\d)(?<!\d\.){secret}(?!\d|\.\d)", f"***{secret[-2:]}", text)
        else:
            text = text.replace(secret, "***")
    return text


class ClaudeModel:
    def __init__(self, client: anthropic.Anthropic, budget: Budget, hide: Sequence[str]) -> None:
        """`hide` is what no question may contain, whoever asks it."""
        self._client, self._budget, self._hide = client, budget, hide

    def ask[M: BaseModel](
        self,
        role: str,
        system: str,
        content: str,
        schema: type[M],
        *,
        model: str,
        max_tokens: int,
        effort: Effort,
    ) -> Answer[M]:
        system, content = _without(system, self._hide), _without(content, self._hide)
        shape = dumps(schema.model_json_schema())
        prompt = _ADDED_TOKENS + sum(estimate_tokens(text) for text in (system, content, shape))
        worst = worst_case(model, prompt, max_tokens)
        if worst is None:
            raise AiUnavailable("no_price", model)
        request = dumps([model, max_tokens, effort, system, content, shape])
        try:
            call = self._budget.reserve(role, model, worst, hashlib.sha256(request.encode()).hexdigest())
        except BudgetExceeded as exc:
            raise AiUnavailable("budget", str(exc)) from None

        stand_in = model in STAND_INS
        try:
            # the raw answer, because reading it as `schema` fails before the usage can be booked
            raw = self._client.beta.messages.with_raw_response.parse(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": effort},
                output_format=schema,
                betas=[_FALLBACK_BETA] if stand_in else anthropic.omit,
                fallbacks="default" if stand_in else anthropic.omit,
            )
        except _Lost as exc:
            self._fail(call, None, exc.reason, exc.detail)
        except anthropic.APIConnectionError as exc:
            self._fail(call, [], "connection", type(exc.__cause__).__name__)
        except anthropic.APIStatusError as exc:
            reason = _reason(exc)
            # refused at the door is free, but after these two nobody can tell what was used
            said = _said(exc, self._client.api_key or "")
            self._fail(call, None if reason in ("timeout", "server") else [], reason, said)

        try:
            receipt = _Receipt.model_validate_json(raw.http_response.content)
        except ValidationError:
            self._fail(call, None, "invalid_answer", "nie wiadomo, ile kosztowala")
        paid = receipt.attempts(model)
        if receipt.stop_reason != "end_turn":
            self._fail(call, paid, *receipt.why_unfinished())
        try:
            data = raw.parse().parsed_output
        except ValueError as exc:  # broken JSON, or JSON that does not fit the schema
            self._fail(call, paid, "invalid_answer", type(exc).__name__)
        if data is None:
            self._fail(call, paid, "invalid_answer", "brak tresci")
        return Answer(data, receipt.model, call, self._budget.settle(call, paid, "ok"))

    def _fail(self, call: int, paid: Sequence[Usage] | None, reason: str, detail: str) -> NoReturn:
        self._budget.settle(call, paid, reason, detail)
        raise AiUnavailable(reason, detail) from None


def _reason(exc: anthropic.APIStatusError) -> str:
    code = exc.error_code or ""
    if code.endswith("spend_limit_reached"):
        return "spend_limit"
    if code == "organization_on_hold":
        return "billing"
    if exc.type == "timeout_error":
        return "timeout"
    if exc.type == "overloaded_error":  # also with 503, which otherwise can come from anywhere on the way
        return "overloaded"
    return _BY_STATUS.get(exc.status_code, "server" if exc.status_code >= 500 else "request")


def _said(exc: anthropic.APIStatusError, key: str) -> str:
    """What the service answered, but not its words when they show the key or any four signs of it."""
    head = " ".join(str(part) for part in ("HTTP", exc.status_code, exc.type, exc.request_id) if part)
    text = " ".join(str(exc.api_message or "").split())
    shown = any(key[n : n + 4] in text for n in range(len(key) - 3))
    return head if shown or not text else f"{head}: {text}"[:300]
