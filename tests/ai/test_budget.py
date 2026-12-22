"""The spending limit must hold whatever happens: lost answers, power cuts, two processes at once."""

import threading
from datetime import UTC, datetime, timedelta

import pytest

from desk.ai.budget import STAND_INS, Budget, BudgetExceeded, Usage, estimate_tokens, usd, worst_case
from desk.config import OPUS, AiSettings
from desk.store.db import Database
from tests.ai.doubles import NOW, ManualClock

SONNET, HAIKU = "claude-sonnet-5-6", "claude-haiku-5-5"
MILLION = 1_000_000


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "desk.db") as database:
        yield database


@pytest.fixture
def clock():
    return ManualClock()


@pytest.fixture
def budget(db, clock):
    return Budget(db, AiSettings(daily_usd=0.5, monthly_usd=1.2), clock)


def row(db, call_id):
    return dict(db.one("SELECT * FROM ai_calls WHERE id = ?", (call_id,)))


# -- prices --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "prompt", "expected"),
    [
        (OPUS, MILLION, (4.0, 20.0, 0.20)),
        (SONNET, MILLION, (2.0, 10.0, 0.10)),
        (HAIKU, 100_000, (0.10, 0.50, 0.01)),
        (HAIKU, 100_001, (0.50, 2.50, 0.05)),
    ],
)
def test_prices_per_million_tokens(model, prompt, expected):
    price_in, price_out, price_cached = expected
    assert usd([Usage(model, input=prompt)]) == pytest.approx(prompt / MILLION * price_in)
    assert usd([Usage(model, input=prompt, output=MILLION)]) == pytest.approx(
        prompt / MILLION * price_in + price_out
    )
    assert usd([Usage(model, input=0, cache_read=prompt)]) == pytest.approx(prompt / MILLION * price_cached)


def test_writing_to_the_cache_costs_a_quarter_more_than_reading_the_text_for_the_first_time():
    assert usd([Usage(OPUS, cache_write=MILLION)]) == pytest.approx(5.0)


def test_every_attempt_is_paid_at_the_price_of_its_own_model():
    refused, answered = Usage(OPUS, 1000, 100), Usage("claude-opus-5", 1000, 200)
    assert usd([refused, answered]) == pytest.approx((4000 + 2000 + 5000 + 5000) / MILLION)


def test_a_model_without_a_price_has_no_cost_rather_than_a_cost_of_zero():
    assert usd([Usage(OPUS, 10, 10), Usage("claude-unknown-9", 10, 10)]) is None
    assert worst_case("claude-unknown-9", 10, 10) is None


def test_the_worst_case_includes_a_second_attempt_by_the_dearest_model_that_may_step_in():
    own, second = (4000 + 20_000) / MILLION, (5000 + 25_000) / MILLION
    assert worst_case(OPUS, 1000, 1000) == pytest.approx(own + second)
    assert worst_case(HAIKU, 1000, 1000) == pytest.approx((100 + 500) / MILLION)  # nobody steps in
    for model, others in STAND_INS.items():
        assert usd([Usage(m, 1, 1) for m in (model, *others)]) is not None


def test_the_estimate_of_tokens_is_on_the_safe_side():
    words = "the committee decided to keep the target range for the federal funds rate "
    assert estimate_tokens(words) >= len(words) / 2.5
    # a figure takes a token for every one to three digits, so four characters per token would be too few
    assert estimate_tokens("3612.45,") == 8
    assert estimate_tokens("żółć") == len("żółć".encode())
    assert estimate_tokens("") == 0


# -- booking -------------------------------------------------------------------------------------


def test_a_reservation_counts_in_full_until_the_call_is_settled(db, budget):
    call = budget.reserve("researcher", OPUS, 0.3, "abc")
    assert budget.spent_today() == budget.spent_month() == pytest.approx(0.3)
    assert row(db, call) | {"id": 1} == {
        "id": 1,
        "ts": "2027-01-05T12:00:00.000+00:00",
        "role": "researcher",
        "model": OPUS,
        "status": "reserved",
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reserved_usd": 0.3,
        "cost_usd": None,
        "request_hash": "abc",
        "error": "",
    }


def test_settling_books_the_true_cost_and_the_model_that_answered(db, budget):
    call = budget.reserve("researcher", OPUS, 0.3, "abc")
    cost = budget.settle(call, [Usage(OPUS, 1000, 0, 5, 6), Usage("claude-opus-5-5", 2000, 300)], "ok")
    assert cost == budget.spent_today() == pytest.approx((4000 + 1 + 30 + 8000 + 6000) / MILLION)
    after = row(db, call)
    assert (after["status"], after["model"], after["reserved_usd"]) == ("ok", "claude-opus-5-5", 0.3)
    tokens = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    assert [after[name] for name in tokens] == [3000, 300, 5, 6]


def test_a_call_that_cost_more_than_was_reserved_counts_at_its_true_cost(budget):
    call = budget.reserve("auditor", OPUS, 0.1, "abc")
    assert budget.settle(call, [Usage(OPUS, 150_000)], "ok") == pytest.approx(0.6)
    with pytest.raises(BudgetExceeded, match=r"dzienny.*zostalo 0\.000 z 0\.500 USD"):
        budget.reserve("auditor", OPUS, 0.01, "abc")


