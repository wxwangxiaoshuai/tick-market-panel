"""China futures API router (offline import, rollover derivation, sync, read queries)."""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

from app.api.auth import require_management
from app.data_providers.base import ProviderRequestError
from app.futures.offline_import import (
    MAX_WEB_UPLOAD_BYTES,
    OfflineImportValidationError,
    PayloadTooLargeError,
    apply_import,
    derive_rollover_from_daily,
    inspect_file,
    stage_upload,
)
from app.futures.specs import resolve_instrument_spec
from app.repository import ConflictPolicy, KlineRepository
from app.services.kline_sync import DailySourceUnavailableError, sync_futures

router = APIRouter(prefix="/api/futures", tags=["futures"])
_MANAGE = [Depends(require_management)]


def _repo_from_request(request: Request) -> KlineRepository:
    return request.app.state.repo


class ImportApplyIn(BaseModel):
    import_token: str | None = None
    local_path: str | None = None
    dataset_type: Literal["daily", "minute", "rollover"]
    period: str = "1m"
    preset: Literal["auto", "tqsdk", "standard"] = "auto"
    column_map: dict[str, str] = Field(default_factory=dict)
    conflict_policy: ConflictPolicy = "overwrite"


class RolloverDeriveIn(BaseModel):
    products: list[str] | None = None
    confirm_days: int = Field(default=2, ge=1, le=20)
    conflict_policy: ConflictPolicy = "overwrite"


class FuturesSyncIn(BaseModel):
    sync_type: Literal["instruments", "daily", "minute"]
    symbols: list[str] | None = None
    start_date: date | None = None
    end_date: date | None = None
    period: str = "1m"
    include_expired: bool = False


_OPT_FILE = File(None)


