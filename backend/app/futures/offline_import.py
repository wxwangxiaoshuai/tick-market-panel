"""China futures offline historical data importer (Web API + CLI shared core).

Supports CSV and Parquet files for:
- ``daily``: futures daily bars -> ``data/kline_futures_daily/date=YYYY-MM-DD/part.parquet``
- ``minute``: multi-period futures minute bars -> ``data/kline_futures_minute/period={p}/date=YYYY-MM-DD/part.parquet``
- ``rollover``: main-contract rollover events -> ``data/futures_rollover.parquet``

All writes follow a two-phase atomic strategy:
- Pass 1 validates and normalizes every row (symbol normalization, Beijing wall-clock time,
  night-session ``trading_date`` attribution, period consistency, and OHLC/volume invariants).
  Any blocking error aborts before touching any partition.
- Pass 2 performs atomic per-partition merge-upsert via ``KlineRepository`` and refreshes
  memory caches and DuckDB views.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import polars as pl

from app.futures.rollover import detect_rollover_events
from app.futures.sessions import resolve_trading_date
from app.futures.symbols import from_tqsdk_symbol, normalize_futures_symbol, parse_futures_symbol
from app.parquet import (
    FUTURES_DAILY_STORAGE_SCHEMA,
    FUTURES_MINUTE_STORAGE_SCHEMA,
    FUTURES_ROLLOVER_SCHEMA,
)
from app.repository import (
    FUTURES_MINUTE_PERIODS,
    ConflictPolicy,
    DataStore,
    KlineRepository,
)

DatasetType = Literal["daily", "minute", "rollover"]
PresetType = Literal["auto", "tqsdk", "standard"]

MAX_WEB_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
IMPORT_TOKEN_TTL_S = 1800.0
ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".csv", ".parquet"})
_TOKEN_RE = re.compile(r"^[a-f0-9]{32}$")
_BEIJING_TZ = ZoneInfo("Asia/Shanghai")
_TQ_EXCHANGES: frozenset[str] = frozenset({"SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"})
_PERIOD_MINUTES: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}

REQUIRED_COLS: dict[DatasetType, tuple[str, ...]] = {
    "daily": ("symbol", "date", "open", "high", "low", "close", "volume"),
    "minute": ("symbol", "datetime", "open", "high", "low", "close", "volume"),
    "rollover": ("main_symbol", "trade_date", "from_symbol", "to_symbol"),
}

OPTIONAL_COLS: dict[DatasetType, tuple[str, ...]] = {
    "daily": ("amount", "open_interest", "settlement_price", "pre_settlement"),
    "minute": ("amount", "open_interest"),
    "rollover": ("roll_gap", "roll_ratio", "source"),
}

_AUX_COLS: dict[DatasetType, tuple[str, ...]] = {
    "daily": ("exchange",),
    "minute": ("exchange",),
    "rollover": (),
}

_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "symbol": (
        "symbol",
        "instrument_id",
        "ts_code",
        "code",
        "contract",
        "vt_symbol",
        "合约",
        "合约代码",
    ),
    "exchange": ("exchange", "exchange_id", "交易所"),
    "date": ("date", "trade_date", "trading_day", "trading_date", "datetime", "日期", "交易日"),
    "datetime": ("datetime", "timestamp", "time", "bar_time", "dt", "时间"),
    "open": ("open", "open_price", "开盘价", "开盘"),
    "high": ("high", "high_price", "最高价", "最高"),
    "low": ("low", "low_price", "最低价", "最低"),
    "close": ("close", "close_price", "收盘价", "收盘"),
    "volume": ("volume", "vol", "成交量"),
    "amount": ("amount", "turnover", "成交额"),
    "open_interest": ("open_interest", "close_oi", "oi", "hold", "open_oi", "持仓量"),
    "settlement_price": ("settlement_price", "settle", "settlement", "结算价"),
    "pre_settlement": ("pre_settlement", "pre_settle", "prev_settlement", "昨结算", "前结算价"),
    "main_symbol": ("main_symbol", "main", "主连", "主连代码"),
    "trade_date": ("trade_date", "date", "switch_date", "换月日期", "交易日"),
    "from_symbol": ("from_symbol", "old_symbol", "from_contract", "旧主力", "换出合约"),
    "to_symbol": ("to_symbol", "new_symbol", "to_contract", "新主力", "换入合约"),
    "roll_gap": ("roll_gap", "gap", "价差"),
    "roll_ratio": ("roll_ratio", "ratio", "比值"),
    "source": ("source", "来源"),
}

_TQSDK_ALIASES: dict[str, tuple[str, ...]] = {
    **_COLUMN_ALIASES,
    "symbol": ("instrument_id", "symbol", "code", "contract"),
    "open_interest": ("close_oi", "open_interest", "open_oi", "oi"),
}


class PayloadTooLargeError(ValueError):
    """Raised when a web-uploaded file exceeds ``MAX_WEB_UPLOAD_BYTES``."""


class OfflineImportValidationError(ValueError):
    """Raised when Pass 1 validation rejects one or more rows."""

    def __init__(self, message: str, errors: list[dict[str, Any]]):
        super().__init__(message)
        self.errors = errors


# ---------------------------------------------------------------------------
# Upload staging & token lifecycle (data/tmp/futures_imports/)
# ---------------------------------------------------------------------------


def _staging_dir(data_dir: Path) -> Path:
    d = data_dir / "tmp" / "futures_imports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cleanup_expired_tokens(data_dir: Path) -> int:
    """Remove expired temporary staging files under ``data/tmp/futures_imports``."""
    base = data_dir / "tmp" / "futures_imports"
    if not base.exists():
        return 0
    now = time.time()
    removed = 0
    for meta_path in base.glob("*.meta.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            expires_at = float(meta.get("expires_at", 0.0))
        except Exception:  # noqa: BLE001
            expires_at = 0.0
        if expires_at <= now:
            token = meta_path.name[: -len(".meta.json")]
            if _TOKEN_RE.match(token):
                cleanup_token(data_dir, token)
                removed += 1
    return removed


def cleanup_token(data_dir: Path, import_token: str) -> None:
    if not _TOKEN_RE.match(import_token or ""):
        return
    base = data_dir / "tmp" / "futures_imports"
    if not base.exists():
        return
    for suffix in (".meta.json", ".csv", ".parquet"):
        with suppress(OSError):
            (base / f"{import_token}{suffix}").unlink(missing_ok=True)


def stage_upload(data_dir: Path, filename: str, content: bytes) -> tuple[str, Path]:
    """Validate and stage a web-uploaded CSV/Parquet file, returning ``(token, path)``."""
    cleanup_expired_tokens(data_dir)
    if len(content) > MAX_WEB_UPLOAD_BYTES:
        raise PayloadTooLargeError(
            f"上传文件超过 {MAX_WEB_UPLOAD_BYTES // (1024 * 1024)}MB 限制，请使用命令行工具导入大文件"
        )
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"不支持的文件格式 {ext!r}，仅支持 .csv 或 .parquet")

    token = uuid.uuid4().hex
    base = _staging_dir(data_dir)
    data_path = base / f"{token}{ext}"
    meta_path = base / f"{token}.meta.json"
    now = time.time()
    data_path.write_bytes(content)
    meta = {
        "filename": Path(filename).name,
        "ext": ext,
        "size_bytes": len(content),
        "created_at": now,
        "expires_at": now + IMPORT_TOKEN_TTL_S,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return token, data_path


def resolve_token_path(data_dir: Path, import_token: str) -> tuple[Path, str]:
    """Resolve a staged ``import_token`` to ``(data_path, original_filename)``."""
    cleanup_expired_tokens(data_dir)
    if not _TOKEN_RE.match(import_token or ""):
        raise ValueError("无效的 import_token")
    base = data_dir / "tmp" / "futures_imports"
    meta_path = base / f"{import_token}.meta.json"
    if not meta_path.is_file():
        raise ValueError("导入会话已过期或不存在，请重新上传并预检")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if float(meta.get("expires_at", 0.0)) <= time.time():
        cleanup_token(data_dir, import_token)
        raise ValueError("导入会话已过期，请重新上传并预检")
    ext = str(meta.get("ext") or "").lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("暂存文件元数据损坏")
    data_path = base / f"{import_token}{ext}"
    if not data_path.is_file():
        raise ValueError("暂存文件缺失，请重新上传并预检")
    return data_path, str(meta.get("filename") or data_path.name)


# ---------------------------------------------------------------------------
# File reading & column mapping
# ---------------------------------------------------------------------------


def _validate_dataset_and_period(dataset_type: str, period: str) -> tuple[DatasetType, str]:
    ds = (dataset_type or "").strip().lower()
    if ds not in ("daily", "minute", "rollover"):
        raise ValueError(f"Unsupported dataset_type: {dataset_type!r}")
    p = (period or "1m").strip().lower()
    if ds == "minute" and p not in FUTURES_MINUTE_PERIODS:
        raise ValueError(f"Unsupported futures minute period: {period!r}")
    return ds, p  # type: ignore[return-value]


def _read_raw_frame(path: Path, *, max_rows: int | None = None) -> tuple[pl.DataFrame, int]:
    """Read CSV/Parquet file and return ``(df, total_rows)``."""
    ext = path.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"不支持的文件格式 {ext!r}，仅支持 .csv 或 .parquet")
    if not path.is_file():
        raise ValueError("指定的导入文件不存在或无法读取")

    if ext == ".parquet":
        lf = pl.scan_parquet(str(path))
        total_rows = int(lf.select(pl.len()).collect().item())
        df = lf.head(max_rows).collect() if max_rows is not None else lf.collect()
        return df, total_rows

    # CSV: prefer UTF-8 / UTF-8-SIG, fall back to GBK/GB18030
    last_exc: Exception | None = None
    for enc in ("utf8", "gb18030"):
        try:
            read_enc = "utf8" if enc == "utf8" else "gb18030"
            if enc == "utf8":
                df = pl.read_csv(
                    path,
                    n_rows=max_rows,
                    try_parse_dates=False,
                    infer_schema_length=2000,
                    ignore_errors=False,
                )
            else:
                text = path.read_bytes().decode("gb18030")
                df = pl.read_csv(
                    text.encode("utf-8"),
                    n_rows=max_rows,
                    try_parse_dates=False,
                    infer_schema_length=2000,
                    ignore_errors=False,
                )
            # Strip UTF-8 BOM from first column name if present
            renamed = {c: c.lstrip("\ufeff").strip() for c in df.columns}
            df = df.rename(renamed)
            if max_rows is None or df.height < max_rows:
                total_rows = df.height
            else:
                # Count non-empty data lines quickly for accurate preview metadata
                with path.open("rb") as fh:
                    total_rows = max(sum(1 for _ in fh) - 1, df.height)
            _ = read_enc
            return df, total_rows
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            continue
    raise ValueError(f"无法解析 CSV 文件: {last_exc}")


def infer_column_map(
    columns: list[str],
    dataset_type: DatasetType,
    preset: PresetType = "auto",
    user_map: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Infer canonical-to-source column mapping using *preset* and *user_map* overrides."""
    aliases = _TQSDK_ALIASES if preset == "tqsdk" else _COLUMN_ALIASES
    lower_to_orig = {c.strip().lower(): c for c in columns}
    target_fields = (
        *REQUIRED_COLS[dataset_type],
        *OPTIONAL_COLS[dataset_type],
        *_AUX_COLS[dataset_type],
    )
    resolved: dict[str, str] = {}
    for field in target_fields:
        if preset == "standard":
            if field in lower_to_orig:
                resolved[field] = lower_to_orig[field]
            continue
        for cand in aliases.get(field, (field,)):
            key = cand.lower()
            if key in lower_to_orig:
                resolved[field] = lower_to_orig[key]
                break

    if user_map:
        col_set = set(columns)
        for field, src in user_map.items():
            if field not in target_fields:
                continue
            src_str = str(src or "").strip()
            if not src_str:
                resolved.pop(field, None)
            elif src_str in col_set:
                resolved[field] = src_str
            elif src_str.lower() in lower_to_orig:
                resolved[field] = lower_to_orig[src_str.lower()]
    return resolved


