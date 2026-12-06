"""Tests for China futures contract spec defaults and 4-level override resolution."""

from __future__ import annotations

from datetime import date

import pytest

from app.futures.sessions import SessionProfile
from app.futures.specs import (
    EXCHANGE_DEFAULTS,
    FuturesInstrument,
    resolve_instrument_spec,
)


def test_exchange_defaults_never_fabricate_numeric_parameters():
    """Zero product hardcoding: missing synced/override numeric specs stay None."""
    spec = resolve_instrument_spec("rb2610.shfe")
    assert spec.symbol == "RB2610.SHFE"
    assert spec.exchange == "SHFE"
    assert spec.product_id == "RB"
    assert spec.contract_type == "contract"
    assert spec.session_profile == SessionProfile.DAY_COMMODITY.value
    assert spec.fee_type == "by_amount"
    # Numeric contract specs must remain None rather than guessed or defaulted to 0.
    assert spec.multiplier is None
    assert spec.price_tick is None
    assert spec.margin_ratio is None
    assert spec.limit_ratio is None
    assert spec.open_fee is None
    assert spec.close_fee is None
    assert spec.close_today_fee is None


def test_cffex_structural_default_profile():
    spec = resolve_instrument_spec("IF2606.CFFEX")
    assert spec.session_profile == SessionProfile.CFFEX_EQUITY.value
    assert spec.fee_type == "by_amount"
    assert set(EXCHANGE_DEFAULTS.keys()) == {
        "SHFE",
        "DCE",
        "CZCE",
        "INE",
        "GFEX",
        "CFFEX",
    }


def test_four_level_override_precedence_and_none_non_destructive():
    synced = FuturesInstrument(
        symbol="RB2610.SHFE",
        exchange="SHFE",
        product_id="RB",
        contract_type="contract",
        name="螺纹钢2610",
        multiplier=10.0,
        price_tick=1.0,
        margin_ratio=0.10,
        limit_ratio=0.07,
        session_profile=SessionProfile.NIGHT_2300.value,
        fee_type="by_amount",
        open_fee=0.0001,
        close_fee=0.0001,
        close_today_fee=0.0001,
        listing_date=date(2025, 10, 16),
        expire_date=date(2026, 10, 15),
    )
    product_overrides = {
        "RB.SHFE": {
            "margin_ratio": 0.12,
            "close_today_fee": 0.0002,
            # None must not overwrite valid synced values
            "multiplier": None,
        }
    }
    contract_overrides = {
        "RB2610.SHFE": {
            "margin_ratio": 0.15,
            "open_fee": 0.00015,
        }
    }

    resolved = resolve_instrument_spec(
        "RB2610.SHFE",
        synced=synced,
        product_overrides=product_overrides,
        contract_overrides=contract_overrides,
    )
    assert resolved.multiplier == 10.0
    assert resolved.price_tick == 1.0
    assert resolved.margin_ratio == 0.15  # contract override wins
    assert resolved.open_fee == 0.00015  # contract override wins
    assert resolved.close_today_fee == 0.0002  # product override wins over synced
    assert resolved.close_fee == 0.0001  # synced preserved
    assert resolved.session_profile == SessionProfile.NIGHT_2300.value


def test_invalid_override_values_fail_closed():
    with pytest.raises(ValueError):
        resolve_instrument_spec(
            "RB2610.SHFE",
            product_overrides={"RB.SHFE": {"fee_type": "invalid_mode"}},
        )
    with pytest.raises(ValueError):
        resolve_instrument_spec(
            "RB2610.SHFE",
            product_overrides={"RB.SHFE": {"session_profile": "UNKNOWN_SESSION"}},
        )


def test_override_keys_case_and_czce_insensitive():
    resolved = resolve_instrument_spec(
        "MA2609.CZCE",
        product_overrides={" ma.czce ": {"margin_ratio": 0.11}},
        contract_overrides={"ma609.czce": {"open_fee": 2.5}},
        ref_year=2026,
    )
    assert resolved.margin_ratio == 0.11
    assert resolved.open_fee == 2.5