@router.post("/import/inspect", dependencies=_MANAGE)
async def inspect_futures_import(
    request: Request,
    dataset_type: str = Form(...),
    period: str = Form("1m"),
    preset: Literal["auto", "tqsdk", "standard"] = Form("auto"),
    column_map: str | None = Form(None),
    local_path: str | None = Form(None),
    file: UploadFile | None = _OPT_FILE,
) -> dict[str, Any]:
    repo = _repo_from_request(request)
    parsed_col_map: dict[str, str] | None = None
    if column_map:
        try:
            loaded = json.loads(column_map)
            if not isinstance(loaded, dict):
                raise ValueError("column_map must be a JSON object")
            parsed_col_map = {str(k): str(v) for k, v in loaded.items()}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"无效的 column_map JSON: {exc}") from None

    token: str | None = None
    filename: str | None = None
    if file is not None:
        # Read at most MAX_WEB_UPLOAD_BYTES + 1 to fail fast on oversized uploads
        content = await file.read(MAX_WEB_UPLOAD_BYTES + 1)
        if len(content) > MAX_WEB_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail="上传文件超过 50MB 限制，请使用命令行工具导入大文件",
            )
        filename = file.filename or "upload.csv"
        try:
            token, target_path = stage_upload(repo.store.data_dir, filename, content)
        except PayloadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    elif local_path:
        target_path = Path(local_path)
        filename = target_path.name
    else:
        raise HTTPException(status_code=400, detail="请上传文件或提供 local_path")

    try:
        return inspect_file(
            target_path,
            dataset_type=dataset_type,
            period=period,
            preset=preset,
            column_map=parsed_col_map,
            repo=repo,
            import_token=token,
            filename=filename,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/import/apply", dependencies=_MANAGE)
def apply_futures_import(request: Request, req: ImportApplyIn) -> dict[str, Any]:
    repo = _repo_from_request(request)
    try:
        return apply_import(
            repo,
            dataset_type=req.dataset_type,
            period=req.period,
            preset=req.preset,
            column_map=req.column_map or None,
            conflict_policy=req.conflict_policy,
            import_token=req.import_token,
            local_path=req.local_path,
        )
    except OfflineImportValidationError as exc:
        raise HTTPException(
            status_code=400,
            detail={"message": str(exc), "errors": exc.errors},
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/rollover/derive", dependencies=_MANAGE)
def derive_futures_rollover(request: Request, req: RolloverDeriveIn) -> dict[str, Any]:
    repo = _repo_from_request(request)
    try:
        return derive_rollover_from_daily(
            repo,
            products=req.products,
            confirm_days=req.confirm_days,
            conflict_policy=req.conflict_policy,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/sync", dependencies=_MANAGE)
def trigger_futures_sync(request: Request, req: FuturesSyncIn) -> dict[str, Any]:
    repo = _repo_from_request(request)
    try:
        return sync_futures(
            repo,
            sync_type=req.sync_type,
            symbols=req.symbols,
            start_date=req.start_date,
            end_date=req.end_date,
            period=req.period,
            include_expired=req.include_expired,
        )
    except (DailySourceUnavailableError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except ProviderRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


def _serialize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (v.isoformat() if isinstance(v, date | datetime) else v)
        for k, v in row.items()
    }


@router.get("/instruments")
def list_futures_instruments(
    request: Request,
    exchange: str | None = Query(None),
    product_id: str | None = Query(None),
    contract_type: str | None = Query(None),
) -> dict[str, Any]:
    repo = _repo_from_request(request)
    df = repo.get_futures_instruments()
    if df.is_empty():
        return {
            "items": [],
            "total": 0,
            "empty_hint": "本地尚无期货合约维表，请在「设置 → 数据源」配置期货合约维表源后同步。",
        }
    items: list[dict[str, Any]] = []
    ex_filter = exchange.strip().upper() if exchange else None
    prod_filter = product_id.strip().upper() if product_id else None
    type_filter = contract_type.strip().lower() if contract_type else None
    for row in df.to_dicts():
        spec = resolve_instrument_spec(str(row["symbol"]), synced=row)
        item = _serialize_row(spec.to_dict())
        if ex_filter and item["exchange"] != ex_filter:
            continue
        if prod_filter and item["product_id"] != prod_filter:
            continue
        if type_filter and item["contract_type"] != type_filter:
            continue
        items.append(item)
    return {"items": items, "total": len(items), "empty_hint": None}


@router.get("/rollover")
def list_futures_rollover(
    request: Request,
    main_symbol: str | None = Query(None),
) -> dict[str, Any]:
    repo = _repo_from_request(request)
    df = repo.get_futures_rollover(main_symbol=main_symbol.strip().upper() if main_symbol else None)
    if df.is_empty():
        return {
            "items": [],
            "total": 0,
            "empty_hint": "本地尚无主连换月表，请通过「离线历史数据导入」上传或点击「从日K推导主连换月表」。",
        }
    items = [_serialize_row(row) for row in df.to_dicts()]
    return {"items": items, "total": len(items), "empty_hint": None}


def _count_trading_days_to_expire(
    active_td: date,
    expire_date: date | None,
    is_td_fn,
) -> int | None:
    if expire_date is None:
        return None
    if expire_date <= active_td:
        return 0
    from datetime import timedelta

    count = 0
    cur = active_td + timedelta(days=1)
    # Guard upper bound at 10 years
    limit_days = min((expire_date - active_td).days, 3650)
    for _ in range(limit_days):
        if is_td_fn(cur):
            count += 1
        cur += timedelta(days=1)
    return count


def _build_futures_quote_context(request: Request) -> tuple[
    list[dict[str, Any]],
    date,
    int | None,
    dict[str, dict[str, Any]],
    set[str],
]:
    """Assemble merged futures quote rows from instruments, enriched/daily, live snapshots, rollover, and watchlist."""
    import polars as pl

    from app.futures.sessions import build_unbounded_trading_day_fn, resolve_active_trading_date
    from app.market_time import cn_now
    from app.services import watchlist

    repo = _repo_from_request(request)
    qs = getattr(request.app.state, "quote_service", None)

    is_td_fn = build_unbounded_trading_day_fn(repo.get_trading_dates())
    active_td = resolve_active_trading_date(cn_now(), is_trading_day_fn=is_td_fn)

    # 1. Instruments specs
    inst_df = repo.get_futures_instruments()
    spec_by_sym: dict[str, dict[str, Any]] = {}
    if not inst_df.is_empty():
        for row in inst_df.to_dicts():
            sym = str(row["symbol"]).strip().upper()
            spec = resolve_instrument_spec(sym, synced=row)
            spec_by_sym[sym] = spec.to_dict()

    # 2. Latest rollover mapping per main_symbol
    rollover_df = repo.get_futures_rollover()
    rollover_map: dict[str, str] = {}
    rollover_has: set[str] = set()
    if not rollover_df.is_empty():
        latest_ro = rollover_df.sort(["main_symbol", "trade_date"]).group_by("main_symbol").last()
        for row in latest_ro.to_dicts():
            ms = str(row["main_symbol"]).strip().upper()
            rollover_has.add(ms)
            if row.get("to_symbol"):
                rollover_map[ms] = str(row["to_symbol"]).strip().upper()

    # 3. Latest enriched/daily bars per symbol + prev_close fallback (prefer recent 30d window to avoid full-history scan)
    from datetime import timedelta

    recent_start = active_td - timedelta(days=30)
    hist_df = repo.get_futures_enriched(start_date=recent_start)
    if hist_df.is_empty():
        hist_df = repo.get_futures_daily(start_date=recent_start)
    if hist_df.is_empty():
        hist_df = repo.get_futures_enriched()
    if hist_df.is_empty():
        hist_df = repo.get_futures_daily()
    latest_bar_by_sym: dict[str, dict[str, Any]] = {}
    prev_close_by_sym: dict[str, float | None] = {}
    if not hist_df.is_empty():
        sorted_hist = hist_df.sort(["symbol", "date"]).with_columns(
            pl.col("close").shift(1).over("symbol").alias("_prev_close"),
        )
        last_rows = sorted_hist.group_by("symbol", maintain_order=False).last()
        for row in last_rows.to_dicts():
            sym = str(row["symbol"]).strip().upper()
            latest_bar_by_sym[sym] = row
            prev_close_by_sym[sym] = row.get("_prev_close")

    # 4. In-memory live snapshots from FuturesQuoteWorker
    live_map: dict[str, dict[str, Any]] = (
        qs.get_futures_latest_quotes() if qs is not None and hasattr(qs, "get_futures_latest_quotes") else {}
    )

    # 5. Watchlist membership
    wl_entries = watchlist.list_symbols()
    wl_groups_by_sym: dict[str, list[str]] = {}
    for entry in wl_entries:
        sym = str(entry.get("symbol") or "").strip().upper()
        if sym:
            wl_groups_by_sym[sym] = list(entry.get("group_ids") or [])

    all_syms = sorted(set(spec_by_sym.keys()) | set(latest_bar_by_sym.keys()) | set(live_map.keys()))
    rows: list[dict[str, Any]] = []
    max_as_of: int | None = None

    for sym in all_syms:
        spec = spec_by_sym.get(sym)
        if spec is None:
            try:
                spec = resolve_instrument_spec(sym).to_dict()
            except ValueError:
                continue

        bar = latest_bar_by_sym.get(sym)
        live = live_map.get(sym)
        # Prefer live snapshot if present and its trading_date >= bar date
        use_live = False
        if live is not None:
            bar_date = bar.get("date") if bar else None
            live_td_str = live.get("trading_date")
            if bar_date is None or (live_td_str and str(live_td_str) >= str(bar_date)):
                use_live = True

        src = live if use_live else bar
        last_price = (src.get("last_price") if use_live else src.get("close")) if src else None
        open_p = src.get("open") if src else None
        high_p = src.get("high") if src else None
        low_p = src.get("low") if src else None
        volume = src.get("volume") if src else None
        amount = src.get("amount") if src else None
        open_interest = src.get("open_interest") if src else None
        oi_change = src.get("oi_change") if src else None
        pre_settlement = src.get("pre_settlement") if src else None
        limit_up_price = src.get("limit_up_price") if src else None
        limit_down_price = src.get("limit_down_price") if src else None
        quote_ts = src.get("quote_ts") if src else None
        if isinstance(quote_ts, (int, float)) and quote_ts > 0:
            ts_int = int(quote_ts)
            if max_as_of is None or ts_int > max_as_of:
                max_as_of = ts_int

        if use_live and live is not None:
            change = live.get("change")
            change_pct = live.get("change_pct")
            pre_settlement_degraded = bool(live.get("pre_settlement_degraded"))
        else:
            prev_close = prev_close_by_sym.get(sym)
            has_pre = pre_settlement is not None and pre_settlement > 0
            pre_settlement_degraded = (not has_pre) and (prev_close is not None and prev_close > 0)
            base = pre_settlement if has_pre else (prev_close if pre_settlement_degraded else None)
            if last_price is not None and base is not None and base > 0:
                change = last_price - base
                change_pct = change / base  # Decimal ratio
            else:
                change = None
                change_pct = None

        ctype = spec.get("contract_type")
        expire_dt = spec.get("expire_date")
        if isinstance(expire_dt, str) and expire_dt:
            try:
                expire_dt = date.fromisoformat(expire_dt[:10])
            except ValueError:
                expire_dt = None
        days_to_expire = (
            _count_trading_days_to_expire(active_td, expire_dt, is_td_fn)
            if ctype == "contract"
            else None
        )
        underlying = rollover_map.get(sym) or spec.get("underlying_symbol")

        rows.append({
            "symbol": sym,
            "name": spec.get("name") or sym,
            "exchange": spec.get("exchange"),
            "product_id": spec.get("product_id"),
            "contract_type": ctype,
            "last_price": last_price,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "pre_settlement": pre_settlement,
            "pre_settlement_degraded": pre_settlement_degraded,
            "change": change,
            "change_pct": change_pct,
            "volume": volume,
            "amount": amount,
            "open_interest": open_interest,
            "oi_change": oi_change,
            "limit_up_price": limit_up_price,
            "limit_down_price": limit_down_price,
            "underlying_symbol": underlying,
            "multiplier": spec.get("multiplier"),
            "price_tick": spec.get("price_tick"),
            "margin_ratio": spec.get("margin_ratio"),
            "expire_date": expire_dt.isoformat() if isinstance(expire_dt, date) else None,
            "days_to_expire": days_to_expire,
            "session_profile": spec.get("session_profile"),
            "in_watchlist": sym in wl_groups_by_sym,
            "group_ids": wl_groups_by_sym.get(sym, []),
            "quote_ts": quote_ts,
        })

    return rows, active_td, max_as_of, spec_by_sym, rollover_has


@router.get("/quotes")
def list_futures_quotes(
    request: Request,
    exchange: str = Query("ALL", description="ALL | SHFE | DCE | CZCE | INE | GFEX | CFFEX"),
    scope: Literal["main", "all"] = Query("main"),
    q: str | None = Query(None),
    watchlist_only: bool = Query(False),
    group_id: str | None = Query(None),
) -> dict[str, Any]:
    rows, active_td, as_of, _specs, _rollover_has = _build_futures_quote_context(request)

    ex = exchange.strip().upper()
    if ex and ex != "ALL":
        rows = [r for r in rows if r.get("exchange") == ex]
    if watchlist_only:
        rows = [r for r in rows if r.get("in_watchlist")]
        if group_id == "ungrouped":
            rows = [r for r in rows if not r.get("group_ids")]
        elif group_id and group_id != "all":
            rows = [r for r in rows if group_id in (r.get("group_ids") or [])]
    elif scope == "main":
        rows = [r for r in rows if r.get("contract_type") == "main"]

    if q and q.strip():
        kw = q.strip().upper()
        rows = [
            r for r in rows
            if kw in str(r.get("symbol") or "").upper()
            or kw in str(r.get("product_id") or "").upper()
            or kw in str(r.get("name") or "").upper()
        ]

    return {
        "rows": rows,
        "trading_date": active_td.isoformat(),
        "as_of": as_of,
        "total": len(rows),
    }


@router.get("/contract/{symbol}")
def get_futures_contract_detail(request: Request, symbol: str) -> dict[str, Any]:
    from app.futures.symbols import normalize_futures_symbol

    try:
        norm = normalize_futures_symbol(symbol)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"无效的期货合约代码: {symbol}") from exc

    rows, active_td, _as_of, spec_by_sym, rollover_has = _build_futures_quote_context(request)
    hit = next((r for r in rows if r["symbol"] == norm), None)
    if hit is None:
        raise HTTPException(status_code=404, detail=f"未找到期货合约: {norm}")

    spec = spec_by_sym.get(norm) or {}
    return {
        **hit,
        "active_trading_date": active_td.isoformat(),
        "has_rollover": norm in rollover_has,
        "fee_type": spec.get("fee_type"),
        "open_fee": spec.get("open_fee"),
        "close_fee": spec.get("close_fee"),
        "close_today_fee": spec.get("close_today_fee"),
    }


@router.get("/realtime/status")
def get_futures_realtime_status(request: Request) -> dict[str, Any]:
    from app.services import preferences

    qs = getattr(request.app.state, "quote_service", None)
    if qs is not None and hasattr(qs, "futures_status"):
        return qs.futures_status()
    return {
        "enabled": preferences.get_futures_realtime_enabled(),
        "running": False,
        "session_state": "disabled",
        "active_session_label": "已关闭",
        "next_open": None,
        "subscribed_count": 0,
        "candidate_count": 0,
        "limit": preferences.get_futures_subscribe_limit(),
        "truncated": False,
        "degraded_reason": None,
        "last_update": None,
        "provider_name": preferences.get_futures_realtime_provider(),
        "provider_usable": False,
        "interval_s": preferences.get_futures_realtime_interval(),
        "subscribe_main_contracts": preferences.get_futures_subscribe_main_contracts(),
    }