# ---------------------------------------------------------------------------
# Parsing & validation helpers
# ---------------------------------------------------------------------------


def parse_timestamp_to_beijing_naive(value: object) -> tuple[datetime, bool]:
    """Parse a timestamp value into ``(naive Beijing wall-clock datetime, tz_converted)``."""
    if value is None:
        raise ValueError("Empty datetime value")
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(_BEIJING_TZ).replace(tzinfo=None), True
        return value, False
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day), False
    if isinstance(value, int | float) and not isinstance(value, bool):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"Non-finite numeric timestamp: {value!r}")
        if abs(num) >= 1e17:  # Unix ns (TqSdk default)
            sec = num / 1e9
        elif abs(num) >= 1e14:  # Unix us
            sec = num / 1e6
        elif abs(num) >= 1e11:  # Unix ms
            sec = num / 1e3
        elif abs(num) >= 1e9:  # Unix s
            sec = num
        else:
            raise ValueError(f"Unrecognized numeric timestamp: {value!r}")
        return (
            datetime.fromtimestamp(sec, tz=UTC).astimezone(_BEIJING_TZ).replace(tzinfo=None),
            True,
        )

    text = str(value).strip()
    if not text:
        raise ValueError("Empty datetime value")
    # Numeric string timestamp (e.g. TqSdk CSV exported unix ns)
    if text.isdigit() and len(text) >= 10:
        return parse_timestamp_to_beijing_naive(int(text))
    iso_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    iso_text = iso_text.replace("/", "-")
    dt = datetime.fromisoformat(iso_text)
    if dt.tzinfo is not None:
        return dt.astimezone(_BEIJING_TZ).replace(tzinfo=None), True
    return dt, False


