"""What a series of trades does to a small account with real minimum lots."""

from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from desk.lab import accounts
from desk.lab.accounts import TERMS, Case, spec_for
from desk.quant.bars import to_micros
from desk.risk import RiskLimits

LIMITS = RiskLimits()


def trades(*rows: dict) -> pl.DataFrame:
    base = {
        "trial": "t", "symbol": "XAUUSD", "side": 1, "entry": 4000.0, "exit": 4010.0, "stop": 10.0,
        "r": 1.0, "cost_r": 0.05, "reason": "TIME",
    }  # fmt: skip
    full = []
    for row in rows:
        start = row.pop("at")
        hours = row.pop("hours", 1)
        r = base | row
        r["entry_time"] = to_micros(start)
        r["exit_time"] = to_micros(start + timedelta(hours=hours))
        r["day"] = start.date().toordinal()
        full.append(r)
    return pl.DataFrame(full).sort("entry_time")


def months(frame: pl.DataFrame, setup: Case) -> list[accounts.Month]:
    first, last = (date.fromordinal(frame["day"][i]) for i in (0, -1))
    return accounts.months(frame, setup, first, last)


def at(day: int, hour: int = 12, month: int = 3) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def case(balance: float, gold: str) -> Case:
    return Case(balance, gold, LIMITS)


def test_profit_is_the_result_in_r_times_the_money_risked():
    # 0.25 % of 10 000 is 25; ten dollars of stop on 0.02 lot of 100 oz risk 20
    [month] = months(trades({"at": at(2), "r": 1.5}), case(10_000, "1 oz"))
    assert month.start == date(2026, 3, 1)
    assert month.result == pytest.approx(30.0)
    assert (month.offered, month.taken) == (1, 1)


def test_a_small_account_cannot_afford_the_usual_gold_contract():
    one = trades({"at": at(2)})
    assert months(one, case(1000, "1 oz"))[0].taken == 0
    [micro] = months(one, case(1000, "0.01 oz"))
    assert micro.taken == 1
    assert micro.result == pytest.approx(2.5)


def test_every_month_starts_with_a_fresh_account():
    three = trades({"at": at(2), "r": -1.0}, {"at": at(3), "r": -1.0}, {"at": at(1, month=4), "r": 1.0})
    march, april = months(three, case(10_000, "0.01 oz"))
    assert march.result == pytest.approx(-25.0 - 24.9375, abs=0.05)
    assert april.result == pytest.approx(25.0)


def test_the_summary_tells_the_average_month_from_the_typical_one():
    setup = case(10_000, "0.01 oz")
    rows = [{"at": at(2, month=m), "r": r} for m, r in ((1, 6.0), (2, 0.0), (3, -1.0), (4, -1.0), (5, 1.0))]
    found = accounts.summary(months(trades(*rows), setup), setup)
    assert found.month_mean == pytest.approx(25.0 * 5 / 5 / 10_000)
    assert found.month_median == pytest.approx(0.0)
    assert found.losing_months == pytest.approx(0.4)


def test_signals_of_one_minute_come_in_any_order_but_gold_is_always_first():
    """That is how the desk ranks them; how the scanner sorted the rest in past years is not known."""
    names = ("GRXEUR", "NSXUSD", "SPXUSD", "XAUUSD")
    rows = [
        {"at": at(2, hour), "symbol": name, "r": hour + place / 10}
        for hour in (12, 13)
        for place, name in enumerate(names)
    ]
    frame = trades(*rows)
    found = [order.to_dicts() for order in accounts.orders(frame)]
    assert len(found) == accounts.ORDERS
    for order in found:
        assert sorted(order, key=lambda t: (t["entry_time"], t["symbol"])) == frame.to_dicts()
        assert [t["entry_time"] for t in order] == sorted(t["entry_time"] for t in order)
        assert order[0]["symbol"] == order[4]["symbol"] == "XAUUSD"
    assert {order[1]["symbol"] for order in found} == set(names[:3])
    assert [order.to_dicts() for order in accounts.orders(frame)] == found


