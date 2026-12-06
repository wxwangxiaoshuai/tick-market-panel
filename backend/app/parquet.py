"""Polars parquet helpers."""
from __future__ import annotations

from contextlib import suppress
from glob import escape
from os.path import samestat
from pathlib import Path, PurePath
from typing import Any
from unicodedata import normalize

import polars as pl

DAILY_STORAGE_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "quote_ts": pl.Int64,
}

ENRICHED_STORAGE_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "raw_close": pl.Float64,
    "raw_high": pl.Float64,
    "raw_low": pl.Float64,
    "turnover_rate": pl.Float64,
    "consecutive_limit_ups": pl.UInt32,
    "consecutive_limit_downs": pl.UInt32,
    "quote_ts": pl.Int64,
}

FUTURES_INSTRUMENTS_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "name": pl.Utf8,
    "exchange": pl.Utf8,
    "product_id": pl.Utf8,
    "contract_type": pl.Utf8,
    "multiplier": pl.Float64,
    "price_tick": pl.Float64,
    "margin_ratio": pl.Float64,
    "limit_ratio": pl.Float64,
    "session_profile": pl.Utf8,
    "fee_type": pl.Utf8,
    "open_fee": pl.Float64,
    "close_fee": pl.Float64,
    "close_today_fee": pl.Float64,
    "listing_date": pl.Date,
    "expire_date": pl.Date,
    "underlying_symbol": pl.Utf8,
    "updated_at": pl.Int64,
}

FUTURES_ROLLOVER_SCHEMA: dict[str, pl.DataType] = {
    "main_symbol": pl.Utf8,
    "trade_date": pl.Date,
    "from_symbol": pl.Utf8,
    "to_symbol": pl.Utf8,
    "roll_gap": pl.Float64,
    "roll_ratio": pl.Float64,
    "source": pl.Utf8,
}

FUTURES_DAILY_STORAGE_SCHEMA: dict[str, pl.DataType] = {
    **DAILY_STORAGE_SCHEMA,
    "open_interest": pl.Float64,
    "settlement_price": pl.Float64,
    "pre_settlement": pl.Float64,
}

FUTURES_ENRICHED_STORAGE_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "raw_close": pl.Float64,
    "raw_high": pl.Float64,
    "raw_low": pl.Float64,
    "open_interest": pl.Float64,
    "settlement_price": pl.Float64,
    "pre_settlement": pl.Float64,
    "oi_change": pl.Float64,
    "limit_up_price": pl.Float64,
    "limit_down_price": pl.Float64,
    "quote_ts": pl.Int64,
}

FUTURES_MINUTE_STORAGE_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "datetime": pl.Datetime("us"),
    "trading_date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "open_interest": pl.Float64,
}


def parquet_glob(directory: PurePath, pattern: str = "**/*.parquet") -> str:
    """Match a Parquet pattern beneath a literal directory on Windows and POSIX."""
    if isinstance(directory, Path):
        # Escaped components are still matched case-sensitively by the globber.
        parts = list(directory.parts)
        for index, part in enumerate(parts):
            if part == directory.anchor or escape(part) == part:
                continue
            parent = Path(*parts[:index])
            with suppress(OSError):
                expected = (parent / part).lstat()
                folded = normalize("NFC", part).casefold()
                for entry in parent.iterdir():
                    if entry.name == part:
                        break
                    if normalize("NFC", entry.name).casefold() == folded and samestat(
                        entry.lstat(), expected
                    ):
                        parts[index] = entry.name
                        break
        directory = Path(*parts)
    return f"{escape(directory.as_posix().rstrip('/'))}/{pattern}"


def scan_parquet_compat(source: Any, **kwargs: Any) -> pl.LazyFrame:
    """Scan partitioned parquet while tolerating additive schema changes."""
    kwargs.setdefault("missing_columns", "insert")
    kwargs.setdefault("extra_columns", "ignore")
    return pl.scan_parquet(source, **kwargs)


def scan_daily_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", DAILY_STORAGE_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(source, **kwargs)


def scan_enriched_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", ENRICHED_STORAGE_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(source, **kwargs)


def scan_futures_daily_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", FUTURES_DAILY_STORAGE_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(source, **kwargs)


def scan_futures_enriched_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", FUTURES_ENRICHED_STORAGE_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(source, **kwargs)


def scan_futures_minute_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", FUTURES_MINUTE_STORAGE_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(source, **kwargs)


def scan_futures_instruments_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", FUTURES_INSTRUMENTS_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(source, **kwargs)


def scan_futures_rollover_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", FUTURES_ROLLOVER_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(source, **kwargs)
