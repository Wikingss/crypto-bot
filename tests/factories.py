"""Rows for tests that read the journal, with every mandatory column filled."""

from datetime import datetime, timedelta
from itertools import count
from typing import Any

from desk.store.db import Database, insert, iso

_ids = count(1)


def intent(
    db: Database, closed: datetime | None = None, *, net: float = 0.0, r: float = 0.0, **more: Any
) -> str:
    """Insert one trade; with `closed` it is finished, otherwise it is open."""
    number = next(_ids)
    opened = more.pop("opened", (closed or datetime.fromisoformat("2027-01-05T15:00:00+00:00")))
    row: dict[str, Any] = {
        "id": f"t{number:06d}",
        "created": iso(opened - timedelta(hours=1)),
        "updated": iso(closed or opened),
        "mode": "DRY_RUN",
        "strategy_id": "noise-abc123",
        "fingerprint": "f" * 16,
        "market": "XAUUSD",
        "symbol": "XAUUSD",
        "side": 1,
        "signal_time": iso(opened - timedelta(hours=1, seconds=number)),
        "state": "OPEN" if closed is None else "CLOSED",
        "volume": 0.01,
        "stop_distance": 10.0,
        "sl": 3590.0,
        "tp": 0.0,
        "hold_until": iso(opened + timedelta(hours=4)),
        "risk_money": 2.5,
        "requested_price": 3600.0,
        "fill_price": 3600.1,
        "fill_volume": 0.01,
        "fill_time": iso(opened - timedelta(hours=1)),
    }
    if closed is not None:
        row |= {
            "close_time": iso(closed),
            "close_price": 3601.0,
            "exit_reason": "TIME",
            "gross": net,
            "costs": 0.0,
            "net": net,
            "r_multiple": r,
        }
    with db.write() as con:
        insert(con, "intents", row | more)
    return str((row | more)["id"])


def equity(db: Database, moment: datetime, value: float, *, mode: str = "DRY_RUN") -> None:
    with db.write() as con:
        insert(
            con,
            "equity",
            {"mode": mode, "ts": iso(moment), "balance": value, "equity": value, "open_risk": 0.0},
        )


def work(db: Database, first: datetime, last: datetime) -> None:
    """The desk notes its account in every minute from the first to the one before the last."""
    with db.write() as con:
        while first < last:
            row = {"mode": "DRY_RUN", "ts": iso(first), "balance": 1000.0, "equity": 1000.0, "open_risk": 0.0}
            insert(con, "equity", row)
            first += timedelta(minutes=1)


def decision(
    db: Database, moment: datetime, *, strategy: str, market: str = "XAUUSD", side: int = 1, ok: bool = True
) -> None:
    """The gate has examined the signal of a bar that ended at this moment."""
    signal = {"strategy": strategy, "market": market, "side": side, "signal_time": iso(moment)}
    db.log("bramka", "gate", {**signal, "ok": ok, "checks": []}, now=moment + timedelta(seconds=2))