def test_a_call_that_used_nothing_gives_the_money_back(db, budget):
    call = budget.reserve("auditor", OPUS, 0.3, "abc")
    assert budget.settle(call, [], "overloaded", "HTTP 529") == 0
    assert budget.spent_today() == 0
    assert (row(db, call)["model"], row(db, call)["error"]) == (OPUS, "HTTP 529")


@pytest.mark.parametrize("usage", [None, [Usage("claude-unknown-9", 1, 1)]])
def test_a_call_of_unknown_cost_stays_booked_at_its_worst_case(db, budget, usage):
    call = budget.reserve("auditor", OPUS, 0.3, "abc")
    assert budget.settle(call, usage, "timeout") == 0.3
    assert budget.spent_today() == 0.3
    assert (row(db, call)["status"], row(db, call)["cost_usd"]) == ("timeout", None)


def test_a_reservation_survives_a_power_cut(tmp_path, clock):
    path, settings = tmp_path / "desk.db", AiSettings(daily_usd=0.5)
    with Database(path) as before:
        Budget(before, settings, clock).reserve("researcher", OPUS, 0.4, "abc")
    with Database(path) as after:
        budget = Budget(after, settings, clock)
        assert budget.spent_today() == 0.4
        with pytest.raises(BudgetExceeded):
            budget.reserve("researcher", OPUS, 0.2, "abc")


def test_a_call_is_settled_once(budget):
    call = budget.reserve("auditor", OPUS, 0.3, "abc")
    budget.settle(call, [], "overloaded")
    with pytest.raises(ValueError, match="rozliczone"):
        budget.settle(call, [Usage(OPUS, 1, 1)], "ok")
    with pytest.raises(ValueError, match="rozliczone"):
        budget.settle(999, [], "ok")


# -- limits --------------------------------------------------------------------------------------


def test_a_call_that_could_break_the_daily_limit_is_refused_and_leaves_no_trace(db, budget):
    budget.reserve("researcher", OPUS, 0.3, "abc")
    with pytest.raises(BudgetExceeded, match=r"dzienny.*0\.200 z 0\.500 USD.*0\.210 USD"):
        budget.reserve("auditor", OPUS, 0.21, "abc")
    assert db.one("SELECT COUNT(*) AS n FROM ai_calls")["n"] == 1
    budget.reserve("auditor", OPUS, 0.2, "abc")  # exactly what is left


def test_the_monthly_limit_holds_across_days(budget, clock):
    for _ in range(3):
        budget.reserve("researcher", OPUS, 0.4, "abc")
        clock.time += timedelta(days=1)
    with pytest.raises(BudgetExceeded, match=r"miesieczny.*0\.000 z 1\.200 USD"):
        budget.reserve("researcher", OPUS, 0.1, "abc")
    assert budget.spent_today() == 0
    assert budget.spent_month() == pytest.approx(1.2)


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), -1.0])
def test_an_amount_that_makes_no_sense_is_refused(budget, amount):
    with pytest.raises(BudgetExceeded):
        budget.reserve("researcher", OPUS, amount, "abc")


def test_a_day_and_a_month_begin_at_midnight_utc(budget, clock):
    clock.time = datetime(2027, 1, 31, 23, 59, 59, 999_000, tzinfo=UTC)
    budget.reserve("researcher", OPUS, 0.3, "abc")
    assert (budget.spent_today(), budget.spent_month()) == (0.3, 0.3)
    clock.time = datetime(2027, 2, 1, tzinfo=UTC)
    assert (budget.spent_today(), budget.spent_month()) == (0, 0)


def test_spending_booked_by_a_clock_that_ran_ahead_still_counts(budget, clock):
    clock.time = NOW + timedelta(days=40)
    budget.reserve("researcher", OPUS, 0.4, "abc")
    clock.time = NOW
    assert budget.spent_today() == 0.4


def test_a_limit_of_zero_allows_nothing(db, clock):
    with pytest.raises(BudgetExceeded):
        Budget(db, AiSettings(daily_usd=0), clock).reserve("researcher", OPUS, 0.01, "abc")


def test_the_last_money_is_given_out_once_even_when_many_ask_at_the_same_moment(tmp_path, clock):
    path, settings = tmp_path / "desk.db", AiSettings(daily_usd=0.5)
    Database(path).close()
    start, granted, refused = threading.Barrier(6), [], []

    def ask():
        with Database(path) as own_connection:
            budget = Budget(own_connection, settings, clock)
            start.wait()
            try:
                granted.append(budget.reserve("researcher", OPUS, 0.2, "abc"))
            except BudgetExceeded:
                refused.append(1)

    threads = [threading.Thread(target=ask) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (len(granted), len(refused)) == (2, 4)


def test_it_says_which_limit_is_used_up(db, clock):
    budget = Budget(db, AiSettings(daily_usd=0.5, monthly_usd=0.6), clock)
    assert budget.used_up() == ""
    budget.reserve("researcher", OPUS, 0.5, "abc")
    assert budget.used_up() == "dzienny limit wydatkow na AI jest wyczerpany (0.50 z 0.50 USD)"
    clock.time += timedelta(days=1)
    assert budget.used_up() == ""
    budget.reserve("researcher", OPUS, 0.1, "abc")
    assert budget.used_up() == "miesieczny limit wydatkow na AI jest wyczerpany (0.60 z 0.60 USD)"
