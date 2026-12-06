"""China futures domain package (L3 native support)."""

from __future__ import annotations

from app.futures.rollover import apply_rollover_adjustment, detect_rollover_events
from app.futures.sessions import (
    SESSION_TEMPLATES,
    SessionProfile,
    SessionWindow,
    ensure_beijing_naive,
    has_night_session_on,
    next_trading_day,
    resolve_trading_date,
)
from app.futures.specs import (
    EXCHANGE_DEFAULTS,
    FuturesInstrument,
    resolve_instrument_spec,
)
from app.futures.symbols import (
    FUTURES_EXCHANGES,
    INDEX_SUFFIX,
    MAIN_SUFFIX,
    ParsedFuturesSymbol,
    expand_czce_yymm,
    from_akshare_symbol,
    from_tqsdk_symbol,
    is_futures_symbol,
    normalize_futures_symbol,
    parse_futures_symbol,
    to_akshare_symbol,
    to_tqsdk_symbol,
)

__all__ = [
    "EXCHANGE_DEFAULTS",
    "FUTURES_EXCHANGES",
    "INDEX_SUFFIX",
    "MAIN_SUFFIX",
    "SESSION_TEMPLATES",
    "FuturesInstrument",
    "ParsedFuturesSymbol",
    "SessionProfile",
    "SessionWindow",
    "apply_rollover_adjustment",
    "detect_rollover_events",
    "ensure_beijing_naive",
    "expand_czce_yymm",
    "from_akshare_symbol",
    "from_tqsdk_symbol",
    "has_night_session_on",
    "is_futures_symbol",
    "next_trading_day",
    "normalize_futures_symbol",
    "parse_futures_symbol",
    "resolve_instrument_spec",
    "resolve_trading_date",
    "to_akshare_symbol",
    "to_tqsdk_symbol",
]
