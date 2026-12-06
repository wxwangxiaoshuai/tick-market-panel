"""Tests for main-contract rollover detection and back-adjustment math."""

from __future__ import annotations

from datetime import date

import polars as pl
import pytest

from app.futures.rollover import apply_rollover_adjustment, detect_rollover_events


def _sample_three_contract_daily() -> pl.DataFrame:
    """Three delivery contracts (2605 -> 2610 -> 2701) plus noise rows (888 & other product)."""
    rows = [
        # Day 1: RB2605 leads
        ("RB2605.SHFE", date(2026, 4, 1), 3500.0, 1000.0, 50000.0),
        ("RB2610.SHFE", date(2026, 4, 1), 3550.0, 600.0, 30000.0),
        ("RB888.SHFE", date(2026, 4, 1), 3500.0, 999999.0, 999999.0),  # must be ignored
        ("AU2606.SHFE", date(2026, 4, 1), 600.0, 999999.0, 999999.0),  # must be ignored
        # Day 2: RB2610 overtakes RB2605 (roll #1: gap = 3550 - 3500 = +50, ratio = 3550/3500)
        ("RB2605.SHFE", date(2026, 4, 2), 3510.0, 500.0, 28000.0),
        ("RB2610.SHFE", date(2026, 4, 2), 3560.0, 1200.0, 55000.0),
        # Day 3: RB2610 still leads; RB2701 appears
        ("RB2610.SHFE", date(2026, 4, 3), 3600.0, 1100.0, 60000.0),
        ("RB2701.SHFE", date(2026, 4, 3), 3510.0, 400.0, 20000.0),
        # Day 4: RB2701 overtakes RB2610 (roll #2: gap = 3510 - 3600 = -90, ratio = 3510/3600)
        ("RB2610.SHFE", date(2026, 4, 6), 3610.0, 300.0, 25000.0),
        ("RB2701.SHFE", date(2026, 4, 6), 3520.0, 1500.0, 70000.0),
    ]
    return pl.DataFrame(
        rows,
        schema={
            "symbol": pl.Utf8,
            "date": pl.Date,
            "close": pl.Float64,
            "volume": pl.Float64,
            "open_interest": pl.Float64,
        },
        orient="row",
    )


def test_detect_rollover_filters_continuous_and_computes_exact_gap_ratio():
    df = _sample_three_contract_daily()
    events = detect_rollover_events(df, main_symbol="RB888.SHFE", confirm_days=1)
    assert events.height == 2

    e1 = events.row(0, named=True)
    assert e1["main_symbol"] == "RB888.SHFE"
    assert e1["trade_date"] == date(2026, 4, 2)
    assert e1["from_symbol"] == "RB2605.SHFE"
    assert e1["to_symbol"] == "RB2610.SHFE"
    assert e1["roll_gap"] == pytest.approx(50.0)
    assert e1["roll_ratio"] == pytest.approx(3550.0 / 3500.0)

    e2 = events.row(1, named=True)
    assert e2["trade_date"] == date(2026, 4, 6)
    assert e2["from_symbol"] == "RB2610.SHFE"
    assert e2["to_symbol"] == "RB2701.SHFE"
    assert e2["roll_gap"] == pytest.approx(-90.0)
    assert e2["roll_ratio"] == pytest.approx(3510.0 / 3600.0)


