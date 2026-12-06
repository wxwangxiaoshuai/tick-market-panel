"""China futures symbol normalization and external source bidirectional mapping.

Internal canonical symbol format (strictly uppercase):
- Delivery contract: ``{PRODUCT}{YYMM}.{EXCHANGE}`` (e.g. ``RB2610.SHFE``, ``MA2609.CZCE``)
- Main continuous:   ``{PRODUCT}888.{EXCHANGE}``  (e.g. ``RB888.SHFE``, ``IF888.CFFEX``)
- Weighted index:    ``{PRODUCT}999.{EXCHANGE}``  (e.g. ``RB999.SHFE``, ``IF999.CFFEX``)

External vendor formats (TqSdk, AkShare, offline CSV/Parquet) must be converted
at the provider/importer boundary and never leak into repositories or services.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

FUTURES_EXCHANGES: frozenset[str] = frozenset({
    "SHFE",
    "DCE",
    "CZCE",
    "INE",
    "GFEX",
    "CFFEX",
})
CZCE_EXCHANGE = "CZCE"
MAIN_SUFFIX = "888"
INDEX_SUFFIX = "999"

# TqSdk uses uppercase product codes for CZCE/CFFEX and lowercase for the rest.
_UPPER_TQ_EXCHANGES: frozenset[str] = frozenset({"CZCE", "CFFEX"})
_BEIJING_TZ = ZoneInfo("Asia/Shanghai")

_INTERNAL_RE = re.compile(
    r"^([A-Z]{1,3})(\d{3,4})\.(SHFE|DCE|CZCE|INE|GFEX|CFFEX)$"
)
_BARE_CONTRACT_RE = re.compile(r"^([A-Z]{1,3})(\d{3,4})$")
_TQ_CONTINUOUS_RE = re.compile(
    r"^KQ\.([mi])@(SHFE|DCE|CZCE|INE|GFEX|CFFEX)\.([A-Za-z]{1,3})$"
)
_TQ_CONTRACT_RE = re.compile(
    r"^(SHFE|DCE|CZCE|INE|GFEX|CFFEX)\.([A-Za-z]{1,3})(\d{3,4})$"
)
_AK_MAIN_RE = re.compile(r"^([A-Z]{1,3})0$")


@dataclass(frozen=True)
class ParsedFuturesSymbol:
    """Structured representation of a canonical China futures symbol."""

    symbol: str
    product_id: str
    contract_code: str
    exchange: str
    contract_type: Literal["contract", "main", "index"]


def expand_czce_yymm(yymm3: str, ref_year: int | None = None) -> str:
    """Expand a 3-digit CZCE year-month code (e.g. ``'609'``) to 4-digit ``YYMM``.

    The target year is uniquely chosen within the 10-year window
    ``[ref_year - 3, ref_year + 6]``, supporting both recent history and
    far-month contracts across decade boundaries.
    """
    if len(yymm3) != 3 or not yymm3.isdigit():
        raise ValueError(f"Invalid 3-digit CZCE year-month code: {yymm3!r}")
    month = int(yymm3[1:])
    if not (1 <= month <= 12):
        raise ValueError(f"Invalid futures contract month in {yymm3!r}")

    base_year = ref_year if ref_year is not None else datetime.now(_BEIJING_TZ).year
    decade = (base_year // 10) * 10
    y_digit = int(yymm3[0])
    for base_decade in (decade - 10, decade, decade + 10):
        candidate = base_decade + y_digit
        if base_year - 3 <= candidate <= base_year + 6:
            return f"{candidate % 100:02d}{month:02d}"
    raise ValueError(
        f"Failed to expand CZCE code {yymm3!r} around reference year {base_year}"
    )


def normalize_futures_symbol(
    raw: str,
    *,
    exchange: str | None = None,
    ref_year: int | None = None,
) -> str:
    """Normalize a futures symbol to canonical ``{PRODUCT}{YYMM|888|999}.{EXCHANGE}``."""
    text = (raw or "").strip().upper()
    if not text:
        raise ValueError("Futures symbol cannot be empty")

    if "." in text:
        match = _INTERNAL_RE.match(text)
        if not match:
            raise ValueError(f"Invalid futures symbol: {raw!r}")
        product, code, ex = match.groups()
        if exchange is not None:
            ex_arg = exchange.strip().upper()
            if ex_arg != ex:
                raise ValueError(
                    f"Exchange mismatch for {raw!r}: suffix={ex!r}, arg={exchange!r}"
                )
    else:
        if not exchange:
            raise ValueError(f"Missing exchange suffix and exchange argument: {raw!r}")
        ex = exchange.strip().upper()
        if ex not in FUTURES_EXCHANGES:
            raise ValueError(f"Unsupported futures exchange: {exchange!r}")
        match = _BARE_CONTRACT_RE.match(text)
        if not match:
            raise ValueError(f"Invalid futures contract code: {raw!r}")
        product, code = match.groups()

    if code in (MAIN_SUFFIX, INDEX_SUFFIX):
        return f"{product}{code}.{ex}"

    if len(code) == 3:
        if ex != CZCE_EXCHANGE:
            raise ValueError(
                f"3-digit year-month code is only valid for CZCE, got {raw!r}"
            )
        code = expand_czce_yymm(code, ref_year=ref_year)
    else:
        month = int(code[2:])
        if not (1 <= month <= 12):
            raise ValueError(f"Invalid futures contract month in {raw!r}")

    return f"{product}{code}.{ex}"


def parse_futures_symbol(
    symbol: str,
    *,
    ref_year: int | None = None,
) -> ParsedFuturesSymbol:
    """Normalize and parse a canonical futures symbol."""
    canonical = normalize_futures_symbol(symbol, ref_year=ref_year)
    match = _INTERNAL_RE.match(canonical)
    assert match is not None
    product, code, ex = match.groups()
    if code == MAIN_SUFFIX:
        contract_type: Literal["contract", "main", "index"] = "main"
    elif code == INDEX_SUFFIX:
        contract_type = "index"
    else:
        contract_type = "contract"
    return ParsedFuturesSymbol(
        symbol=canonical,
        product_id=product,
        contract_code=code,
        exchange=ex,
        contract_type=contract_type,
    )


def is_futures_symbol(symbol: str) -> bool:
    """Return True if *symbol* is a valid canonical China futures symbol."""
    if not symbol or "." not in symbol:
        return False
    try:
        parse_futures_symbol(symbol)
    except ValueError:
        return False
    return True


def from_tqsdk_symbol(tq_symbol: str, *, ref_year: int | None = None) -> str:
    """Convert a TqSdk symbol to canonical internal format.

    Examples:
        ``SHFE.rb2610`` -> ``RB2610.SHFE``
        ``CZCE.MA609``  -> ``MA2609.CZCE`` (for ``ref_year=2026``)
        ``KQ.m@SHFE.rb`` -> ``RB888.SHFE``
        ``KQ.i@CFFEX.IF`` -> ``IF999.CFFEX``
    """
    text = (tq_symbol or "").strip()
    if not text:
        raise ValueError("TqSdk symbol cannot be empty")

    cont_match = _TQ_CONTINUOUS_RE.match(text)
    if cont_match:
        kind, ex, product = cont_match.groups()
        suffix = MAIN_SUFFIX if kind == "m" else INDEX_SUFFIX
        return f"{product.upper()}{suffix}.{ex}"

    contract_match = _TQ_CONTRACT_RE.match(text)
    if contract_match:
        ex, product, code = contract_match.groups()
        if code in (MAIN_SUFFIX, INDEX_SUFFIX):
            raise ValueError(
                f"TqSdk continuous symbols must use KQ.m@/KQ.i@ prefix, got {tq_symbol!r}"
            )
        return normalize_futures_symbol(
            f"{product}{code}", exchange=ex, ref_year=ref_year
        )

    raise ValueError(f"Unsupported TqSdk futures symbol: {tq_symbol!r}")


def to_tqsdk_symbol(symbol: str) -> str:
    """Convert a canonical internal futures symbol to TqSdk format."""
    parsed = parse_futures_symbol(symbol)
    product_tq = (
        parsed.product_id.upper()
        if parsed.exchange in _UPPER_TQ_EXCHANGES
        else parsed.product_id.lower()
    )
    if parsed.contract_type == "main":
        return f"KQ.m@{parsed.exchange}.{product_tq}"
    if parsed.contract_type == "index":
        return f"KQ.i@{parsed.exchange}.{product_tq}"

    code_tq = (
        parsed.contract_code[1:]
        if parsed.exchange == CZCE_EXCHANGE
        else parsed.contract_code
    )
    return f"{parsed.exchange}.{product_tq}{code_tq}"


def from_akshare_symbol(
    ak_symbol: str,
    *,
    exchange: str,
    ref_year: int | None = None,
) -> str:
    """Convert an AkShare futures symbol (e.g. ``RB0``, ``rb2610``, ``MA609``) to canonical format."""
    text = (ak_symbol or "").strip().upper()
    if not text:
        raise ValueError("AkShare symbol cannot be empty")
    ex = (exchange or "").strip().upper()
    if ex not in FUTURES_EXCHANGES:
        raise ValueError(f"Unsupported futures exchange: {exchange!r}")

    main_match = _AK_MAIN_RE.match(text)
    if main_match:
        return f"{main_match.group(1)}{MAIN_SUFFIX}.{ex}"

    return normalize_futures_symbol(text, exchange=ex, ref_year=ref_year)


def to_akshare_symbol(symbol: str) -> str:
    """Convert a canonical futures symbol to AkShare format.

    - Main continuous ``RB888.SHFE`` -> ``RB0``
    - Delivery contract ``RB2610.SHFE`` / ``MA2609.CZCE`` -> ``RB2610`` / ``MA2609``
    - Weighted index ``RB999.SHFE`` -> raises ``ValueError`` (fail-closed)
    """
    parsed = parse_futures_symbol(symbol)
    if parsed.contract_type == "index":
        raise ValueError(
            f"AkShare does not have a generic weighted-index symbol for {symbol!r}"
        )
    if parsed.contract_type == "main":
        return f"{parsed.product_id}0"
    return f"{parsed.product_id}{parsed.contract_code}"
