"""Tests for China futures Parquet storage partitions, DuckDB views, and A-share isolation."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl
import pytest

from app.parquet import (
    FUTURES_DAILY_STORAGE_SCHEMA,
    FUTURES_ENRICHED_STORAGE_SCHEMA,
    FUTURES_INSTRUMENTS_SCHEMA,
    FUTURES_MINUTE_STORAGE_SCHEMA,
    FUTURES_ROLLOVER_SCHEMA,
)
from app.repository import DataStore, KlineRepository, daily_dirname, enriched_dirname


@pytest.fixture()
def repo(tmp_path: Path) -> KlineRepository:
    store = DataStore(data_dir=tmp_path)
    repository = KlineRepository(store)
    yield repository
    store.close()


def test_empty_store_boot_and_dirnames(repo: KlineRepository):
    assert daily_dirname("futures") == "kline_futures_daily"
    assert enriched_dirname("futures") == "kline_futures_daily_enriched"
    assert (repo.store.data_dir / "kline_futures_daily").is_dir()
    assert (repo.store.data_dir / "kline_futures_daily_enriched").is_dir()
    assert (repo.store.data_dir / "kline_futures_minute").is_dir()

    assert repo.get_futures_instruments().is_empty()
    assert repo.get_futures_rollover().is_empty()
    assert repo.get_futures_daily().is_empty()
    assert repo.get_futures_enriched().is_empty()
    assert repo.get_futures_minute(date(2026, 4, 13)).is_empty()


def test_futures_instruments_atomic_roundtrip_and_duckdb_view(repo: KlineRepository):
    df = pl.DataFrame(
        [
            {
                "symbol": "RB2610.SHFE",
                "name": "螺纹钢2610",
                "exchange": "SHFE",
                "product_id": "RB",
                "contract_type": "contract",
                "multiplier": 10.0,
                "price_tick": 1.0,
                "margin_ratio": 0.1,
                "limit_ratio": 0.07,
                "session_profile": "NIGHT_2300",
                "fee_type": "by_amount",
                "open_fee": 0.0001,
                "close_fee": 0.0001,
                "close_today_fee": 0.0001,
                "listing_date": date(2025, 10, 16),
                "expire_date": date(2026, 10, 15),
                "underlying_symbol": None,
                "updated_at": 1775000000000,
            }
        ],
        schema=FUTURES_INSTRUMENTS_SCHEMA,
    )
    repo.save_futures_instruments(df)
    assert (repo.store.data_dir / "futures_instruments.parquet").is_file()

    # Cache hit + reload after clear_cache
    loaded = repo.get_futures_instruments()
    assert loaded.height == 1
    assert loaded["symbol"][0] == "RB2610.SHFE"
    repo.clear_cache()
    reloaded = repo.get_futures_instruments()
    assert reloaded.height == 1
    assert reloaded["multiplier"][0] == 10.0

    # DuckDB single-file view queryable
    rows = repo.execute_all(
        "SELECT symbol, multiplier FROM futures_instruments WHERE exchange = 'SHFE'"
    )
    assert rows == [("RB2610.SHFE", 10.0)]


def test_futures_rollover_roundtrip_and_filter(repo: KlineRepository):
    df = pl.DataFrame(
        [
            {
                "main_symbol": "RB888.SHFE",
                "trade_date": date(2026, 4, 2),
                "from_symbol": "RB2605.SHFE",
                "to_symbol": "RB2610.SHFE",
                "roll_gap": 50.0,
                "roll_ratio": 3550.0 / 3500.0,
                "source": "derived",
            },
            {
                "main_symbol": "IF888.CFFEX",
                "trade_date": date(2026, 4, 15),
                "from_symbol": "IF2604.CFFEX",
                "to_symbol": "IF2605.CFFEX",
                "roll_gap": -12.5,
                "roll_ratio": 0.9965,
                "source": "derived",
            },
        ],
        schema=FUTURES_ROLLOVER_SCHEMA,
    )
    repo.save_futures_rollover(df)
    assert (repo.store.data_dir / "futures_rollover.parquet").is_file()

    rb_only = repo.get_futures_rollover(main_symbol="RB888.SHFE")
    assert rb_only.height == 1
    assert rb_only["to_symbol"][0] == "RB2610.SHFE"

    rows = repo.execute_all(
        "SELECT main_symbol, roll_gap FROM futures_rollover ORDER BY main_symbol"
    )
    assert rows == [("IF888.CFFEX", -12.5), ("RB888.SHFE", 50.0)]


def test_futures_daily_and_enriched_idempotent_upsert(repo: KlineRepository):
    daily_df = pl.DataFrame(
        [
            {
                "symbol": "RB2610.SHFE",
                "date": date(2026, 4, 6),
                "open": 3500.0,
                "high": 3530.0,
                "low": 3490.0,
                "close": 3520.0,
                "volume": 120000.0,
                "amount": 4212000000.0,
                "quote_ts": 1775458800000,
                "open_interest": 1800000.0,
                "settlement_price": 3510.0,
                "pre_settlement": 3480.0,
            }
        ],
        schema=FUTURES_DAILY_STORAGE_SCHEMA,
    )
    repo.save_futures_daily(daily_df)
    # Upsert same key with updated close -> idempotent (still 1 row, latest value)
    repo.save_futures_daily(daily_df.with_columns(pl.lit(3525.0).alias("close")))

    part = repo.store.data_dir / "kline_futures_daily" / "date=2026-04-06" / "part.parquet"
    assert part.is_file()
    out = repo.get_futures_daily(symbols=["RB2610.SHFE"])
    assert out.height == 1
    assert out["close"][0] == 3525.0
    assert out["settlement_price"][0] == 3510.0

    enriched_df = pl.DataFrame(
        [
            {
                "symbol": "RB2610.SHFE",
                "date": date(2026, 4, 6),
                "open": 3500.0,
                "high": 3530.0,
                "low": 3490.0,
                "close": 3525.0,
                "volume": 120000.0,
                "amount": 4212000000.0,
                "raw_close": 3525.0,
                "raw_high": 3530.0,
                "raw_low": 3490.0,
                "open_interest": 1800000.0,
                "settlement_price": 3510.0,
                "pre_settlement": 3480.0,
                "oi_change": 15000.0,
                "limit_up_price": 3723.0,
                "limit_down_price": 3237.0,
                "quote_ts": 1775458800000,
            }
        ],
        schema=FUTURES_ENRICHED_STORAGE_SCHEMA,
    )
    repo.save_futures_enriched(enriched_df)
    enr = repo.get_futures_enriched(
        symbols=["RB2610.SHFE"],
        start_date=date(2026, 4, 1),
        end_date=date(2026, 4, 10),
    )
    assert enr.height == 1
    assert enr["oi_change"][0] == 15000.0
    assert enr["limit_up_price"][0] == 3723.0


def test_futures_minute_single_trading_date_partition_preserves_night_bars(
    repo: KlineRepository,
):
    """Friday 21:05 + Saturday 01:30 + Monday 09:30 all live in Monday's partition."""
    td = date(2026, 4, 13)
    minute_df = pl.DataFrame(
        [
            (
                "AU2606.SHFE",
                datetime(2026, 4, 10, 21, 5),
                td,
                600.0,
                601.0,
                599.5,
                600.5,
                120.0,
                72060000.0,
                80000.0,
            ),
            (
                "AU2606.SHFE",
                datetime(2026, 4, 11, 1, 30),
                td,
                600.5,
                602.0,
                600.0,
                601.5,
                95.0,
                57142500.0,
                80100.0,
            ),
            (
                "AU2606.SHFE",
                datetime(2026, 4, 13, 9, 30),
                td,
                601.5,
                603.0,
                601.0,
                602.5,
                210.0,
                126525000.0,
                80500.0,
            ),
        ],
        schema=FUTURES_MINUTE_STORAGE_SCHEMA,
        orient="row",
    )
    repo.save_futures_minute(minute_df)
    # Repeat write -> idempotent deduplication on (symbol, datetime)
    repo.save_futures_minute(minute_df)

    part = (
        repo.store.data_dir
        / "kline_futures_minute"
        / "period=1m"
        / "date=2026-04-13"
        / "part.parquet"
    )
    assert part.is_file()

    # Single trading_date read must preserve Friday night + Saturday early morning + Monday day
    loaded = repo.get_futures_minute(td, symbols=["AU2606.SHFE"])
    assert loaded.height == 3
    assert loaded["datetime"].to_list() == [
        datetime(2026, 4, 10, 21, 5),
        datetime(2026, 4, 11, 1, 30),
        datetime(2026, 4, 13, 9, 30),
    ]

    ranged = repo.get_futures_minute_range(date(2026, 4, 12), date(2026, 4, 14))
    assert ranged.height == 3


