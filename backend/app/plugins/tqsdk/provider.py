"""TqSdk (free tier) China futures data source provider."""
from __future__ import annotations

import importlib.util
import math
import threading
import time as time_mod
from collections.abc import Callable
from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl

from app import secrets_store
from app.data_providers.base import ProviderRequestError
from app.futures.sessions import resolve_trading_date
from app.futures.specs import resolve_instrument_spec
from app.futures.symbols import from_tqsdk_symbol, to_tqsdk_symbol
from app.parquet import (
    FUTURES_DAILY_STORAGE_SCHEMA,
    FUTURES_INSTRUMENTS_SCHEMA,
    FUTURES_MINUTE_STORAGE_SCHEMA,
)
from app.plugins.tqsdk.worker import TqWorkerThread, TqWorkerTimeoutError

FREE_TIER_MAX_BARS = 8000
_BEIJING_TZ = ZoneInfo("Asia/Shanghai")
_PERIOD_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "60m": 3600,
}
_PERIOD_MINUTES: dict[str, int] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "60m": 60,
}


def availability() -> tuple[bool, str]:
    if importlib.util.find_spec("tqsdk") is None:
        return False, "未检测到 tqsdk 依赖，请先安装 tqsdk"
    user = secrets_store.get_env_backed_secret("tqsdk_user", "TQSDK_USER")
    pwd = secrets_store.get_env_backed_secret("tqsdk_password", "TQSDK_PASSWORD")
    if not user or not pwd:
        return False, "未配置快期账号或密码（可在下方表单填写，或配置 TQSDK_USER / TQSDK_PASSWORD）"
    return True, "ok"


def _default_tq_factory(user: str, pwd: str) -> Any:
    from tqsdk import TqApi, TqAuth

    return TqApi(auth=TqAuth(user, pwd))


def probe_credentials(
    values: dict[str, str],
    *,
    api_factory: Callable[[str, str], Any] | None = None,
    timeout: float = 15.0,
) -> tuple[bool, str]:
    """Validate KuaiQi credentials in an isolated short-lived worker thread."""
    if api_factory is None and importlib.util.find_spec("tqsdk") is None:
        return False, "未检测到 tqsdk 依赖，请先安装 tqsdk"
    user = (values.get("tqsdk_user") or "").strip()
    pwd = (values.get("tqsdk_password") or "").strip()
    if not user or not pwd:
        return False, "快期账号和密码不能为空"

    factory = (lambda: api_factory(user, pwd)) if api_factory is not None else (lambda: _default_tq_factory(user, pwd))
    worker: TqWorkerThread | None = None
    try:
        worker = TqWorkerThread(factory, startup_timeout=timeout)
        return True, "ok"
    except TqWorkerTimeoutError:
        return False, "连接天勤服务器超时，请检查网络后重试"
    except Exception as exc:  # noqa: BLE001
        return False, f"快期鉴权失败: {exc}"
    finally:
        if worker is not None:
            worker.close()


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _derive_margin_ratio(
    margin_amount: float | None,
    multiplier: float | None,
    pre_settlement: float | None,
    last_price: float | None,
) -> float | None:
    """Convert TqSdk ``Quote.margin`` (RMB/lot) into a decimal margin ratio in ``(0, 1]``."""
    if margin_amount is None or margin_amount <= 0 or multiplier is None or multiplier <= 0:
        return None
    base_price = (
        pre_settlement
        if pre_settlement is not None and pre_settlement > 0
        else (last_price if last_price is not None and last_price > 0 else None)
    )
    if base_price is None:
        return None
    ratio = margin_amount / (base_price * multiplier)
    return ratio if 0.0 < ratio <= 1.0 else None


def _pick_open_interest(rec: dict[str, Any]) -> float | None:
    raw = rec["close_oi"] if rec.get("close_oi") is not None else rec.get("open_interest")
    return _safe_float(raw)


def _ns_to_beijing_naive(ns: Any) -> datetime | None:
    val = _safe_float(ns)
    if val is None or val <= 0:
        return None
    sec = val / 1e9 if val >= 1e17 else (val / 1e3 if val >= 1e11 else val)
    return datetime.fromtimestamp(sec, tz=UTC).astimezone(_BEIJING_TZ).replace(tzinfo=None)


