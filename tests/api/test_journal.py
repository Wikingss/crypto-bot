"""Decisions and alerts: read from the journal, which also holds records of older versions of the program."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from desk import switches
from desk.api.app import create_app
from desk.context import Context, open_context
from desk.domain import Mode
from desk.reports import describe
from desk.store.db import iso
from tests.api.conftest import HOME, NOW, StoppedClock
from tests.factories import intent

CHECKS = [
    {"name": "kill", "ok": True, "detail": "wylacznik awaryjny nie jest wcisniety"},
    {"name": "spread", "ok": False, "detail": "spread 0.9, dozwolony 0.6"},
]
SHOWN = [CHECKS[0] | {"label": "Wyłącznik awaryjny"}, CHECKS[1] | {"label": "Spread"}]


def gate(ctx: Context, *, ok: bool = False, name: str = "t1", **more: Any) -> int:
    payload = {
        "intent": name, "strategy": "noise-abc123", "market": "XAUUSD", "symbol": "GOLD.pro", "side": -1,
        "signal_time": "2027-01-05T14:45:00.000+00:00", "ok": ok, "volume": 0.01, "risk": 2.4,
        "checks": CHECKS,
    }  # fmt: skip
    return ctx.db.log("trader", "gate", payload | more, now=NOW, ref=name)


def order(ctx: Context, name: str, action: str = "open", outcome: str = "FILLED", **more: Any) -> int:
    payload = {
        "action": action, "intent": name, "outcome": outcome, "code": 10009, "message": "Request executed",
        "price": 3600.2, "volume": 0.01,
    }  # fmt: skip
    return ctx.db.log("trader", "order", payload | more, now=NOW + timedelta(seconds=1), ref=name)


def raw(ctx: Context, kind: str, payload: str, ref: str = "") -> int:
    """An entry that this program would never write."""
    row = {
        "ts": iso(NOW), "actor": "x", "kind": kind, "severity": "warning", "ref": ref, "payload": payload,
        "prev_hash": "", "hash": f"{kind} {payload}",
    }  # fmt: skip
    return ctx.db.insert("events", row)


def ids(client: TestClient, query: str = "") -> list[int]:
    return [d["id"] for d in client.get(f"/api/decisions{query}").json()["rows"]]


#: Texts in place of a payload: none of them is a JSON object that a browser could read.
DAMAGED = (
    "", '{"ok": false', "[1, 2]", '"tekst"', "5", "null", '{"x": ' + "9" * 5000 + "}",
    '{"x": ' + "[" * 400 + "]" * 400 + "}", '{"x": ' + '{"x": ' * 1200 + "1" + "}" * 1200 + "}",
)  # fmt: skip


# -- decisions -----------------------------------------------------------------------------------


def test_a_refusal_shows_every_check_that_was_made(ctx: Context, client: TestClient):
    number = gate(ctx)
    assert client.get("/api/decisions").json()["rows"] == [
        {
            "id": number, "time": "2027-01-05T15:00:00Z", "mode": "DRY_RUN", "ok": False, "intent_id": "t1",
            "strategy_id": "noise-abc123", "market": "XAUUSD", "symbol": "GOLD.pro", "side": -1,
            "signal_time": "2027-01-05T14:45:00Z", "volume": 0.01, "risk": 2.4, "checks": SHOWN,
            "state": None, "orders": [],
        }
    ]  # fmt: skip


def test_an_accepted_signal_shows_what_became_of_it(ctx: Context, client: TestClient):
    name = intent(ctx.db, NOW)
    gate(ctx, ok=True, name=name)
    gate(ctx, ok=True, name="t-other")
    order(ctx, name)
    order(ctx, "t-other", outcome="UNKNOWN", code=0, price=0.0, volume=0.0, message="brak odpowiedzi")
    order(ctx, name, action="close")
    other, mine = client.get("/api/decisions").json()["rows"]
    assert (mine["intent_id"], mine["state"]) == (name, "CLOSED")
    assert [(o["action"], o["outcome"]) for o in mine["orders"]] == [("open", "FILLED"), ("close", "FILLED")]
    assert mine["orders"][0] == {
        "time": "2027-01-05T15:00:01Z", "action": "open", "outcome": "FILLED", "code": 10009,
        "message": "Request executed", "price": 3600.2, "volume": 0.01,
    }  # fmt: skip
    # a price of zero means that the broker named none
    assert (other["state"], other["orders"][0]["price"], other["orders"][0]["volume"]) == (None, None, None)


def test_decisions_can_be_filtered_and_paged(ctx: Context, client: TestClient):
    numbers = [gate(ctx, ok=i % 3 == 0, name=f"t{i}") for i in range(9)][::-1]
    ctx.db.log("trader", "signal", {"ok": True}, now=NOW)
    assert ids(client) == numbers
    accepted = [n for i, n in enumerate(numbers) if (8 - i) % 3 == 0]
    assert ids(client, "?only=accepted") == accepted
    assert ids(client, "?only=refused") == [n for n in numbers if n not in accepted]

    first = client.get("/api/decisions?only=refused&limit=4").json()
    second = client.get(f"/api/decisions?only=refused&limit=4&before={first['next']}").json()
    assert [d["id"] for d in first["rows"] + second["rows"]] == [n for n in numbers if n not in accepted]
    assert second["next"] is None


def test_the_last_page_says_that_it_is_the_last(ctx: Context, client: TestClient):
    for i in range(4):
        gate(ctx, name=f"t{i}")
    assert client.get("/api/decisions?limit=4").json()["next"] is None
    assert client.get("/api/decisions?limit=3").json()["next"] is not None


def test_a_decision_keeps_the_mode_in_which_it_was_made(ctx: Context, client: TestClient):
    simulated = gate(ctx, name="a")
    switches.set_mode(ctx.db, Mode.DEMO, actor="cli", now=NOW, reason="start")
    demo = gate(ctx, name="b")
    switches.set_mode(ctx.db, Mode.DRY_RUN, actor="cli", now=NOW, reason="stop")
    again = gate(ctx, name="c")
    modes = {d["id"]: d["mode"] for d in client.get("/api/decisions").json()["rows"]}
    assert modes == {simulated: "DRY_RUN", demo: "DEMO", again: "DRY_RUN"}


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"checks": None, "ok": None},
        {"checks": "wszystko dobrze", "ok": "tak"},
        {"checks": [1, None, {}, {"name": 5, "ok": "nie", "detail": 7}]},
        {"side": 0, "signal_time": "wczoraj", "intent": 7, "strategy": ["x"]},
        {"side": "LONG", "signal_time": 1767625200, "volume": "duzo", "risk": True},
        {"side": 1.5, "signal_time": "2027-01-05T14:45:00", "volume": float("nan"), "risk": float("inf")},
        {"intent": "t" * 300, "market": {"name": "XAUUSD"}, "risk": 10**400, "new_field": [1, 2]},
    ],
)
def test_a_record_of_an_unknown_form_does_not_break_the_page(
    ctx: Context, client: TestClient, payload: dict[str, Any]
):
    good = gate(ctx, ok=True, name="good")
    odd = ctx.db.log("trader", "gate", payload, now=NOW)
    ctx.db.log("trader", "order", payload, now=NOW)
    rows = client.get("/api/decisions").json()["rows"]
    assert [d["id"] for d in rows] == [odd, good]
    row = rows[0]
    assert row["ok"] is None
    for name in ("side", "signal_time", "volume", "risk", "market", "strategy_id"):
        assert row[name] is None
    # an unknown verdict is neither a yes nor a no
    assert ids(client, "?only=accepted") == [good]
    assert ids(client, "?only=refused") == []


def test_checks_of_an_unknown_form_are_kept_as_far_as_they_can_be_read(ctx: Context, client: TestClient):
    checks = [
        1,
        {"name": "moon_phase"},
        {"ok": False, "detail": "x"},
        {"name": "kill", "ok": True, "detail": None},
    ]
    gate(ctx, checks=checks)
    assert client.get("/api/decisions").json()["rows"][0]["checks"] == [
        {"name": "moon_phase", "label": "moon_phase", "ok": None, "detail": ""},
        {"name": "", "label": "", "ok": False, "detail": "x"},
        {"name": "kill", "label": "Wyłącznik awaryjny", "ok": True, "detail": ""},
    ]


def test_a_number_that_is_not_finite_does_not_hide_a_decision_from_the_filter(
    ctx: Context, client: TestClient
):
    number = gate(ctx, ok=True, risk=float("nan"))
    assert ids(client, "?only=accepted") == [number]


@pytest.mark.parametrize("payload", DAMAGED, ids=range(len(DAMAGED)))
def test_a_damaged_entry_hides_neither_the_other_decisions_nor_those_of_a_filter(
    ctx: Context, client: TestClient, payload: str
):
    refused, accepted = gate(ctx, name="a"), gate(ctx, name="b", ok=True)
    order(ctx, "b")
    damaged = raw(ctx, "gate", payload)
    raw(ctx, "order", payload)
    rows = client.get("/api/decisions").json()["rows"]
    assert [d["id"] for d in rows] == [damaged, accepted, refused]
    assert (rows[0]["ok"], rows[0]["checks"], len(rows[1]["orders"])) == (None, [], 1)
    assert ids(client, "?only=refused") == [refused]
    assert ids(client, "?only=accepted") == [accepted]


def test_half_a_character_does_not_break_the_page(ctx: Context, client: TestClient):
    # JSON can write down half of an emoji, UTF-8 cannot
    half = '"abc\\ud83d"'
    raw(
        ctx,
        "gate",
        f'{{"intent": {half}, "market": {half}, "checks": [{{"name": {half}, "detail": {half}}}]}}',
    )
    raw(ctx, "error", f'{{"message": {half}, {half}: [{half}]}}')
    raw(ctx, "ai", f'{{"message": {half}}}', ref="auditor")
    (decision,) = client.get("/api/decisions").json()["rows"]
    assert decision["market"].startswith("abc")
    assert client.get("/api/alerts").json()["rows"][1]["text"].startswith("abc")
    assert client.get("/api/ai").json()["runs"][0]["text"].startswith("abc")


def test_pages_of_decisions_stay_whole_while_new_ones_arrive(ctx: Context, client: TestClient):
    known = [gate(ctx, name=f"t{i}") for i in range(10)][::-1]
    seen, before = [], ""
    while before is not None:
        page = client.get(f"/api/decisions?limit=3{before}").json()
        seen += [d["id"] for d in page["rows"]]
        gate(ctx, name=f"later-{len(seen)}")
        before = page["next"] and f"&before={page['next']}"
    assert seen == known


# -- alerts --------------------------------------------------------------------------------------


def test_alerts_are_warnings_and_worse_newest_first(ctx: Context, client: TestClient):
    log = ctx.db.log
    log("trader", "signal", {"message": "nic"}, now=NOW)
    first = log(
        "collector", "instrument", {"message": "zmiana kontraktu"}, now=NOW, severity="critical", ref="GOLD"
    )
    log("trader", "error", {"message": "x"}, now=NOW, severity="debug")
    second = log("trader", "reconcile", {"message": "obca pozycja", "ticket": 5}, now=NOW, severity="warning")
    data = client.get("/api/alerts").json()
    assert data["rows"] == [
        {
            "id": second, "time": "2027-01-05T15:00:00Z", "severity": "warning", "kind": "reconcile",
            "actor": "trader", "ref": "", "text": "obca pozycja",
            "payload": {"message": "obca pozycja", "ticket": 5},
        },
        {
            "id": first, "time": "2027-01-05T15:00:00Z", "severity": "critical", "kind": "instrument",
            "actor": "collector", "ref": "GOLD", "text": "zmiana kontraktu",
            "payload": {"message": "zmiana kontraktu"},
        },
    ]  # fmt: skip
    assert data["next"] is None


def test_alerts_mask_the_number_of_any_account(ctx: Context, client: TestClient):
    # the terminal can be logged in to another account than the one in the settings
    said = "w terminalu jest rachunek 5019967"
    ctx.db.log("trader", "error", {"message": said, "steps": [said]}, now=NOW, severity="critical")
    (row,) = client.get("/api/alerts").json()["rows"]
    assert row["text"] == row["payload"]["message"] == "w terminalu jest rachunek ***67"
    assert row["payload"]["steps"] == ["w terminalu jest rachunek ***67"]


def test_alerts_can_be_paged(ctx: Context, client: TestClient):
    numbers = [ctx.db.log("a", "error", {"i": i}, now=NOW, severity="warning") for i in range(5)][::-1]
    first = client.get("/api/alerts?limit=3").json()
    second = client.get(f"/api/alerts?limit=3&before={first['next']}").json()
    assert [a["id"] for a in first["rows"]] == numbers[:3]
    assert [a["id"] for a in second["rows"]] == numbers[3:]
    assert second["next"] is None


def test_pages_of_alerts_stay_whole_while_new_ones_arrive(ctx: Context, client: TestClient):
    def warn() -> int:
        return ctx.db.log("a", "error", {"message": "x"}, now=NOW, severity="warning")

    known = [warn() for _ in range(10)][::-1]
    seen, before = [], ""
    while before is not None:
        page = client.get(f"/api/alerts?limit=3{before}").json()
        seen += [a["id"] for a in page["rows"]]
        warn()
        before = page["next"] and f"&before={page['next']}"
    assert seen == known


@pytest.mark.parametrize("payload", DAMAGED, ids=range(len(DAMAGED)))
def test_a_damaged_entry_does_not_take_the_other_alerts_away(ctx: Context, client: TestClient, payload: str):
    # the journal is never cleaned up, so such an entry would block the page for good
    good = ctx.db.log("trader", "error", {"message": "wazne"}, now=NOW, severity="critical")
    damaged = raw(ctx, "error", payload)
    rows = client.get("/api/alerts").json()["rows"]
    assert [(a["id"], a["text"]) for a in rows] == [(damaged, "error"), (good, "wazne")]


def test_an_alert_reads_as_it_does_on_the_phone(ctx: Context, client: TestClient):
    switches.kill(ctx.db, ctx.state_dir, actor="cli", now=NOW, reason="spread oszalal")
    ctx.db.log("ryzyko", "risk", {"halted": "obsuniecie 51.00"}, now=NOW, severity="critical")
    ctx.db.log("trader", "error", {}, now=NOW, severity="critical")
    texts = [a["text"] for a in client.get("/api/alerts").json()["rows"]]
    assert texts == [describe(e) for e in ctx.db.events()]
    assert texts == ["error", "halted: obsuniecie 51.00", "kill on: spread oszalal"]


def test_a_secret_that_got_into_the_journal_does_not_get_out(
    tmp_path: Path, clock: StoppedClock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-tajne")
    monkeypatch.setenv("DESK_ALERT_URL", "https://ntfy.example/tajne")
    config = tmp_path / "config" / "desk.toml"
    config.parent.mkdir()
    config.write_text("[broker]\nlogin = 10012345\n", encoding="utf-8")
    with open_context(config, clock=clock) as ctx:
        payload = {
            "message": "odmowa dla sk-ant-tajne",
            "deep": [{"url": "https://ntfy.example/tajne?x=1"}, "konto 10012345"],
            "ticket": 123456789,
        }
        ctx.db.log("agents", "error", payload, now=NOW, severity="warning")
        answer = TestClient(create_app(ctx), base_url=HOME).get("/api/alerts")
    assert "tajne" not in answer.text
    assert "1001234" not in answer.text
    # the number of a position is no secret: the owner needs it to find the position in MetaTrader
    assert answer.json()["rows"][0]["payload"]["ticket"] == 123456789


def test_numbers_that_json_does_not_know_do_not_break_the_alerts(ctx: Context, client: TestClient):
    payload = {"message": "x", "price": float("nan"), "deep": {"a": [float("inf"), 1]}}
    ctx.db.log("trader", "error", payload, now=NOW, severity="critical")
    answer = client.get("/api/alerts")
    assert json.loads(answer.text, parse_constant=pytest.fail)["rows"][0]["payload"] == {
        "message": "x", "price": None, "deep": {"a": [None, 1]},
    }  # fmt: skip