def test_a_share_unified_views_exclude_futures(repo: KlineRepository):
    """D1: kline_daily_all must never mix futures bars into A-share unified scans."""
    # Write 1 stock daily bar + 1 futures daily bar
    stock_part = repo.store.data_dir / "kline_daily" / "date=2026-04-06" / "part.parquet"
    stock_part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "symbol": ["000001.SZ"],
            "date": [date(2026, 4, 6)],
            "open": [10.0],
            "high": [10.5],
            "low": [9.9],
            "close": [10.2],
            "volume": [10000.0],
            "amount": [102000.0],
            "quote_ts": [0],
        }
    ).write_parquet(stock_part)

    repo.save_futures_daily(
        pl.DataFrame(
            [
                {
                    "symbol": "RB2610.SHFE",
                    "date": date(2026, 4, 6),
                    "open": 3500.0,
                    "high": 3530.0,
                    "low": 3490.0,
                    "close": 3520.0,
                    "volume": 120000.0,
                    "amount": 4212000000.0,
                    "quote_ts": 0,
                    "open_interest": 1800000.0,
                    "settlement_price": 3510.0,
                    "pre_settlement": 3480.0,
                }
            ],
            schema=FUTURES_DAILY_STORAGE_SCHEMA,
        )
    )
    repo.rebuild_views()

    all_rows = repo.execute_all("SELECT symbol, asset_type FROM kline_daily_all")
    assert all_rows == [("000001.SZ", "stock")]
    fut_rows = repo.execute_all("SELECT symbol FROM kline_futures_daily")
    assert fut_rows == [("RB2610.SHFE",)]