def _iter_kline_records(klines: Any) -> list[dict[str, Any]]:
    if klines is None:
        return []
    if hasattr(klines, "to_dict"):
        # pandas DataFrame or polars DataFrame
        try:
            return list(klines.to_dict("records"))  # type: ignore[arg-type]
        except TypeError:
            return list(klines.to_dicts())
    if isinstance(klines, list):
        return klines
    return []


class TqSdkProvider:
    """天勤量化（TqSdk 免费版）内置期货数据源 Provider。"""

    name = "tqsdk"
    _DATASETS = ("futures_instruments", "futures_daily", "futures_minute", "futures_realtime")

    def __init__(
        self,
        *,
        api_factory: Callable[[str, str], Any] | None = None,
        startup_timeout: float = 15.0,
        request_timeout: float = 30.0,
    ) -> None:
        self.config = SimpleNamespace(datasets={ds: {} for ds in self._DATASETS})
        self._api_factory = api_factory
        self._startup_timeout = startup_timeout
        self._request_timeout = request_timeout
        self._worker_lock = threading.Lock()
        self._worker: TqWorkerThread | None = None

    def _ensure_worker(self) -> TqWorkerThread:
        with self._worker_lock:
            if self._worker is None or not self._worker.is_alive:
                user = secrets_store.get_env_backed_secret("tqsdk_user", "TQSDK_USER")
                pwd = secrets_store.get_env_backed_secret("tqsdk_password", "TQSDK_PASSWORD")
                if not user or not pwd:
                    raise ProviderRequestError("天勤快期账号或密码未配置")
                factory = (
                    (lambda: self._api_factory(user, pwd))
                    if self._api_factory is not None
                    else (lambda: _default_tq_factory(user, pwd))
                )
                self._worker = TqWorkerThread(factory, startup_timeout=self._startup_timeout)
            return self._worker

    def _run_on_worker(self, fn: Callable[[Any], Any], *, timeout: float | None = None) -> Any:
        eff_timeout = self._request_timeout if timeout is None else timeout
        try:
            return self._ensure_worker().call(fn, timeout=eff_timeout)
        except TqWorkerTimeoutError as exc:
            self.close()
            raise ProviderRequestError(str(exc)) from exc
        except ProviderRequestError:
            raise
        except Exception as exc:
            self.close()
            raise ProviderRequestError(f"天勤数据请求失败（不自动切换其他源）: {exc}") from exc

    @staticmethod
    def _estimate_bars(start_dt: datetime, end_dt: datetime, period: str) -> int:
        days = max((end_dt.date() - start_dt.date()).days + 1, 1)
        trading_days = max(int(days * 5 / 7) + 1, 1)
        if period == "daily":
            return trading_days
        return trading_days * max(600 // _PERIOD_MINUTES[period], 1)

    def get_futures_instruments(self, symbols: list[str] | None = None) -> pl.DataFrame:
        return self._run_on_worker(lambda api: self._fetch_instruments(api, symbols))

    def get_futures_daily(
        self,
        symbols: list[str],
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pl.DataFrame:
        if not symbols:
            return pl.DataFrame(schema=FUTURES_DAILY_STORAGE_SCHEMA)
        if start_date and end_date:
            est = self._estimate_bars(
                datetime.combine(start_date, time.min),
                datetime.combine(end_date, time.max),
                "daily",
            )
            if est > FREE_TIER_MAX_BARS:
                raise ProviderRequestError(
                    f"天勤免费版单合约最多约 {FREE_TIER_MAX_BARS} 根 K 线，请求区间超出免费版深度；"
                    "请使用「离线历史数据导入」或将期货日K路由至 AkShare"
                )
        return self._run_on_worker(lambda api: self._fetch_daily(api, symbols, start_date, end_date))

    def get_futures_minute(
        self,
        symbols: list[str],
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        *,
        period: str = "1m",
    ) -> pl.DataFrame:
        if period not in _PERIOD_SECONDS:
            raise ValueError(f"Unsupported futures minute period: {period!r}")
        if not symbols:
            return pl.DataFrame(schema=FUTURES_MINUTE_STORAGE_SCHEMA)
        if start_dt and end_dt and self._estimate_bars(start_dt, end_dt, period) > FREE_TIER_MAX_BARS:
            raise ProviderRequestError(
                f"天勤免费版单合约最多约 {FREE_TIER_MAX_BARS} 根 {period} K 线，请求区间超出免费版深度；"
                "请改选更大周期（15m/60m）或使用「离线历史数据导入」"
            )
        return self._run_on_worker(lambda api: self._fetch_minute(api, symbols, start_dt, end_dt, period))

    def get_futures_realtime(self, symbols: list[str]) -> list[dict[str, Any]]:
        if not symbols:
            return []
        return self._run_on_worker(lambda api: self._fetch_realtime(api, symbols), timeout=15.0)

    def _fetch_instruments(self, api: Any, symbols: list[str] | None) -> pl.DataFrame:
        if symbols:
            tq_syms = [to_tqsdk_symbol(s) for s in symbols]
        else:
            tq_syms = list(api.query_quotes(ins_class="FUTURE"))
        if not tq_syms:
            return pl.DataFrame(schema=FUTURES_INSTRUMENTS_SCHEMA)

        now_ts = int(time_mod.time())
        rows: list[dict[str, Any]] = []
        for tq_sym in tq_syms:
            try:
                canon = from_tqsdk_symbol(tq_sym)
            except ValueError:
                continue
            q = api.get_quote(tq_sym)
            exp_dt = _ns_to_beijing_naive(getattr(q, "expire_datetime", None))
            underlying_raw = getattr(q, "underlying_symbol", None)
            underlying = None
            if underlying_raw:
                try:
                    underlying = from_tqsdk_symbol(str(underlying_raw))
                except ValueError:
                    underlying = None
            multiplier = _safe_float(getattr(q, "volume_multiple", None))
            margin_ratio = _derive_margin_ratio(
                _safe_float(getattr(q, "margin", None)),
                multiplier,
                _safe_float(getattr(q, "pre_settlement", None)),
                _safe_float(getattr(q, "last_price", None)),
            )
            spec = resolve_instrument_spec(
                canon,
                synced={
                    "name": getattr(q, "instrument_name", None) or None,
                    "multiplier": multiplier,
                    "price_tick": _safe_float(getattr(q, "price_tick", None)),
                    "margin_ratio": margin_ratio,
                    "expire_date": exp_dt.date() if exp_dt else None,
                    "underlying_symbol": underlying,
                    "updated_at": now_ts,
                },
            )
            rows.append(spec.to_dict())
        if not rows:
            return pl.DataFrame(schema=FUTURES_INSTRUMENTS_SCHEMA)
        return pl.DataFrame(rows, schema=FUTURES_INSTRUMENTS_SCHEMA).sort("symbol")

    def _fetch_daily(
        self,
        api: Any,
        symbols: list[str],
        start_date: date | None,
        end_date: date | None,
    ) -> pl.DataFrame:
        rows: list[dict[str, Any]] = []
        for sym in symbols:
            tq_sym = to_tqsdk_symbol(sym)
            canon = from_tqsdk_symbol(tq_sym)
            est_len = (
                min(
                    max(
                        self._estimate_bars(
                            datetime.combine(start_date, time.min),
                            datetime.combine(end_date, time.max),
                            "daily",
                        )
                        + 10,
                        200,
                    ),
                    FREE_TIER_MAX_BARS,
                )
                if start_date and end_date
                else 500
            )
            klines = api.get_kline_serial(tq_sym, 86400, data_length=est_len)
            for rec in _iter_kline_records(klines):
                dt_bj = _ns_to_beijing_naive(rec.get("datetime"))
                if dt_bj is None:
                    continue
                d_val = dt_bj.date()
                if start_date and d_val < start_date:
                    continue
                if end_date and d_val > end_date:
                    continue
                o = _safe_float(rec.get("open"))
                h = _safe_float(rec.get("high"))
                lo = _safe_float(rec.get("low"))
                c = _safe_float(rec.get("close"))
                v = _safe_float(rec.get("volume"))
                if o is None or h is None or lo is None or c is None or v is None or c <= 0:
                    continue
                rows.append(
                    {
                        "symbol": canon,
                        "date": d_val,
                        "open": o,
                        "high": h,
                        "low": lo,
                        "close": c,
                        "volume": v,
                        "amount": _safe_float(rec.get("amount")),
                        "open_interest": _pick_open_interest(rec),
                        "settlement_price": _safe_float(rec.get("settlement_price")),
                        "pre_settlement": _safe_float(rec.get("pre_settlement")),
                    }
                )
        if not rows:
            return pl.DataFrame(schema=FUTURES_DAILY_STORAGE_SCHEMA)
        return (
            pl.DataFrame(rows, schema=FUTURES_DAILY_STORAGE_SCHEMA)
            .unique(subset=["symbol", "date"], keep="last")
            .sort(["symbol", "date"])
        )

    def _fetch_minute(
        self,
        api: Any,
        symbols: list[str],
        start_dt: datetime | None,
        end_dt: datetime | None,
        period: str,
    ) -> pl.DataFrame:
        dur_s = _PERIOD_SECONDS[period]
        rows: list[dict[str, Any]] = []
        for sym in symbols:
            tq_sym = to_tqsdk_symbol(sym)
            canon = from_tqsdk_symbol(tq_sym)
            est_len = (
                min(max(self._estimate_bars(start_dt, end_dt, period) + 20, 200), FREE_TIER_MAX_BARS)
                if start_dt and end_dt
                else 1000
            )
            klines = api.get_kline_serial(tq_sym, dur_s, data_length=est_len)
            for rec in _iter_kline_records(klines):
                dt_bj = _ns_to_beijing_naive(rec.get("datetime"))
                if dt_bj is None:
                    continue
                if start_dt and dt_bj < start_dt:
                    continue
                if end_dt and dt_bj > end_dt:
                    continue
                try:
                    td = resolve_trading_date(dt_bj)
                except ValueError:
                    continue
                o = _safe_float(rec.get("open"))
                h = _safe_float(rec.get("high"))
                lo = _safe_float(rec.get("low"))
                c = _safe_float(rec.get("close"))
                v = _safe_float(rec.get("volume"))
                if o is None or h is None or lo is None or c is None or v is None or c <= 0:
                    continue
                rows.append(
                    {
                        "symbol": canon,
                        "datetime": dt_bj,
                        "trading_date": td,
                        "open": o,
                        "high": h,
                        "low": lo,
                        "close": c,
                        "volume": v,
                        "amount": _safe_float(rec.get("amount")),
                        "open_interest": _pick_open_interest(rec),
                    }
                )
        if not rows:
            return pl.DataFrame(schema=FUTURES_MINUTE_STORAGE_SCHEMA)
        return (
            pl.DataFrame(rows, schema=FUTURES_MINUTE_STORAGE_SCHEMA)
            .unique(subset=["symbol", "datetime"], keep="last")
            .sort(["symbol", "datetime"])
        )

    def _fetch_realtime(self, api: Any, symbols: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for sym in symbols:
            tq_sym = to_tqsdk_symbol(sym)
            canon = from_tqsdk_symbol(tq_sym)
            q = api.get_quote(tq_sym)
            last_price = _safe_float(getattr(q, "last_price", None))
            pre_settle = _safe_float(getattr(q, "pre_settlement", None))
            change_pct = (
                (last_price - pre_settle) / pre_settle
                if last_price is not None and pre_settle is not None and pre_settle > 0
                else None
            )
            out.append(
                {
                    "symbol": canon,
                    "last_price": last_price,
                    "open": _safe_float(getattr(q, "open", None)),
                    "high": _safe_float(getattr(q, "highest", None)),
                    "low": _safe_float(getattr(q, "lowest", None)),
                    "volume": _safe_float(getattr(q, "volume", None)),
                    "open_interest": _safe_float(getattr(q, "open_interest", None)),
                    "pre_settlement": pre_settle,
                    "settlement_price": _safe_float(getattr(q, "settlement", None)),
                    "upper_limit": _safe_float(getattr(q, "upper_limit", None)),
                    "lower_limit": _safe_float(getattr(q, "lower_limit", None)),
                    "change_pct": change_pct,
                }
            )
        return out

    def close(self) -> None:
        with self._worker_lock:
            if self._worker is not None:
                self._worker.close()
                self._worker = None
