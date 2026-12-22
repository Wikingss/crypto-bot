"""Minute-bar storage: one Parquet file per feed, symbol and month."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from pathlib import Path

import polars as pl

from desk.data.schema import BAR_SCHEMA

#: The feed of the broker's own bars. Only the collector writes there; the others come from the lab's import.
BROKER = "broker"

_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._#-]{0,63}")


def _safe(name: str) -> str:
    if not _SAFE_NAME.fullmatch(name) or ".." in name:
        raise ValueError(f"niedozwolona nazwa: {name!r}")
    return name


class BarStore:
    """Bars of different feeds live apart: a vendor's gold is not the broker's gold."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _dir(self, feed: str, symbol: str) -> Path:
        return self.root / _safe(feed) / _safe(symbol)

    def _files(self, feed: str, symbol: str) -> list[Path]:
        return sorted(self._dir(feed, symbol).glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].parquet"))

    def months(self, feed: str, symbol: str) -> list[str]:
        return [p.stem for p in self._files(feed, symbol)]

    def write(self, feed: str, symbol: str, bars: pl.DataFrame) -> int:
        """Merge bars into their month files; for a repeated minute the newest version wins."""
        folder = self._dir(feed, symbol)
        folder.mkdir(parents=True, exist_ok=True)
        bars = bars.select(list(BAR_SCHEMA)).cast(BAR_SCHEMA)  # type: ignore[arg-type]
        for (month,), chunk in bars.group_by(pl.col("t").dt.strftime("%Y-%m"), maintain_order=True):
            path = folder / f"{month}.parquet"
            merged = chunk
            if path.exists():
                merged = pl.concat([pl.read_parquet(path), chunk])
            merged = merged.unique(subset="t", keep="last", maintain_order=True).sort("t")
            partial = path.with_suffix(".partial")
            with partial.open("wb") as file:
                merged.write_parquet(file, compression="zstd", statistics=True)
                file.flush()
                os.fsync(file.fileno())  # or a power cut leaves zeros under the name of the month
            os.replace(partial, path)  # readers never see a half-written month
        return bars.height

    def load(
        self, feed: str, symbol: str, start: datetime | None = None, end: datetime | None = None
    ) -> pl.DataFrame:
        """Bars with start <= t < end, oldest first."""
        files = self._files(feed, symbol)
        if start is not None:
            files = [p for p in files if p.stem >= f"{start:%Y-%m}"]
        if end is not None:
            files = [p for p in files if p.stem <= f"{end:%Y-%m}"]
        if not files:
            return pl.DataFrame(schema=BAR_SCHEMA)
        frame = pl.concat([pl.read_parquet(p) for p in files])
        if start is not None:
            frame = frame.filter(pl.col("t") >= start)
        if end is not None:
            frame = frame.filter(pl.col("t") < end)
        return frame.sort("t")

    def fingerprint(
        self, feed: str, symbol: str, start: datetime | None = None, end: datetime | None = None
    ) -> str:
        """Hash of the prices themselves, so a result can be tied to the exact data behind it."""
        frame = self.load(feed, symbol, start, end)
        digest = hashlib.sha256()
        for name in BAR_SCHEMA:
            digest.update(name.encode())
            digest.update(frame[name].to_physical().to_numpy().tobytes())
        return digest.hexdigest()[:16]