def _parse_date(value: object) -> date:
    if value is None:
        raise ValueError("Empty date value")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, int | float) and not isinstance(value, bool):
        num = int(value)
        s = str(num)
        if len(s) == 8:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        dt, _ = parse_timestamp_to_beijing_naive(value)
        return dt.date()
    text = str(value).strip()
    if not text:
        raise ValueError("Empty date value")
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    norm = text.replace("/", "-")
    if len(norm) == 10:
        return date.fromisoformat(norm)
    dt, _ = parse_timestamp_to_beijing_naive(norm)
    return dt.date()


def _parse_float(value: object, *, required: bool, allow_zero: bool = True) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValueError("Missing required numeric value")
        return None
    num = float(value)  # type: ignore[arg-type]
    if not math.isfinite(num):
        raise ValueError(f"Non-finite numeric value: {value!r}")
    if allow_zero:
        if num < 0:
            raise ValueError(f"Negative value not allowed: {num}")
    else:
        if num <= 0:
            raise ValueError(f"Price must be > 0, got {num}")
    return num


def _normalize_external_symbol(
    raw: object,
    *,
    exchange: str | None = None,
    ref_year: int | None = None,
) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Empty futures symbol")
    if text.startswith(("KQ.m@", "KQ.i@")) or (
        "." in text and text.split(".", 1)[0].upper() in _TQ_EXCHANGES
    ):
        return from_tqsdk_symbol(text, ref_year=ref_year)
    return normalize_futures_symbol(text, exchange=exchange, ref_year=ref_year)