def test_an_account_does_not_live_on_a_lucky_order_of_its_signals():
    """Two indices call for the same bet in the same minute, and always the first by name wins."""
    rows = [
        {"at": at(2, month=m), "symbol": s, "entry": 6000.0, "stop": 25.0, "r": r}
        for m in (3, 4)
        for s, r in (("NSXUSD", 1.0), ("SPXUSD", -1.0))
    ]
    setup, frame = case(1000, "0.01 oz"), trades(*rows)
    found = accounts.outlook(frame["day"].to_numpy(), frame, setup)
    assert (found.months, found.traded, found.period) == (2, 0.5, "2026-03 do 2026-04")
    own = [accounts.summary(months(order, setup), setup) for order in accounts.orders(frame)]
    assert {o.losing_months for o in own} == {0.0, 0.5, 1.0}
    for name in ("month_p05", "month_median", "month_p95", "month_mean", "losing_months", "max_drawdown"):
        assert getattr(found, name) == pytest.approx(sum(getattr(o, name) for o in own) / accounts.ORDERS)
    assert abs(found.month_mean) < 0.0025 / 2


def test_months_without_trades_are_part_of_the_picture():
    found = months(trades({"at": at(2)}, {"at": at(4, month=5)}), case(10_000, "1 oz"))
    assert [m.start.month for m in found] == [3, 4, 5]
    assert found[1].result == 0.0


def test_a_period_without_any_trade_gives_empty_months():
    none = trades({"at": at(2)}).clear()
    found = accounts.months(none, case(1000, "1 oz"), date(2026, 1, 5), date(2026, 3, 20))
    assert [(m.start.month, m.result, m.offered) for m in found] == [(1, 0.0, 0), (2, 0.0, 0), (3, 0.0, 0)]


def test_the_same_limits_apply_as_in_live_trading():
    # the second is the same bet as the open first one; the third comes when the first is closed
    rows = trades(
        {"at": at(2, 10), "hours": 2},
        {"at": at(2, 11), "symbol": "XAGUSD", "entry": 50.0, "stop": 0.1},
        {"at": at(2, 13)},
    )
    [month] = months(rows, case(10_000, "0.01 oz"))
    assert (month.offered, month.taken) == (3, 2)


def test_after_the_drawdown_limit_nothing_is_opened_until_the_month_ends():
    rows = [{"at": at(d, h), "r": -1.0} for d in range(2, 28) for h in (9, 12, 15) if at(d).weekday() < 5]
    [month] = months(trades(*rows), case(10_000, "0.01 oz"))
    assert month.halted
    assert -0.05 <= month.result / 10_000 <= -0.045
    assert month.drawdown == pytest.approx(-month.result)
    assert month.taken < month.offered


def test_a_losing_day_ends_at_the_daily_limit():
    rows = [{"at": at(2, h), "r": -1.0} for h in range(1, 12)]
    [month] = months(trades(*rows), case(10_000, "0.01 oz"))
    assert -0.0101 <= month.result / 10_000 <= -0.0075


@pytest.mark.parametrize(
    ("symbol", "price", "stop", "expected"),
    [
        ("EURUSD", 1.10, 0.0020, 200.0),  # 100 000 euro
        ("USDJPY", 150.0, 0.30, 200.0),  # 30 000 yen
        ("USDCAD", 1.40, 0.0028, 200.0),
        ("SPXUSD", 6900.0, 30.0, 30.0),  # one dollar a point
    ],
)
def test_contract_terms_turn_a_stop_into_dollars(symbol, price, stop, expected):
    assert spec_for(symbol, price, "1 oz").loss_per_lot(stop) == pytest.approx(expected)


def test_yen_crosses_use_the_dollar_yen_rate():
    assert spec_for("EURJPY", 165.0, "1 oz", yen=150.0).loss_per_lot(0.30) == pytest.approx(200.0)


def test_every_listed_gold_contract_is_an_amount_of_metal():
    ounces = {name: t.contract_size * t.volume_min for name, t in TERMS.items()}
    assert ounces == pytest.approx({"1 oz": 1.0, "0.1 oz": 0.1, "0.01 oz": 0.01})
