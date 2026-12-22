"""Parquet bar store: round trip, month files, honest range queries, content fingerprint."""

import os
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from desk.data.barstore import BarStore
from desk.data.histdata import import_tick_archives, parse_ticks, ticks_to_m1

FEB = b"20240201 100000000,10.0,10.3,0\n20240201 100100000,11.0,11.3,0\n"
MAR = b"20240305 100000000,20.0,20.3,0\n"


def _bars(raw: bytes):
    return ticks_to_m1(parse_ticks(raw)[0])


def test_bars_survive_a_round_trip(tmp_path: Path):
    store = BarStore(tmp_path)
    store.write("histdata", "XAUUSD", _bars(FEB))
    assert store.load("histdata", "XAUUSD").equals(_bars(FEB))


def test_range_is_half_open_and_crosses_month_files(tmp_path: Path):
    store = BarStore(tmp_path)
    store.write("histdata", "XAUUSD", _bars(FEB + MAR))
    got = store.load(
        "histdata",
        "XAUUSD",
        start=datetime(2024, 2, 1, 15, 1, tzinfo=UTC),
        end=datetime(2024, 3, 5, 15, 0, tzinfo=UTC),
    )
    assert got["bo"].to_list() == [11.0]
    assert store.months("histdata", "XAUUSD") == ["2024-02", "2024-03"]


def test_rewriting_a_month_merges_instead_of_losing_older_bars(tmp_path: Path):
    store = BarStore(tmp_path)
    store.write("mt5", "XAUUSD", _bars(b"20240201 100000000,10.0,10.3,0\n"))
    store.write("mt5", "XAUUSD", _bars(b"20240201 100000000,10.5,10.8,0\n20240201 100100000,11.0,11.3,0\n"))
    # the newest version of a minute wins, other minutes stay
    assert store.load("mt5", "XAUUSD")["bo"].to_list() == [10.5, 11.0]


def test_a_month_is_on_the_disk_before_it_takes_the_place_of_the_old_one(tmp_path: Path, monkeypatch):
    # files renamed too early are full of zeros after a power cut, and the collector writes every minute
    steps: list[tuple[str, int]] = []
    flush, replace = os.fsync, os.replace

    def flushed(file: int) -> None:
        steps.append(("fsync", os.fstat(file).st_size))
        flush(file)

    def replaced(new: Path, old: Path) -> None:
        steps.append(("replace", new.stat().st_size))
        replace(new, old)

    monkeypatch.setattr(os, "fsync", flushed)
    monkeypatch.setattr(os, "replace", replaced)
    store = BarStore(tmp_path)
    store.write("mt5", "XAUUSD", _bars(FEB))
    assert [name for name, _ in steps] == ["fsync", "replace"]
    assert steps[0][1] == steps[1][1] > 0
    assert store.load("mt5", "XAUUSD").equals(_bars(FEB))


def test_feeds_are_never_mixed(tmp_path: Path):
    store = BarStore(tmp_path)
    store.write("histdata", "XAUUSD", _bars(FEB))
    assert store.load("mt5", "XAUUSD").is_empty()


def test_fingerprint_changes_when_any_price_changes(tmp_path: Path):
    store = BarStore(tmp_path)
    store.write("histdata", "XAUUSD", _bars(FEB))
    before = store.fingerprint("histdata", "XAUUSD")
    assert before == store.fingerprint("histdata", "XAUUSD")
    store.write("histdata", "XAUUSD", _bars(b"20240201 100000000,10.1,10.3,0\n"))
    assert store.fingerprint("histdata", "XAUUSD") != before


def test_path_escaping_symbols_are_refused(tmp_path: Path):
    with pytest.raises(ValueError, match="nazwa"):
        BarStore(tmp_path).load("histdata", "../etc")


def test_archives_are_imported_with_a_per_file_report(tmp_path: Path):
    src = tmp_path / "zips"
    src.mkdir()
    for month, body in (("202402", FEB), ("202403", MAR)):
        with zipfile.ZipFile(src / f"XAUUSD_T_{month}.zip", "w") as z:
            z.writestr(f"DAT_ASCII_XAUUSD_T_{month}.csv", body)
            z.writestr(f"DAT_ASCII_XAUUSD_T_{month}.txt", b"status report")
    store = BarStore(tmp_path / "bars")
    report = import_tick_archives(sorted(src.glob("*.zip")), store, workers=1)
    assert [(r.symbol, r.bars, r.ticks) for r in report] == [("XAUUSD", 2, 2), ("XAUUSD", 1, 1)]
    assert store.load("histdata", "XAUUSD").height == 3


def test_a_broken_archive_is_reported_and_does_not_stop_the_import(tmp_path: Path):
    bad = tmp_path / "XAUUSD_T_202401.zip"
    bad.write_bytes(b"not a zip")
    good = tmp_path / "XAUUSD_T_202402.zip"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("DAT_ASCII_XAUUSD_T_202402.csv", FEB)
    report = import_tick_archives([bad, good], BarStore(tmp_path / "bars"), workers=1)
    assert report[0].error
    assert report[1].bars == 2


class _CountingStore(BarStore):
    writes = 0

    def write(self, feed: str, symbol: str, bars: pl.DataFrame) -> int:
        self.writes += 1
        return super().write(feed, symbol, bars)


def test_only_the_importing_process_writes_month_files(tmp_path: Path):
    # A New York month ends 4-5 hours into the next UTC month, so neighbouring archives share a
    # month file. Workers writing it at the same time corrupted bars in the first full import.
    src = tmp_path / "zips"
    src.mkdir()
    for month, day in (("202301", "20230131"), ("202302", "20230228"), ("202303", "20230331")):
        rows = "".join(f"{day} {h:02d}0000000,10.0,10.3,0\n" for h in range(24))
        with zipfile.ZipFile(src / f"XAUUSD_T_{month}.zip", "w") as z:
            z.writestr(f"DAT_ASCII_XAUUSD_T_{month}.csv", rows)
    store = _CountingStore(tmp_path / "bars")
    report = import_tick_archives(sorted(src.glob("*.zip")), store, workers=3)
    assert store.writes == 3
    assert store.months("histdata", "XAUUSD") == ["2023-01", "2023-02", "2023-03", "2023-04"]
    assert store.load("histdata", "XAUUSD").height == sum(r.bars for r in report) == 72