def _build_calendar_checker(
    repo: KlineRepository | None,
) -> tuple[Callable[[date], bool], list[bool]]:
    """Return ``(is_trading_day_fn, fallback_triggered_flag)``.

    Prefers local trading calendar dates when available; falls back to weekday
    approximation for historical years outside local calendar coverage and sets
    ``fallback_triggered_flag[0] = True`` so inspect/apply emits a warning (BR-02).
    """
    cal_dates: set[date] = set()
    if repo is not None:
        with suppress(Exception):
            daily = repo.get_futures_daily()
            if not daily.is_empty():
                cal_dates.update(daily["date"].unique().to_list())
        with suppress(Exception):
            if hasattr(repo, "get_trading_dates"):
                cal_dates.update(repo.get_trading_dates())

    fallback_used = [False]
    if len(cal_dates) >= 20:
        min_d = min(cal_dates)
        max_d = max(cal_dates)

        def _checker(d: date) -> bool:
            if min_d <= d <= max_d:
                return d in cal_dates
            fallback_used[0] = True
            return d.weekday() < 5

        return _checker, fallback_used

    def _weekday_only(d: date) -> bool:
        return d.weekday() < 5

    return _weekday_only, fallback_used


def _check_minute_period_consistency(
    rows_by_sym_td: dict[tuple[str, date], list[datetime]],
    declared_period: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Mode + ratio period consistency check (compatible with CN futures 10:15 truncated bars)."""
    expected_min = _PERIOD_MINUTES[declared_period]
    standard_periods = set(_PERIOD_MINUTES.values())
    deltas: list[int] = []
    for dts in rows_by_sym_td.values():
        if len(dts) < 2:
            continue
        ordered = sorted(set(dts))
        for prev, cur in pairwise(ordered):
            diff_s = (cur - prev).total_seconds()
            if 0 < diff_s <= 3600 and diff_s % 60 == 0:
                deltas.append(int(diff_s // 60))
    if len(deltas) < 3:
        return [], []

    counts = Counter(deltas)
    dominant_min, _ = counts.most_common(1)[0]
    finer_ratio = sum(1 for d in deltas if d < expected_min) / len(deltas)

    # Case A: coarser data imported as finer period (e.g. 15m data imported as 1m)
    if (
        dominant_min in standard_periods
        and dominant_min > expected_min
        and counts.get(expected_min, 0) == 0
    ):
        return (
            [
                {
                    "row_no": 0,
                    "field": "period",
                    "value": declared_period,
                    "reason": f"检测到分钟K主间隔为 {dominant_min}m，与所选周期 {declared_period} 不符",
                }
            ],
            [],
        )

    # Case B: finer data imported as coarser period (e.g. 1m data imported as 15m)
    if dominant_min < expected_min and finer_ratio > 0.20:
        return (
            [
                {
                    "row_no": 0,
                    "field": "period",
                    "value": declared_period,
                    "reason": (
                        f"检测到分钟K主间隔为 {dominant_min}m"
                        f"（占比 {finer_ratio:.0%} 小于 {declared_period}），与所选周期不符"
                    ),
                }
            ],
            [],
        )

    # Inactive contract occasional skipped minutes -> non-blocking warning
    if dominant_min != expected_min:
        return (
            [],
            [
                f"检测到部分分钟K间隔为 {dominant_min}m（声明周期 {declared_period}），"
                "请确认是否为非活跃合约缺 bar"
            ],
        )
    return [], []


# ---------------------------------------------------------------------------
# Core Pass-1 normalization & validation
# ---------------------------------------------------------------------------


def _validate_and_normalize(
    raw_df: pl.DataFrame,
    *,
    dataset_type: DatasetType,
    period: str,
    col_map: dict[str, str],
    repo: KlineRepository | None,
    max_errors: int = 50,
) -> tuple[pl.DataFrame | None, list[dict[str, Any]], list[str], int, list[dict[str, Any]]]:
    """Validate and normalize *raw_df*.

    Returns ``(normalized_df_or_None, errors, warnings, tz_converted_count, preview_rows)``.
    """
    required = REQUIRED_COLS[dataset_type]
    optional = OPTIONAL_COLS[dataset_type]
    missing_req = [c for c in required if c not in col_map]
    missing_opt = [c for c in optional if c not in col_map]
    warnings: list[str] = []
    if missing_opt:
        warnings.append(f"缺少可选列 {', '.join(missing_opt)}，导入时将补为 null")
    if missing_req:
        errors = [
            {
                "row_no": 0,
                "field": col,
                "value": "",
                "reason": f"缺少必填列映射: {col}",
            }
            for col in missing_req
        ]
        return None, errors, warnings, 0, []

    errors: list[dict[str, Any]] = []
    out_rows: list[dict[str, Any]] = []
    tz_converted_count = 0
    cal_fn, cal_fallback = _build_calendar_checker(repo)
    rows_by_sym_td: dict[tuple[str, date], list[datetime]] = {}

    def _add_err(row_no: int, field: str, value: object, reason: str) -> None:
        if len(errors) < max_errors:
            errors.append(
                {
                    "row_no": row_no,
                    "field": field,
                    "value": "" if value is None else str(value)[:80],
                    "reason": reason,
                }
            )

    # Extract needed columns into Python dict rows once
    selected_src = list(dict.fromkeys(col_map.values()))
    records = raw_df.select(selected_src).to_dicts()

    if dataset_type == "daily":
        for idx, rec in enumerate(records, start=1):
            row_ok = True
            ex_raw = rec.get(col_map["exchange"]) if "exchange" in col_map else None
            ex_str = str(ex_raw).strip() if ex_raw is not None and str(ex_raw).strip() else None
            try:
                d_val = _parse_date(rec[col_map["date"]])
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "date", rec[col_map["date"]], f"日期解析失败: {exc}")
                continue
            try:
                sym = _normalize_external_symbol(
                    rec[col_map["symbol"]], exchange=ex_str, ref_year=d_val.year
                )
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "symbol", rec[col_map["symbol"]], f"合约代码归一失败: {exc}")
                continue

            nums: dict[str, float | None] = {}
            for p_col in ("open", "high", "low", "close"):
                try:
                    nums[p_col] = _parse_float(rec[col_map[p_col]], required=True, allow_zero=False)
                except Exception as exc:  # noqa: BLE001
                    _add_err(idx, p_col, rec[col_map[p_col]], str(exc))
                    row_ok = False
            try:
                nums["volume"] = _parse_float(rec[col_map["volume"]], required=True, allow_zero=True)
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "volume", rec[col_map["volume"]], str(exc))
                row_ok = False

            for opt_col in ("amount", "open_interest", "settlement_price", "pre_settlement"):
                if opt_col in col_map:
                    try:
                        allow_z = opt_col in ("amount", "open_interest")
                        nums[opt_col] = _parse_float(
                            rec[col_map[opt_col]], required=False, allow_zero=allow_z
                        )
                    except Exception as exc:  # noqa: BLE001
                        _add_err(idx, opt_col, rec[col_map[opt_col]], str(exc))
                        row_ok = False
                else:
                    nums[opt_col] = None

            if not row_ok:
                continue

            o, h, lo, c = nums["open"], nums["high"], nums["low"], nums["close"]
            assert o is not None and h is not None and lo is not None and c is not None
            if h < max(o, c) or lo > min(o, c) or h < lo:
                _add_err(idx, "ohlc", f"{o}/{h}/{lo}/{c}", "OHLC 价格倒挂（须满足 high>=max(open,close) 且 low<=min(open,close)）")
                continue

            out_rows.append(
                {
                    "symbol": sym,
                    "date": d_val,
                    "open": o,
                    "high": h,
                    "low": lo,
                    "close": c,
                    "volume": nums["volume"],
                    "amount": nums["amount"],
                    "open_interest": nums["open_interest"],
                    "settlement_price": nums["settlement_price"],
                    "pre_settlement": nums["pre_settlement"],
                }
            )

    elif dataset_type == "minute":
        for idx, rec in enumerate(records, start=1):
            row_ok = True
            ex_raw = rec.get(col_map["exchange"]) if "exchange" in col_map else None
            ex_str = str(ex_raw).strip() if ex_raw is not None and str(ex_raw).strip() else None
            try:
                dt_val, converted = parse_timestamp_to_beijing_naive(rec[col_map["datetime"]])
                if converted:
                    tz_converted_count += 1
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "datetime", rec[col_map["datetime"]], f"时间戳解析失败: {exc}")
                continue
            try:
                td_val = resolve_trading_date(dt_val, is_trading_day_fn=cal_fn)
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "datetime", rec[col_map["datetime"]], f"交易日归属失败: {exc}")
                continue
            try:
                sym = _normalize_external_symbol(
                    rec[col_map["symbol"]], exchange=ex_str, ref_year=td_val.year
                )
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "symbol", rec[col_map["symbol"]], f"合约代码归一失败: {exc}")
                continue

            nums = {}
            for p_col in ("open", "high", "low", "close"):
                try:
                    nums[p_col] = _parse_float(rec[col_map[p_col]], required=True, allow_zero=False)
                except Exception as exc:  # noqa: BLE001
                    _add_err(idx, p_col, rec[col_map[p_col]], str(exc))
                    row_ok = False
            try:
                nums["volume"] = _parse_float(rec[col_map["volume"]], required=True, allow_zero=True)
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "volume", rec[col_map["volume"]], str(exc))
                row_ok = False
            for opt_col in ("amount", "open_interest"):
                if opt_col in col_map:
                    try:
                        nums[opt_col] = _parse_float(
                            rec[col_map[opt_col]], required=False, allow_zero=True
                        )
                    except Exception as exc:  # noqa: BLE001
                        _add_err(idx, opt_col, rec[col_map[opt_col]], str(exc))
                        row_ok = False
                else:
                    nums[opt_col] = None

            if not row_ok:
                continue

            o, h, lo, c = nums["open"], nums["high"], nums["low"], nums["close"]
            assert o is not None and h is not None and lo is not None and c is not None
            if h < max(o, c) or lo > min(o, c) or h < lo:
                _add_err(idx, "ohlc", f"{o}/{h}/{lo}/{c}", "OHLC 价格倒挂（须满足 high>=max(open,close) 且 low<=min(open,close)）")
                continue

            rows_by_sym_td.setdefault((sym, td_val), []).append(dt_val)
            out_rows.append(
                {
                    "symbol": sym,
                    "datetime": dt_val,
                    "trading_date": td_val,
                    "open": o,
                    "high": h,
                    "low": lo,
                    "close": c,
                    "volume": nums["volume"],
                    "amount": nums["amount"],
                    "open_interest": nums["open_interest"],
                }
            )

        if tz_converted_count > 0:
            warnings.append(
                f"已自动将 {tz_converted_count} 条带时区偏移或 Unix 时间戳转换为北京时间（Asia/Shanghai naive 墙钟）"
            )
        if cal_fallback[0]:
            warnings.append("部分历史日期超出本地交易日历范围，已按工作日近似推算夜盘交易日归属")
        p_errs, p_warns = _check_minute_period_consistency(rows_by_sym_td, period)
        errors.extend(p_errs)
        warnings.extend(p_warns)

    else:  # rollover
        for idx, rec in enumerate(records, start=1):
            row_ok = True
            try:
                td_val = _parse_date(rec[col_map["trade_date"]])
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "trade_date", rec[col_map["trade_date"]], f"换月日期解析失败: {exc}")
                continue
            try:
                main_sym = _normalize_external_symbol(rec[col_map["main_symbol"]], ref_year=td_val.year)
                parsed_main = parse_futures_symbol(main_sym)
                if parsed_main.contract_type != "main":
                    raise ValueError(f"main_symbol 必须是 888 主连代码，收到 {main_sym}")
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "main_symbol", rec[col_map["main_symbol"]], str(exc))
                continue
            try:
                from_sym = _normalize_external_symbol(
                    rec[col_map["from_symbol"]], exchange=parsed_main.exchange, ref_year=td_val.year
                )
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "from_symbol", rec[col_map["from_symbol"]], str(exc))
                row_ok = False
                from_sym = ""
            try:
                to_sym = _normalize_external_symbol(
                    rec[col_map["to_symbol"]], exchange=parsed_main.exchange, ref_year=td_val.year
                )
            except Exception as exc:  # noqa: BLE001
                _add_err(idx, "to_symbol", rec[col_map["to_symbol"]], str(exc))
                row_ok = False
                to_sym = ""

            roll_gap: float | None = None
            roll_ratio: float | None = None
            if "roll_gap" in col_map and rec[col_map["roll_gap"]] not in (None, ""):
                try:
                    val = float(rec[col_map["roll_gap"]])
                    if not math.isfinite(val):
                        raise ValueError("roll_gap must be finite")
                    roll_gap = val
                except Exception as exc:  # noqa: BLE001
                    _add_err(idx, "roll_gap", rec[col_map["roll_gap"]], str(exc))
                    row_ok = False
            if "roll_ratio" in col_map and rec[col_map["roll_ratio"]] not in (None, ""):
                try:
                    roll_ratio = _parse_float(rec[col_map["roll_ratio"]], required=False, allow_zero=False)
                except Exception as exc:  # noqa: BLE001
                    _add_err(idx, "roll_ratio", rec[col_map["roll_ratio"]], str(exc))
                    row_ok = False

            if not row_ok:
                continue

            src_raw = rec.get(col_map["source"]) if "source" in col_map else None
            src_val = str(src_raw).strip() if src_raw is not None and str(src_raw).strip() else "import"
            out_rows.append(
                {
                    "main_symbol": main_sym,
                    "trade_date": td_val,
                    "from_symbol": from_sym,
                    "to_symbol": to_sym,
                    "roll_gap": roll_gap,
                    "roll_ratio": roll_ratio,
                    "source": src_val,
                }
            )

    schema_map = {
        "daily": FUTURES_DAILY_STORAGE_SCHEMA,
        "minute": FUTURES_MINUTE_STORAGE_SCHEMA,
        "rollover": FUTURES_ROLLOVER_SCHEMA,
    }
    schema = schema_map[dataset_type]

    preview_rows: list[dict[str, Any]] = []
    for row in out_rows[:20]:
        preview_rows.append(
            {
                k: (v.isoformat() if isinstance(v, date | datetime) else v)
                for k, v in row.items()
            }
        )

    if errors or not out_rows:
        if not errors and not out_rows:
            errors.append({"row_no": 0, "field": "file", "value": "", "reason": "文件中无可导入的数据行"})
        return None, errors, warnings, tz_converted_count, preview_rows

    df_out = pl.DataFrame(out_rows, schema=schema)
    return df_out, [], warnings, tz_converted_count, preview_rows


# ---------------------------------------------------------------------------
# Public inspect / apply / derive_rollover API
# ---------------------------------------------------------------------------


def inspect_file(
    path: Path,
    *,
    dataset_type: str,
    period: str = "1m",
    preset: PresetType = "auto",
    column_map: Mapping[str, str] | None = None,
    repo: KlineRepository | None = None,
    import_token: str | None = None,
    filename: str | None = None,
    sample_limit: int = 2000,
) -> dict[str, Any]:
    """Read-only preflight inspection of a CSV/Parquet file."""
    ds, p = _validate_dataset_and_period(dataset_type, period)
    raw_df, total_rows = _read_raw_frame(path, max_rows=sample_limit)
    detected_cols = list(raw_df.columns)
    col_map = infer_column_map(detected_cols, ds, preset=preset, user_map=column_map)
    missing_required = [c for c in REQUIRED_COLS[ds] if c not in col_map]
    missing_optional = [c for c in OPTIONAL_COLS[ds] if c not in col_map]

    norm_df, errors, warnings, tz_count, preview_rows = _validate_and_normalize(
        raw_df,
        dataset_type=ds,
        period=p,
        col_map=col_map,
        repo=repo,
    )

    symbols: list[str] = []
    date_range: list[str] | None = None
    if norm_df is not None and not norm_df.is_empty():
        sym_col = "main_symbol" if ds == "rollover" else "symbol"
        dt_col = "trade_date" if ds == "rollover" else ("trading_date" if ds == "minute" else "date")
        symbols = sorted(norm_df[sym_col].unique().to_list())
        min_d = norm_df[dt_col].min()
        max_d = norm_df[dt_col].max()
        if min_d is not None and max_d is not None:
            date_range = [min_d.isoformat(), max_d.isoformat()]
    elif preview_rows:
        sym_col = "main_symbol" if ds == "rollover" else "symbol"
        symbols = sorted({str(r[sym_col]) for r in preview_rows if r.get(sym_col)})

    if total_rows > sample_limit:
        warnings.append(
            f"预检已抽样前 {sample_limit} 行（总计约 {total_rows} 行）；正式导入时将执行全量校验"
        )

    return {
        "import_token": import_token,
        "filename": filename or path.name,
        "dataset_type": ds,
        "period": p if ds == "minute" else None,
        "total_rows": total_rows,
        "symbols": symbols,
        "date_range": date_range,
        "detected_columns": detected_cols,
        "column_map": col_map,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "tz_converted_count": tz_count,
        "preview_rows": preview_rows,
        "warnings": warnings,
        "errors": errors,
        "can_apply": len(errors) == 0 and len(missing_required) == 0,
    }


def apply_import(
    repo: KlineRepository,
    *,
    dataset_type: str,
    period: str = "1m",
    preset: PresetType = "auto",
    column_map: Mapping[str, str] | None = None,
    conflict_policy: ConflictPolicy = "overwrite",
    import_token: str | None = None,
    local_path: Path | str | None = None,
) -> dict[str, Any]:
    """Two-phase atomic import into ``KlineRepository``.

    Pass 1 validates the entire file; on any error it raises ``OfflineImportValidationError``
    without touching any partition (and preserves ``import_token`` so the user can adjust
    mappings and retry). Pass 2 writes atomically and cleans up ``import_token``.
    """
    ds, p = _validate_dataset_and_period(dataset_type, period)
    if conflict_policy not in ("overwrite", "fill_missing"):
        raise ValueError(f"Unsupported conflict_policy: {conflict_policy!r}")

    if import_token:
        target_path, _ = resolve_token_path(repo.store.data_dir, import_token)
    elif local_path is not None:
        target_path = Path(local_path)
    else:
        raise ValueError("必须提供 import_token 或 local_path")

    # Pass 1: full file read & validation (never sample)
    raw_df, total_rows = _read_raw_frame(target_path, max_rows=None)
    col_map = infer_column_map(list(raw_df.columns), ds, preset=preset, user_map=column_map)
    norm_df, errors, warnings, _tz_count, _preview = _validate_and_normalize(
        raw_df,
        dataset_type=ds,
        period=p,
        col_map=col_map,
        repo=repo,
    )
    if errors or norm_df is None:
        raise OfflineImportValidationError(
            f"预检拦截：发现 {len(errors)} 处异常数据，已中止写入（原有分区未被修改）",
            errors=errors,
        )

    # Pass 2: atomic merge-upsert
    if ds == "daily":
        stats = repo.upsert_futures_daily(norm_df, conflict_policy=conflict_policy)
    elif ds == "minute":
        stats = repo.upsert_futures_minute(norm_df, period=p, conflict_policy=conflict_policy)
    else:
        stats = repo.upsert_futures_rollover(norm_df, conflict_policy=conflict_policy)

    if import_token:
        cleanup_token(repo.store.data_dir, import_token)

    return {
        "dataset_type": ds,
        "period": p if ds == "minute" else None,
        "total_rows": total_rows,
        "written": stats.written,
        "inserted": stats.inserted,
        "overwritten": stats.overwritten,
        "skipped": stats.skipped,
        "partitions": list(stats.partitions),
        "warnings": warnings,
    }


def derive_rollover_from_daily(
    repo: KlineRepository,
    *,
    products: list[str] | None = None,
    confirm_days: int = 2,
    conflict_policy: ConflictPolicy = "overwrite",
) -> dict[str, Any]:
    """Derive main-contract rollover events from local ``kline_futures_daily``."""
    if confirm_days < 1:
        raise ValueError(f"confirm_days must be >= 1, got {confirm_days}")
    daily_df = repo.get_futures_daily()
    if daily_df.is_empty():
        raise ValueError("本地尚无期货日K数据，无法推导主连换月表")

    target_products = {p.strip().upper() for p in products if p.strip()} if products else None
    groups: dict[tuple[str, str], list[str]] = {}
    for sym in daily_df["symbol"].unique().to_list():
        try:
            parsed = parse_futures_symbol(str(sym))
        except ValueError:
            continue
        if parsed.contract_type != "contract":
            continue
        prod_key = f"{parsed.product_id}.{parsed.exchange}"
        if (
            target_products
            and prod_key not in target_products
            and parsed.product_id not in target_products
        ):
            continue
        groups.setdefault((parsed.product_id, parsed.exchange), []).append(str(sym))

    frames: list[pl.DataFrame] = []
    warnings: list[str] = []
    skipped_products: list[str] = []

    for (product_id, exchange), syms in sorted(groups.items()):
        main_symbol = f"{product_id}888.{exchange}"
        sub = daily_df.filter(pl.col("symbol").is_in(syms))
        oi_non_null = sub["open_interest"].drop_nulls()
        has_oi = oi_non_null.filter(oi_non_null > 0).len() > 0
        metric: Literal["open_interest", "volume"] = "open_interest" if has_oi else "volume"
        if not has_oi:
            warnings.append(f"{main_symbol} 历史日K缺失持仓量，已降级按成交量推导换月")
        events = detect_rollover_events(
            sub,
            main_symbol=main_symbol,
            metric=metric,
            confirm_days=confirm_days,
            source="derived",
        )
        if events.is_empty():
            skipped_products.append(main_symbol)
        else:
            frames.append(events)

    if not frames:
        return {
            "products_processed": len(groups),
            "events_written": 0,
            "inserted": 0,
            "overwritten": 0,
            "skipped": 0,
            "warnings": warnings,
            "skipped_products": skipped_products,
        }

    combined = pl.concat(frames, how="vertical")
    stats = repo.upsert_futures_rollover(combined, conflict_policy=conflict_policy)
    return {
        "products_processed": len(groups),
        "events_written": stats.written,
        "inserted": stats.inserted,
        "overwritten": stats.overwritten,
        "skipped": stats.skipped,
        "warnings": warnings,
        "skipped_products": skipped_products,
    }


# ---------------------------------------------------------------------------
# CLI entrypoint: uv run python -m app.futures.offline_import
# ---------------------------------------------------------------------------


def _collect_input_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    if target.is_dir():
        return sorted(
            p for p in target.rglob("*") if p.is_file() and p.suffix.lower() in ALLOWED_EXTENSIONS
        )
    raise ValueError(f"输入路径不存在: {target}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.futures.offline_import",
        description="中国期货离线历史数据导入工具（CSV / Parquet）",
    )
    parser.add_argument("target", help="待导入的 CSV/Parquet 文件或目录")
    parser.add_argument(
        "--type",
        dest="dataset_type",
        required=True,
        choices=("daily", "minute", "rollover"),
        help="目标数据类型",
    )
    parser.add_argument(
        "--period",
        default="1m",
        choices=FUTURES_MINUTE_PERIODS,
        help="分钟K周期（仅 --type minute 生效，默认 1m）",
    )
    parser.add_argument(
        "--preset",
        default="auto",
        choices=("auto", "tqsdk", "standard"),
        help="表头列映射预设",
    )
    parser.add_argument(
        "--conflict",
        dest="conflict_policy",
        default="overwrite",
        choices=("overwrite", "fill_missing"),
        help="主键冲突策略",
    )
    parser.add_argument("--column-map", default=None, help="自定义列映射 JSON 字符串")
    parser.add_argument("--dry-run", action="store_true", help="仅执行只读预检，不写入磁盘")
    parser.add_argument("--data-dir", default=None, help="覆盖数据目录（默认使用 settings.data_dir）")
    args = parser.parse_args(argv)

    col_map: dict[str, str] | None = None
    if args.column_map:
        try:
            col_map = json.loads(args.column_map)
        except json.JSONDecodeError as exc:
            print(json.dumps({"ok": False, "error": f"无效的 --column-map JSON: {exc}"}, ensure_ascii=False), file=sys.stderr)
            return 2

    try:
        files = _collect_input_files(Path(args.target))
        if not files:
            print(json.dumps({"ok": False, "error": "目录中未找到 .csv 或 .parquet 文件"}, ensure_ascii=False), file=sys.stderr)
            return 2
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    store = DataStore(data_dir=Path(args.data_dir)) if args.data_dir else DataStore()
    repo = KlineRepository(store)
    results: list[dict[str, Any]] = []
    failed = False

    for file_path in files:
        try:
            if args.dry_run:
                rep = inspect_file(
                    file_path,
                    dataset_type=args.dataset_type,
                    period=args.period,
                    preset=args.preset,
                    column_map=col_map,
                    repo=repo,
                )
                results.append(rep)
                if not rep["can_apply"]:
                    failed = True
            else:
                res = apply_import(
                    repo,
                    local_path=file_path,
                    dataset_type=args.dataset_type,
                    period=args.period,
                    preset=args.preset,
                    column_map=col_map,
                    conflict_policy=args.conflict_policy,
                )
                results.append({"file": str(file_path), **res})
        except OfflineImportValidationError as exc:
            failed = True
            results.append({"file": str(file_path), "ok": False, "error": str(exc), "errors": exc.errors})
        except Exception as exc:  # noqa: BLE001
            failed = True
            results.append({"file": str(file_path), "ok": False, "error": str(exc)})

    print(json.dumps({"ok": not failed, "dry_run": args.dry_run, "results": results}, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