def test_detect_rollover_confirm_days_does_not_backdate():
    """With confirm_days=2, trade_date must land on confirmation day (no look-ahead)."""
    rows = [
        ("RB2605.SHFE", date(2026, 4, 1), 3500.0, 100.0, 500.0),
        ("RB2610.SHFE", date(2026, 4, 1), 3520.0, 80.0, 400.0),
        # Day 2: RB2610 leads (streak=1)
        ("RB2605.SHFE", date(2026, 4, 2), 3510.0, 90.0, 450.0),
        ("RB2610.SHFE", date(2026, 4, 2), 3540.0, 120.0, 520.0),
        # Day 3: RB2610 leads again (streak=2 -> confirmed on Day 3!)
        ("RB2605.SHFE", date(2026, 4, 3), 3515.0, 70.0, 420.0),
        ("RB2610.SHFE", date(2026, 4, 3), 3545.0, 150.0, 600.0),
    ]
    df = pl.DataFrame(
        rows,
        schema={
            "symbol": pl.Utf8,
            "date": pl.Date,
            "close": pl.Float64,
            "volume": pl.Float64,
            "open_interest": pl.Float64,
        },
        orient="row",
    )
    events = detect_rollover_events(df, main_symbol="RB888.SHFE", confirm_days=2)
    assert events.height == 1
    e = events.row(0, named=True)
    assert e["trade_date"] == date(2026, 4, 3)
    # Gap on Day 3 uses Day 2 closes: 3540 - 3510 = 30
    assert e["roll_gap"] == pytest.approx(30.0)


def test_detect_rollover_non_positive_close_fails_closed():
    rows = [
        ("RB2605.SHFE", date(2026, 4, 1), 0.0, 100.0, 500.0),
        ("RB2610.SHFE", date(2026, 4, 1), 3500.0, 50.0, 400.0),
        ("RB2605.SHFE", date(2026, 4, 2), 0.0, 50.0, 300.0),
        ("RB2610.SHFE", date(2026, 4, 2), 3510.0, 150.0, 600.0),
    ]
    df = pl.DataFrame(
        rows,
        schema={
            "symbol": pl.Utf8,
            "date": pl.Date,
            "close": pl.Float64,
            "volume": pl.Float64,
            "open_interest": pl.Float64,
        },
        orient="row",
    )
    with pytest.raises(ValueError, match="Non-positive close"):
        detect_rollover_events(df, main_symbol="RB888.SHFE")


def test_apply_rollover_adjustment_multi_segment_back_diff_and_back_ratio():
    """Verify exact cumulative math across two rollovers (3 contract segments)."""
    main_df = pl.DataFrame(
        [
            ("RB888.SHFE", date(2026, 4, 1), 3490.0, 3510.0, 3480.0, 3500.0),
            ("RB888.SHFE", date(2026, 4, 2), 3555.0, 3570.0, 3545.0, 3560.0),
            ("RB888.SHFE", date(2026, 4, 3), 3580.0, 3610.0, 3575.0, 3600.0),
            ("RB888.SHFE", date(2026, 4, 6), 3515.0, 3530.0, 3505.0, 3520.0),
        ],
        schema={
            "symbol": pl.Utf8,
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
        },
        orient="row",
    )
    events = detect_rollover_events(
        _sample_three_contract_daily(), main_symbol="RB888.SHFE", confirm_days=1
    )

    # 1) back_diff:
    # - 04-06 (latest segment): +0 -> 3520.0
    # - 04-02, 04-03 (before roll #2 = -90): +(-90) -> 3470.0, 3510.0
    # - 04-01 (before roll #1 = +50 and roll #2 = -90): +50 - 90 = -40 -> 3460.0
    diff_df = apply_rollover_adjustment(main_df, events, method="back_diff")
    assert diff_df["close"].to_list() == pytest.approx([3460.0, 3470.0, 3510.0, 3520.0])
    # Raw prices strictly preserved
    assert diff_df["raw_close"].to_list() == pytest.approx([3500.0, 3560.0, 3600.0, 3520.0])

    # 2) back_ratio:
    r1 = 3550.0 / 3500.0
    r2 = 3510.0 / 3600.0
    ratio_df = apply_rollover_adjustment(main_df, events, method="back_ratio")
    assert ratio_df["close"].to_list() == pytest.approx([
        3500.0 * r1 * r2,
        3560.0 * r2,
        3600.0 * r2,
        3520.0,
    ])
    assert ratio_df["raw_close"].to_list() == pytest.approx([3500.0, 3560.0, 3600.0, 3520.0])
