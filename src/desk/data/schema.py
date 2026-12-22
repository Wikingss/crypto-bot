"""Column layout shared by every source of minute bars."""

from __future__ import annotations

import polars as pl

UTC_TIME = pl.Datetime("us", "UTC")

#: Minute bar, stamped with the minute's opening time. b*/a* are bid/ask OHLC, `sp` is the median
#: spread inside the minute and `n` the number of quotes.
BAR_SCHEMA: dict[str, pl.DataType] = {
    "t": UTC_TIME,
    **dict.fromkeys(("bo", "bh", "bl", "bc", "ao", "ah", "al", "ac", "sp"), pl.Float64()),
    "n": pl.UInt32(),
}
