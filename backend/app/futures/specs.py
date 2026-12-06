"""China futures contract specification model and deterministic override resolution.

Zero product hardcoding: this module never hardcodes product-specific multipliers,
price ticks, margin ratios, or fees (e.g. ``if product == "RB"`` is forbidden).
Exchange defaults only supply safe structural defaults such as session profile
and fee calculation mode; numeric contract parameters remain ``None`` until
populated from synced ``futures_instruments`` metadata or explicit user overrides.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Literal

from app.futures.sessions import SessionProfile
from app.futures.symbols import parse_futures_symbol

FeeType = Literal["per_lot", "by_amount"]

# Exchange-level structural defaults only — never product-specific numbers.
EXCHANGE_DEFAULTS: dict[str, dict[str, Any]] = {
    "SHFE": {
        "session_profile": SessionProfile.DAY_COMMODITY.value,
        "fee_type": "by_amount",
    },
    "DCE": {
        "session_profile": SessionProfile.DAY_COMMODITY.value,
        "fee_type": "per_lot",
    },
    "CZCE": {
        "session_profile": SessionProfile.DAY_COMMODITY.value,
        "fee_type": "per_lot",
    },
    "INE": {
        "session_profile": SessionProfile.DAY_COMMODITY.value,
        "fee_type": "per_lot",
    },
    "GFEX": {
        "session_profile": SessionProfile.DAY_COMMODITY.value,
        "fee_type": "by_amount",
    },
    "CFFEX": {
        "session_profile": SessionProfile.CFFEX_EQUITY.value,
        "fee_type": "by_amount",
    },
}

_OVERRIDABLE_FIELDS: frozenset[str] = frozenset({
    "name",
    "multiplier",
    "price_tick",
    "margin_ratio",
    "limit_ratio",
    "session_profile",
    "fee_type",
    "open_fee",
    "close_fee",
    "close_today_fee",
    "listing_date",
    "expire_date",
    "underlying_symbol",
    "updated_at",
})


@dataclass(frozen=True)
class FuturesInstrument:
    """Canonical contract specification row matching ``futures_instruments.parquet``."""

    symbol: str
    exchange: str
    product_id: str
    contract_type: Literal["contract", "main", "index"]
    name: str | None = None
    multiplier: float | None = None
    price_tick: float | None = None
    margin_ratio: float | None = None
    limit_ratio: float | None = None
    session_profile: str = SessionProfile.DAY_COMMODITY.value
    fee_type: FeeType = "per_lot"
    open_fee: float | None = None
    close_fee: float | None = None
    close_today_fee: float | None = None
    listing_date: date | None = None
    expire_date: date | None = None
    underlying_symbol: str | None = None
    updated_at: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _apply_override_layer(
    target: dict[str, Any],
    override: Mapping[str, Any] | None,
) -> None:
    if not override:
        return
    for key, value in override.items():
        if key in _OVERRIDABLE_FIELDS and value is not None:
            if key == "session_profile":
                target[key] = SessionProfile(value).value
            elif key == "fee_type":
                if value not in ("per_lot", "by_amount"):
                    raise ValueError(f"Unsupported fee_type: {value!r}")
                target[key] = value
            else:
                target[key] = value


def resolve_instrument_spec(
    symbol: str,
    *,
    synced: FuturesInstrument | Mapping[str, Any] | None = None,
    product_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    contract_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    ref_year: int | None = None,
) -> FuturesInstrument:
    """Resolve effective contract spec with deterministic 4-level precedence.

    Precedence (highest -> lowest):
    1. Contract-level user override (keyed by canonical symbol, e.g. ``RB2610.SHFE``)
    2. Product-level user override (keyed by ``{PRODUCT}.{EXCHANGE}``, e.g. ``RB.SHFE``)
    3. Synced ``futures_instruments`` metadata row
    4. Exchange-level structural defaults (never fabricating missing numeric fields)
    """
    parsed = parse_futures_symbol(symbol, ref_year=ref_year)
    merged: dict[str, Any] = {
        "symbol": parsed.symbol,
        "exchange": parsed.exchange,
        "product_id": parsed.product_id,
        "contract_type": parsed.contract_type,
        "name": None,
        "multiplier": None,
        "price_tick": None,
        "margin_ratio": None,
        "limit_ratio": None,
        "session_profile": EXCHANGE_DEFAULTS[parsed.exchange]["session_profile"],
        "fee_type": EXCHANGE_DEFAULTS[parsed.exchange]["fee_type"],
        "open_fee": None,
        "close_fee": None,
        "close_today_fee": None,
        "listing_date": None,
        "expire_date": None,
        "underlying_symbol": None,
        "updated_at": None,
    }

    if synced is not None:
        synced_dict = synced.to_dict() if isinstance(synced, FuturesInstrument) else synced
        _apply_override_layer(merged, synced_dict)

    product_key = f"{parsed.product_id}.{parsed.exchange}"
    if product_overrides:
        normalized_prod = {k.strip().upper(): v for k, v in product_overrides.items()}
        _apply_override_layer(merged, normalized_prod.get(product_key))
    if contract_overrides:
        normalized_contract: dict[str, Mapping[str, Any]] = {}
        for k, v in contract_overrides.items():
            try:
                norm_k = parse_futures_symbol(k, ref_year=ref_year).symbol
            except ValueError:
                norm_k = k.strip().upper()
            normalized_contract[norm_k] = v
        _apply_override_layer(merged, normalized_contract.get(parsed.symbol))

    return FuturesInstrument(**merged)
