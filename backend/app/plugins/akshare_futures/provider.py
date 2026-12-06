"""AkShare China futures provider (daily bars, main continuous daily, basic instruments)."""
from __future__ import annotations

import importlib.util
import math
import time
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

import polars as pl

from app.data_providers.base import ProviderRequestError
from app.futures.specs import resolve_instrument_spec
from app.futures.symbols import (
    FUTURES_EXCHANGES,
    from_akshare_symbol,
    parse_futures_symbol,
    to_akshare_symbol,
)
from app.parquet import FUTURES_DAILY_STORAGE_SCHEMA, FUTURES_INSTRUMENTS_SCHEMA

_EXCHANGE_ALIAS: dict[str, str] = {
    "SHFE": "SHFE",
    "上期所": "SHFE",
    "上海期货交易所": "SHFE",
    "DCE": "DCE",
    "大商所": "DCE",
    "大连商品交易所": "DCE",
    "CZCE": "CZCE",
    "郑商所": "CZCE",
    "郑州商品交易所": "CZCE",
    "INE": "INE",
    "能源中心": "INE",
    "上海国际能源交易中心": "INE",
    "GFEX": "GFEX",
    "广期所": "GFEX",
    "广州期货交易所": "GFEX",
    "CFFEX": "CFFEX",
    "中金所": "CFFEX",
    "中国金融期货交易所": "CFFEX",
}


def availability() -> tuple[bool, str]:
    if importlib.util.find_spec("akshare") is None:
        return False, "未检测到 akshare 依赖，请先安装 akshare"
    return True, "ok"


def _safe_float(val: Any) -> float | None:
    if val is None or (isinstance(val, str) and not val.strip()):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _parse_ak_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text:
        return None
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    try:
        return date.fromisoformat(text[:10].replace("/", "-"))
    except ValueError:
        return None


def _to_records(obj: Any) -> list[dict[str, Any]]:
    if obj is None:
        return []
    if hasattr(obj, "to_dict"):
        try:
            return list(obj.to_dict("records"))  # pandas DataFrame
        except TypeError:
            return list(obj.to_dicts())  # polars DataFrame
    if isinstance(obj, list):
        return obj
    return []