def test_futures_minute_utc_converted_to_beijing_and_null_partition_rejected(
    repo: KlineRepository,
):
    """P1-3: tz-aware UTC datetime must be converted to Beijing naive; null partition keys fail closed."""
    from datetime import UTC

    td = date(2026, 4, 13)
    # 2026-04-10 13:05 UTC == 2026-04-10 21:05 Beijing
    utc_df = pl.DataFrame(
        {
            "symbol": ["AU2606.SHFE"],
            "datetime": [datetime(2026, 4, 10, 13, 5, tzinfo=UTC)],
            "trading_date": [td],
            "open": [600.0],
            "high": [601.0],
            "low": [599.5],
            "close": [600.5],
            "volume": [120.0],
            "amount": [72060000.0],
            "open_interest": [80000.0],
        }
    )
    repo.save_futures_minute(utc_df)
    loaded = repo.get_futures_minute(td, symbols=["AU2606.SHFE"])
    assert loaded.height == 1
    assert loaded["datetime"].dtype == pl.Datetime("us")
    assert loaded["datetime"][0] == datetime(2026, 4, 10, 21, 5)

    # Null trading_date / date must fail closed
    bad_min = utc_df.with_columns(pl.lit(None, dtype=pl.Date).alias("trading_date"))
    with pytest.raises(ValueError, match="non-null 'trading_date'"):
        repo.save_futures_minute(bad_min)

    bad_daily = pl.DataFrame(
        {
            "symbol": ["RB2610.SHFE"],
            "date": [None],
            "open": [3500.0],
            "high": [3530.0],
            "low": [3490.0],
            "close": [3520.0],
            "volume": [100.0],
            "amount": [3520000.0],
            "quote_ts": [0],
        },
        schema={**{k: v for k, v in FUTURES_DAILY_STORAGE_SCHEMA.items() if k not in ("open_interest", "settlement_price", "pre_settlement")}},
    )
    with pytest.raises(ValueError, match="non-null 'date'"):
        repo.save_futures_daily(bad_daily)


def test_cold_boot_mounts_existing_single_file_futures_views(tmp_path: Path):
    """Existing futures_instruments.parquet and futures_rollover.parquet mount cleanly on cold boot."""
    store1 = DataStore(data_dir=tmp_path)
    repo1 = KlineRepository(store1)
    repo1.save_futures_instruments(
        pl.DataFrame(
            [{"symbol": "IF2606.CFFEX", "exchange": "CFFEX", "product_id": "IF", "contract_type": "contract", "multiplier": 300.0}]
        )
    )
    repo1.save_futures_rollover(
        pl.DataFrame(
            [{"main_symbol": "IF888.CFFEX", "trade_date": date(2026, 4, 15), "from_symbol": "IF2604.CFFEX", "to_symbol": "IF2605.CFFEX", "roll_gap": -10.0, "roll_ratio": 0.997, "source": "derived"}]
        )
    )
    store1.close()

    # Cold boot a fresh DataStore against the same data_dir
    store2 = DataStore(data_dir=tmp_path)
    repo2 = KlineRepository(store2)
    try:
        assert repo2.execute_all("SELECT symbol, multiplier FROM futures_instruments") == [("IF2606.CFFEX", 300.0)]
        assert repo2.execute_all("SELECT main_symbol, roll_gap FROM futures_rollover") == [("IF888.CFFEX", -10.0)]
        repo2.rebuild_views()
        assert repo2.execute_all("SELECT symbol FROM futures_instruments") == [("IF2606.CFFEX",)]
    finally:
        store2.close()
