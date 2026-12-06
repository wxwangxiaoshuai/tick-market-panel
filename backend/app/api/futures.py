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