def _pick(rec: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in rec and rec[k] is not None:
            return rec[k]
    return None


def _normalize_ak_daily_df(
    raw_df: Any,
    canonical_symbol: str,
    start_date: date | None,
    end_date: date | None,
) -> pl.DataFrame:
    """Normalize AkShare daily DataFrame; compute ``pre_settlement`` BEFORE date slicing."""
    records = _to_records(raw_df)
    if not records:
        return pl.DataFrame(schema=FUTURES_DAILY_STORAGE_SCHEMA)

    rows: list[dict[str, Any]] = []
    for rec in records:
        d_val = _parse_ak_date(_pick(rec, "date", "日期", "trade_date"))
        if d_val is None:
            continue
        o = _safe_float(_pick(rec, "open", "开盘价", "开盘"))
        h = _safe_float(_pick(rec, "high", "最高价", "最高"))
        lo = _safe_float(_pick(rec, "low", "最低价", "最低"))
        c = _safe_float(_pick(rec, "close", "收盘价", "收盘"))
        v = _safe_float(_pick(rec, "volume", "成交量", "vol"))
        if o is None or h is None or lo is None or c is None or v is None or c <= 0:
            continue
        settle = _safe_float(_pick(rec, "settle", "settlement_price", "动态结算价", "结算价"))
        oi = _safe_float(_pick(rec, "hold", "open_interest", "持仓量"))
        amt = _safe_float(_pick(rec, "amount", "成交额"))
        rows.append(
            {
                "symbol": canonical_symbol,
                "date": d_val,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": v,
                "amount": amt,
                "open_interest": oi,
                "settlement_price": settle,
                "pre_settlement": None,
            }
        )

    if not rows:
        return pl.DataFrame(schema=FUTURES_DAILY_STORAGE_SCHEMA)

    df = (
        pl.DataFrame(rows, schema=FUTURES_DAILY_STORAGE_SCHEMA)
        .unique(subset=["symbol", "date"], keep="last")
        .sort("date")
    )
    # Compute pre_settlement on full ascending history BEFORE [start_date, end_date] slicing
    df = df.with_columns(pl.col("settlement_price").shift(1).alias("pre_settlement"))

    if start_date is not None:
        df = df.filter(pl.col("date") >= start_date)
    if end_date is not None:
        df = df.filter(pl.col("date") <= end_date)
    return df.select(list(FUTURES_DAILY_STORAGE_SCHEMA.keys()))


class AkShareFuturesProvider:
    """AkShare 免账号中国期货数据源 Provider。"""

    name = "akshare_futures"

    def __init__(self, *, ak_module: Any | None = None) -> None:
        self.config = SimpleNamespace(
            datasets={"futures_daily": {}, "futures_instruments": {}}
        )
        self._ak_module = ak_module

    def _ak(self) -> Any:
        if self._ak_module is not None:
            return self._ak_module
        try:
            import akshare as ak
        except ImportError as exc:
            raise ProviderRequestError("未检测到 akshare 依赖，请先安装 akshare") from exc
        return ak

    def get_futures_daily(
        self,
        symbols: list[str],
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pl.DataFrame:
        if not symbols:
            return pl.DataFrame(schema=FUTURES_DAILY_STORAGE_SCHEMA)
        ak = self._ak()
        frames: list[pl.DataFrame] = []
        errors: list[str] = []

        for sym in symbols:
            parsed = parse_futures_symbol(sym)
            try:
                ak_sym = to_akshare_symbol(parsed.symbol)  # 999 index raises ValueError
            except ValueError as exc:
                raise ProviderRequestError(str(exc)) from exc
            try:
                raw = (
                    ak.futures_main_sina(symbol=ak_sym)
                    if parsed.contract_type == "main"
                    else ak.futures_zh_daily_sina(symbol=ak_sym)
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{parsed.symbol}: {exc}")
                continue
            norm = _normalize_ak_daily_df(raw, parsed.symbol, start_date, end_date)
            if not norm.is_empty():
                frames.append(norm)

        if not frames:
            detail = "; ".join(errors[:3]) if errors else "上游返回空数据"
            raise ProviderRequestError(f"AkShare 期货日K拉取失败（不自动切换其他源）: {detail}")
        return pl.concat(frames, how="vertical").sort(["symbol", "date"])

    def get_futures_instruments(self, symbols: list[str] | None = None) -> pl.DataFrame:
        ak = self._ak()
        try:
            raw = ak.futures_display_main_sina()
        except Exception as exc:
            raise ProviderRequestError(f"AkShare 期货合约维表拉取失败（不自动切换其他源）: {exc}") from exc

        records = _to_records(raw)
        if not records:
            raise ProviderRequestError("AkShare 期货合约维表返回空数据（不自动切换其他源）")

        target_set = {parse_futures_symbol(s).symbol for s in symbols} if symbols else None
        now_ts = int(time.time())
        rows: list[dict[str, Any]] = []
        for rec in records:
            raw_sym = str(_pick(rec, "symbol", "代码", "contract") or "").strip()
            ex_raw = str(_pick(rec, "exchange", "交易所") or "").strip()
            ex = _EXCHANGE_ALIAS.get(ex_raw.upper(), _EXCHANGE_ALIAS.get(ex_raw, ""))
            if not raw_sym or ex not in FUTURES_EXCHANGES:
                continue
            try:
                canon = from_akshare_symbol(raw_sym, exchange=ex)
            except ValueError:
                continue
            if target_set is not None and canon not in target_set:
                continue
            name_val = _pick(rec, "name", "名称", "品种")
            spec = resolve_instrument_spec(
                canon,
                synced={
                    "name": str(name_val).strip() if name_val else None,
                    "updated_at": now_ts,
                },
            )
            rows.append(spec.to_dict())

        if not rows:
            raise ProviderRequestError("AkShare 未解析出有效期货合约维表（不自动切换其他源）")
        return (
            pl.DataFrame(rows, schema=FUTURES_INSTRUMENTS_SCHEMA)
            .unique(subset=["symbol"], keep="last")
            .sort("symbol")
        )

    def close(self) -> None:
        pass
