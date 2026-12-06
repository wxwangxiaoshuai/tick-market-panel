"""Independent futures realtime polling worker, 3-tier subscription pool, and atomic snapshot cache.

Isolated from A-share ``QuoteService._poll_loop`` (D1):
- Own daemon thread, own locks, own preferences toggle.
- 3-tier deduplicated subscription pool: ``focus_lease > futures_watchlist > main_888`` (capped by limit).
- Night/day session state machine with tiered contraction (23:00 / 01:00) and closed suspension.
- Incremental ``enriched`` calculation (O(N) via cached previous-day frame, no full-history scan).
- Authoritative server-side ``trading_date`` attribution and forced ``settlement_price=None`` intraday.
- Failure isolation: preserves last valid snapshot on provider error/timeout and never silently falls back across providers.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl

from app.futures.sessions import (
    SessionProfile,
    active_profiles_at,
    build_unbounded_trading_day_fn,
    next_open_label,
    resolve_trading_date,
)
from app.futures.symbols import is_futures_symbol, normalize_futures_symbol
from app.indicators.futures_pipeline import compute_futures_enriched_incremental
from app.parquet import FUTURES_DAILY_STORAGE_SCHEMA
from app.services import preferences, watchlist

logger = logging.getLogger(__name__)

_BJ_TZ = ZoneInfo("Asia/Shanghai")
_FLUSH_INTERVAL_S = 15.0
_CLOSED_SLEEP_S = 5.0
_UNAVAILABLE_SLEEP_S = 10.0

_SESSION_LABELS: dict[str, str] = {
    "night_trading": "夜盘交易中",
    "day_trading": "日盘交易中",
    "closed": "休盘中",
    "disabled": "已关闭",
    "unavailable": "未配置行情源",
    "degraded": "连接降级",
}


@dataclass(frozen=True)
class SubscriptionPlan:
    symbols: list[str]
    candidate_count: int
    limit: int
    truncated: bool


def _fallback_profile_for_exchange(symbol: str) -> SessionProfile:
    """Structural exchange-level fallback when contract is not yet in futures_instruments (no product hardcoding)."""
    if symbol.upper().endswith(".CFFEX"):
        return SessionProfile.CFFEX_EQUITY
    return SessionProfile.DAY_COMMODITY


def build_subscription_pool(
    *,
    focus_symbols: list[str],
    watchlist_symbols: list[str],
    main_symbols: list[str],
    include_main: bool,
    active_profiles: frozenset[SessionProfile],
    profile_map: dict[str, SessionProfile],
    limit: int,
) -> SubscriptionPlan:
    """Merge ``focus > watchlist > main(optional)``, deduplicate, filter by active profiles, and cap by *limit*."""
    if not active_profiles or limit <= 0:
        return SubscriptionPlan(symbols=[], candidate_count=0, limit=limit, truncated=False)

    ordered_layers: list[list[str]] = [focus_symbols, watchlist_symbols]
    if include_main:
        ordered_layers.append(main_symbols)

    seen: set[str] = set()
    active_candidates: list[str] = []
    for layer in ordered_layers:
        for raw_sym in layer:
            sym = raw_sym.strip().upper()
            if not sym or sym in seen:
                continue
            seen.add(sym)
            prof = profile_map.get(sym)
            if prof is None:
                prof = _fallback_profile_for_exchange(sym)
            if prof in active_profiles:
                active_candidates.append(sym)

    candidate_count = len(active_candidates)
    truncated = candidate_count > limit
    return SubscriptionPlan(
        symbols=active_candidates[:limit],
        candidate_count=candidate_count,
        limit=limit,
        truncated=truncated,
    )


def _finite_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _parse_date(val: Any) -> date | None:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return date.fromisoformat(val.strip()[:10])
        except ValueError:
            return None
    return None


def _default_now_bj() -> datetime:
    return datetime.now(_BJ_TZ).replace(tzinfo=None)


def _default_resolve_provider(provider_name: str) -> Any | None:
    if not provider_name:
        return None
    from app.data_providers import custom as custom_sources

    if not custom_sources.provider_has_dataset(provider_name, "futures_realtime"):
        return None
    try:
        provider = custom_sources.get_provider(provider_name)
    except (ValueError, KeyError):
        return None
    if provider is None or not hasattr(provider, "get_futures_realtime"):
        return None
    return provider


class FuturesQuoteWorker:
    """Independent futures realtime polling worker composed inside QuoteService."""

    def __init__(
        self,
        *,
        get_repo: Callable[[], Any],
        quote_demand: Any,
        on_updated: Callable[[], None],
        on_snapshot: Callable[[pl.DataFrame, date, set[str]], None] | None = None,
        provider_resolver: Callable[[str], Any | None] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._get_repo = get_repo
        self._quote_demand = quote_demand
        self._on_updated = on_updated
        self._on_snapshot = on_snapshot
        self._resolve_provider = provider_resolver or _default_resolve_provider
        self._now_fn = now_fn or _default_now_bj

        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False

        # Atomic reference-swapped snapshot cache
        self._latest_quotes: dict[str, dict[str, Any]] = {}
        self._latest_trading_date: date | None = None

        # Cached previous-day frame for O(N) incremental enriched computation
        self._prev_day_cache: tuple[date, pl.DataFrame] | None = None
        # Cached unbounded trading-day checker (refreshed when date changes)
        self._td_fn_cache: tuple[date, Callable[[date], bool]] | None = None

        # Pending disk persistence buffers (throttled every _FLUSH_INTERVAL_S)
        self._pending_daily: dict[date, dict[str, dict[str, Any]]] = {}
        self._pending_enriched: dict[date, pl.DataFrame] = {}
        self._last_flush_mono: float = 0.0

        # Runtime status snapshot
        self._status: dict[str, Any] = {
            "session_state": "disabled",
            "next_open": None,
            "subscribed_count": 0,
            "candidate_count": 0,
            "limit": preferences.get_futures_subscribe_limit(),
            "truncated": False,
            "degraded_reason": None,
            "last_update": None,
            "provider_name": "",
            "provider_usable": False,
        }

    # ── Lifecycle ────────────────────────────────────────────

    def apply_config(self) -> None:
        """Start or stop the worker thread according to ``futures_realtime_enabled`` preference."""
        enabled = preferences.get_futures_realtime_enabled()
        if enabled:
            self.start()
        else:
            self.stop()

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._poll_loop,
                name="futures-quote-worker",
                daemon=True,
            )
            self._thread.start()
        logger.info("期货实时行情 worker 已启动")

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._running = False
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        self._flush_pending_to_disk_if_needed(force=True)
        self._set_status(
            session_state="disabled",
            next_open=None,
            subscribed_count=0,
            candidate_count=0,
            truncated=False,
            degraded_reason=None,
        )
        logger.info("期货实时行情 worker 已停止")

    def status(self) -> dict[str, Any]:
        enabled = preferences.get_futures_realtime_enabled()
        interval_s = preferences.get_futures_realtime_interval()
        subscribe_main = preferences.get_futures_subscribe_main_contracts()
        limit = preferences.get_futures_subscribe_limit()
        provider_name = preferences.get_futures_realtime_provider()
        with self._lock:
            st = dict(self._status)
            running = self._running

        state = st["session_state"] if enabled else "disabled"
        provider_usable = st["provider_usable"]
        if not enabled:
            provider_usable = self._resolve_provider(provider_name) is not None
        return {
            "enabled": enabled,
            "running": running,
            "session_state": state,
            "active_session_label": _SESSION_LABELS.get(state, state),
            "next_open": st["next_open"] if enabled else None,
            "subscribed_count": st["subscribed_count"] if enabled else 0,
            "candidate_count": st["candidate_count"] if enabled else 0,
            "limit": limit,
            "truncated": st["truncated"] if enabled else False,
            "degraded_reason": st["degraded_reason"] if enabled else None,
            "last_update": st["last_update"],
            "provider_name": provider_name,
            "provider_usable": provider_usable,
            "interval_s": interval_s,
            "subscribe_main_contracts": subscribe_main,
        }

    def get_latest_quotes(self) -> dict[str, dict[str, Any]]:
        """Return the current immutable-by-convention snapshot map."""
        return self._latest_quotes

    def get_latest_quote(self, symbol: str) -> dict[str, Any] | None:
        return self._latest_quotes.get(symbol.strip().upper())

    def invalidate_caches(self) -> None:
        with self._lock:
            self._prev_day_cache = None
            self._td_fn_cache = None

    # ── Polling loop ─────────────────────────────────────────

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                now_bj = self._now_fn()
                self._poll_once(now_bj)
            except Exception:
                logger.exception("期货实时行情轮询循环异常（已隔离）")

            with self._lock:
                state = self._status.get("session_state", "disabled")
            if state == "unavailable":
                wait_s = _UNAVAILABLE_SLEEP_S
            elif state == "closed":
                wait_s = _CLOSED_SLEEP_S
            else:
                wait_s = preferences.get_futures_realtime_interval()
            self._stop_event.wait(timeout=wait_s)

    def _poll_once(self, now_bj: datetime) -> bool:
        """Execute one polling round; return True when new quotes were merged and broadcast."""
        provider_name = preferences.get_futures_realtime_provider()
        provider = self._resolve_provider(provider_name)
        limit = preferences.get_futures_subscribe_limit()
        if provider is None:
            self._set_status(
                session_state="unavailable",
                next_open=None,
                provider_name=provider_name,
                provider_usable=False,
                subscribed_count=0,
                candidate_count=0,
                limit=limit,
                truncated=False,
                degraded_reason=None,
            )
            return False

        is_td_fn = self._get_trading_day_fn_cached(now_bj.date())
        session_state, active_profiles = active_profiles_at(now_bj, is_trading_day_fn=is_td_fn)
        if session_state == "closed":
            self._flush_pending_to_disk_if_needed(force=True)
            self._set_status(
                session_state="closed",
                next_open=next_open_label(now_bj, is_trading_day_fn=is_td_fn),
                provider_name=provider_name,
                provider_usable=True,
                subscribed_count=0,
                candidate_count=0,
                limit=limit,
                truncated=False,
                degraded_reason=None,
            )
            return False

        plan, specs_df = self._build_current_plan(active_profiles, limit=limit)
        if not plan.symbols:
            self._set_status(
                session_state=session_state,
                next_open=None,
                provider_name=provider_name,
                provider_usable=True,
                subscribed_count=0,
                candidate_count=0,
                limit=limit,
                truncated=False,
                degraded_reason=None,
            )
            return False

        # Network fetch strictly outside locks
        try:
            raw_records = provider.get_futures_realtime(plan.symbols)
            if raw_records is None:
                raise RuntimeError("provider returned None")
        except Exception as exc:  # noqa: BLE001
            logger.warning("期货实时行情拉取失败（保留上次有效快照）: %s", type(exc).__name__)
            self._set_status(
                session_state="degraded",
                next_open=None,
                provider_name=provider_name,
                provider_usable=True,
                subscribed_count=len(plan.symbols),
                candidate_count=plan.candidate_count,
                limit=plan.limit,
                truncated=plan.truncated,
                degraded_reason=f"{type(exc).__name__}: {str(exc)[:120]}",
            )
            return False

        now_ms = int(now_bj.replace(tzinfo=_BJ_TZ).timestamp() * 1000)
        authoritative_td = resolve_trading_date(now_bj, is_trading_day_fn=is_td_fn)
        daily_rows = self._normalize_live_rows(
            raw_records, authoritative_td=authoritative_td, quote_ts=now_ms
        )
        if not daily_rows:
            self._set_status(
                session_state=session_state,
                next_open=None,
                provider_name=provider_name,
                provider_usable=True,
                subscribed_count=len(plan.symbols),
                candidate_count=plan.candidate_count,
                limit=plan.limit,
                truncated=plan.truncated,
                degraded_reason=None,
            )
            return False

        daily_df = pl.DataFrame(daily_rows, schema=FUTURES_DAILY_STORAGE_SCHEMA)
        prev_day_df = self._get_prev_day_frame(authoritative_td)
        enriched_df, degraded_syms = compute_futures_enriched_incremental(
            daily_df, prev_day_df=prev_day_df, instruments_df=specs_df
        )

        self._atomic_merge_snapshot(
            enriched_df, prev_day_df=prev_day_df, degraded_syms=degraded_syms
        )
        self._persist_live_frames(daily_rows, enriched_df, force=False)

        self._set_status(
            session_state=session_state,
            next_open=None,
            provider_name=provider_name,
            provider_usable=True,
            subscribed_count=len(plan.symbols),
            candidate_count=plan.candidate_count,
            limit=plan.limit,
            truncated=plan.truncated,
            degraded_reason=None,
            last_update=now_ms,
        )
        self._on_updated()
        if self._on_snapshot is not None:
            try:
                self._on_snapshot(enriched_df, authoritative_td, set(degraded_syms))
            except Exception:
                logger.exception("期货实时快照监控回调异常（已隔离）")
        return True

    # ── Helpers ──────────────────────────────────────────────

    def _set_status(self, **kwargs: Any) -> None:
        with self._lock:
            self._status.update(kwargs)

    def _get_trading_day_fn_cached(self, today_cal: date) -> Callable[[date], bool]:
        with self._lock:
            cached = self._td_fn_cache
        if cached is not None and cached[0] == today_cal:
            return cached[1]
        repo = self._get_repo()
        known_days: list[date] = []
        if repo is not None and hasattr(repo, "get_trading_dates"):
            try:
                known_days = repo.get_trading_dates()
            except Exception:  # noqa: BLE001
                known_days = []
        fn = build_unbounded_trading_day_fn(known_days)
        with self._lock:
            self._td_fn_cache = (today_cal, fn)
        return fn

    def _build_current_plan(
        self,
        active_profiles: frozenset[SessionProfile],
        *,
        limit: int,
    ) -> tuple[SubscriptionPlan, pl.DataFrame]:
        repo = self._get_repo()
        specs_df = repo.get_futures_instruments() if repo is not None else pl.DataFrame()
        profile_map: dict[str, SessionProfile] = {}
        main_symbols: list[str] = []

        if not specs_df.is_empty():
            for row in specs_df.select(["symbol", "contract_type", "session_profile"]).to_dicts():
                sym = str(row.get("symbol") or "").strip().upper()
                if not sym:
                    continue
                raw_prof = row.get("session_profile")
                if raw_prof:
                    with suppress(ValueError):
                        profile_map[sym] = SessionProfile(str(raw_prof))
                if row.get("contract_type") == "main":
                    main_symbols.append(sym)
            main_symbols.sort()

        focus_symbols = self._quote_demand.focus_futures_symbols()
        try:
            if hasattr(watchlist, "list_futures_symbols"):
                wl_symbols = watchlist.list_futures_symbols()
            else:
                wl_symbols = [
                    r["symbol"]
                    for r in watchlist.list_symbols()
                    if r.get("symbol") and is_futures_symbol(r["symbol"])
                ]
        except Exception:  # noqa: BLE001
            wl_symbols = []

        include_main = preferences.get_futures_subscribe_main_contracts()
        plan = build_subscription_pool(
            focus_symbols=focus_symbols,
            watchlist_symbols=wl_symbols,
            main_symbols=main_symbols,
            include_main=include_main,
            active_profiles=active_profiles,
            profile_map=profile_map,
            limit=limit,
        )
        return plan, specs_df

    def _normalize_live_rows(
        self,
        raw_records: list[dict[str, Any]],
        *,
        authoritative_td: date,
        quote_ts: int,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for rec in raw_records:
            if not isinstance(rec, dict):
                continue
            raw_sym = str(rec.get("symbol") or "").strip()
            if not raw_sym:
                continue
            try:
                sym = normalize_futures_symbol(raw_sym)
            except ValueError:
                logger.debug("跳过非法期货合约代码: %r", raw_sym)
                continue

            last_price = _finite_float(rec.get("last_price"))
            if last_price is None:
                last_price = _finite_float(rec.get("close"))
            if last_price is None or last_price <= 0:
                logger.debug("跳过无效价格期货快照: %s (%r)", sym, rec.get("last_price"))
                continue

            rec_td = _parse_date(rec.get("trading_date") or rec.get("date"))
            # Server authoritative_td protects completed previous day from stale natural-date feeds (P2-2)
            td = rec_td if (rec_td is not None and rec_td >= authoritative_td) else authoritative_td

            open_p = _finite_float(rec.get("open"))
            high_p = _finite_float(rec.get("high"))
            low_p = _finite_float(rec.get("low"))
            if open_p is None or open_p <= 0:
                open_p = last_price
            if high_p is None or high_p <= 0:
                high_p = max(open_p, last_price)
            if low_p is None or low_p <= 0:
                low_p = min(open_p, last_price)

            vol = _finite_float(rec.get("volume"))
            amt = _finite_float(rec.get("amount"))
            oi = _finite_float(rec.get("open_interest"))
            pre_settle = _finite_float(rec.get("pre_settlement"))
            rec_ts = rec.get("quote_ts")
            ts_val = int(rec_ts) if isinstance(rec_ts, (int, float)) and rec_ts > 0 else quote_ts

            rows.append({
                "symbol": sym,
                "date": td,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": last_price,
                "volume": vol if (vol is not None and vol >= 0) else 0.0,
                "amount": amt if (amt is not None and amt >= 0) else None,
                "quote_ts": ts_val,
                "open_interest": oi if (oi is not None and oi >= 0) else None,
                # Intraday/night session MUST keep settlement_price as None (BR-01 / D3)
                "settlement_price": None,
                "pre_settlement": pre_settle if (pre_settle is not None and pre_settle > 0) else None,
            })
        return rows

    def _get_prev_day_frame(self, trading_date: date) -> pl.DataFrame:
        with self._lock:
            cached = self._prev_day_cache
        if cached is not None and cached[0] == trading_date:
            return cached[1]

        repo = self._get_repo()
        empty = pl.DataFrame(
            schema={
                "symbol": pl.Utf8,
                "prev_close": pl.Float64,
                "prev_open_interest": pl.Float64,
            }
        )
        if repo is None:
            return empty
        try:
            hist = repo.get_futures_daily(end_date=trading_date)
            if hist.is_empty():
                prev_df = empty
            else:
                before = hist.filter(pl.col("date") < trading_date)
                if before.is_empty():
                    prev_df = empty
                else:
                    prev_df = (
                        before.sort(["symbol", "date"])
                        .group_by("symbol", maintain_order=False)
                        .last()
                        .select([
                            pl.col("symbol"),
                            pl.col("close").cast(pl.Float64).alias("prev_close"),
                            pl.col("open_interest").cast(pl.Float64).alias("prev_open_interest"),
                        ])
                    )
        except Exception:  # noqa: BLE001
            logger.debug("加载期货前一交易日缓存失败", exc_info=True)
            prev_df = empty

        with self._lock:
            self._prev_day_cache = (trading_date, prev_df)
        return prev_df

    def _atomic_merge_snapshot(
        self,
        enriched_df: pl.DataFrame,
        *,
        prev_day_df: pl.DataFrame,
        degraded_syms: set[str],
    ) -> None:
        prev_close_map: dict[str, float | None] = {}
        if not prev_day_df.is_empty():
            for row in prev_day_df.select(["symbol", "prev_close"]).to_dicts():
                prev_close_map[row["symbol"]] = row["prev_close"]

        merged = dict(self._latest_quotes)
        latest_td = self._latest_trading_date
        for row in enriched_df.to_dicts():
            sym = row["symbol"]
            td = row["date"]
            if latest_td is None or (td is not None and td > latest_td):
                latest_td = td
            last_price = row["close"]
            pre_settle = row["pre_settlement"]
            degraded = sym in degraded_syms
            base = pre_settle if (pre_settle is not None and pre_settle > 0) else prev_close_map.get(sym)
            change: float | None = None
            change_pct: float | None = None
            if last_price is not None and base is not None and base > 0:
                change = last_price - base
                change_pct = change / base  # Decimal ratio (e.g. 0.025 == 2.5%)

            merged[sym] = {
                "symbol": sym,
                "trading_date": td.isoformat() if isinstance(td, date) else str(td),
                "last_price": last_price,
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": last_price,
                "volume": row["volume"],
                "amount": row["amount"],
                "open_interest": row["open_interest"],
                "oi_change": row["oi_change"],
                "settlement_price": row["settlement_price"],
                "pre_settlement": pre_settle,
                "prev_close": prev_close_map.get(sym),
                "pre_settlement_degraded": degraded,
                "limit_up_price": row["limit_up_price"],
                "limit_down_price": row["limit_down_price"],
                "change": change,
                "change_pct": change_pct,
                "quote_ts": row["quote_ts"],
            }

        # Atomic reference swap
        self._latest_quotes = merged
        self._latest_trading_date = latest_td

    def _persist_live_frames(
        self,
        daily_rows: list[dict[str, Any]],
        enriched_df: pl.DataFrame,
        *,
        force: bool,
    ) -> None:
        with self._lock:
            for row in daily_rows:
                td = row["date"]
                bucket = self._pending_daily.setdefault(td, {})
                bucket[row["symbol"]] = row
            for part_key, part_df in enriched_df.partition_by("date", as_dict=True).items():
                td = part_key[0] if isinstance(part_key, tuple) else part_key
                existing = self._pending_enriched.get(td)
                if existing is None:
                    self._pending_enriched[td] = part_df
                else:
                    self._pending_enriched[td] = (
                        pl.concat([existing, part_df], how="vertical")
                        .unique(subset=["symbol", "date"], keep="last")
                    )

        self._flush_pending_to_disk_if_needed(force=force)

    def _flush_pending_to_disk_if_needed(self, *, force: bool = False) -> None:
        now_mono = time.monotonic()
        with self._lock:
            if not self._pending_daily and not self._pending_enriched:
                return
            if not force and (now_mono - self._last_flush_mono) < _FLUSH_INTERVAL_S:
                return
            daily_batches = self._pending_daily
            enriched_batches = self._pending_enriched
            self._pending_daily = {}
            self._pending_enriched = {}
            self._last_flush_mono = now_mono

        repo = self._get_repo()
        if repo is None:
            return
        try:
            all_daily_rows = [row for bucket in daily_batches.values() for row in bucket.values()]
            if all_daily_rows:
                repo.upsert_futures_daily(
                    pl.DataFrame(all_daily_rows, schema=FUTURES_DAILY_STORAGE_SCHEMA)
                )
            if enriched_batches:
                all_enriched = pl.concat(list(enriched_batches.values()), how="vertical")
                repo.save_futures_enriched(all_enriched)
        except Exception:  # noqa: BLE001
            logger.warning("期货实时快照落盘失败（内存快照不受影响）", exc_info=True)
