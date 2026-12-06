# 期货三源协同 — 代码设计附录（for review check）

> 关联主方案：[TECH_DESIGN.md](TECH_DESIGN.md) | Feature：998-futures-data-sources | 验证状态：**设计示意（尚未写入生产源码、未运行测试）**

本附录展开本次变更中涉及核心不变量、并发/线程隔离、多周期兼容、两阶段原子校验与安全红线的关键类型、函数签名与代表性逻辑，供设计评审直接审阅质量。外围样板代码（如日志初始化、Pydantic 字段描述、CSS class 细节）已省略。

---

## 1. 多周期期货分钟分区与原子合并（`repository.py`）

- **目标文件**：修改 `backend/app/repository.py`
- **变更语义**：保留既有 `save_futures_*` / `get_futures_*` 兼容；新增 `period` 参数（默认 `"1m"`）与 `upsert_futures_*` 统计返回；`1m` 读路径兼容 F1 旧目录 `date=YYYY-MM-DD/part.parquet`。
- **Review 关注点**：
  1. `overwrite` 与 `fill_missing` 的 `inserted / overwritten / skipped` 计数在单分区与跨分区合并下是否准确；
  2. `period="1m"` 读取时先查 `period=1m/` 再回退旧路径，而 `5m/15m/30m/60m` 绝不误读 `1m` 数据。

```python
# [拟议代码 — backend/app/repository.py]
from dataclasses import dataclass
from typing import Literal

FUTURES_MINUTE_PERIODS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "60m")
ConflictPolicy = Literal["overwrite", "fill_missing"]


@dataclass(frozen=True)
class FuturesWriteStats:
    total_rows: int
    written: int
    inserted: int
    overwritten: int
    skipped: int
    partitions: tuple[str, ...]


def _validate_futures_period(period: str) -> str:
    p = (period or "1m").strip().lower()
    if p not in FUTURES_MINUTE_PERIODS:
        raise ValueError(f"Unsupported futures minute period: {period!r}")
    return p


def _merge_by_policy(
    existing: pl.DataFrame | None,
    incoming: pl.DataFrame,
    *,
    key_cols: tuple[str, ...],
    policy: ConflictPolicy,
) -> tuple[pl.DataFrame, int, int, int]:
    """按主键与冲突策略合并，返回 (merged_df, inserted, overwritten, skipped)。"""
    deduped = incoming.unique(subset=list(key_cols), keep="last")
    if existing is None or existing.is_empty():
        return deduped.sort(list(key_cols)), deduped.height, 0, 0

    existing_keys = existing.select(list(key_cols)).unique()
    matched = deduped.join(existing_keys, on=list(key_cols), how="semi")
    new_only = deduped.join(existing_keys, on=list(key_cols), how="anti")

    if policy == "fill_missing":
        if new_only.is_empty():
            return existing, 0, 0, matched.height
        merged = pl.concat([existing, new_only], how="vertical").sort(list(key_cols))
        return merged, new_only.height, 0, matched.height

    # policy == "overwrite"
    kept_existing = existing.join(
        deduped.select(list(key_cols)), on=list(key_cols), how="anti"
    )
    merged = pl.concat([kept_existing, deduped], how="vertical").sort(list(key_cols))
    return merged, new_only.height, matched.height, 0


class KlineRepository:
    def _futures_minute_partition_file(
        self, trading_date: date, *, period: str = "1m", for_write: bool = False
    ) -> Path | None:
        p = _validate_futures_period(period)
        base = self._minute_dir_for("futures")
        modern = base / f"period={p}" / f"date={trading_date.isoformat()}" / "part.parquet"
        if for_write or modern.exists():
            return modern
        if p == "1m":
            legacy = base / f"date={trading_date.isoformat()}" / "part.parquet"
            if legacy.exists():
                return legacy
        return None

    def _refresh_futures_minute_view(self) -> None:
        base = self._minute_dir_for("futures")
        has_period_dirs = any(p.is_dir() and p.name.startswith("period=") for p in base.iterdir()) if base.exists() else False
        if has_period_dirs:
            glob = parquet_glob(base, "period=*/date=*/*.parquet")
            sql = (
                "CREATE OR REPLACE VIEW kline_futures_minute AS "
                f"SELECT * FROM read_parquet('{glob.replace(chr(39), chr(39)*2)}', union_by_name=true, hive_partitioning=true)"
            )
            with self.store._db_lock:
                self.store.db.execute(sql)
        else:
            self.refresh_view("kline_futures_minute", parquet_glob(base))

    def upsert_futures_minute(
        self,
        df: pl.DataFrame,
        *,
        period: str = "1m",
        conflict_policy: ConflictPolicy = "overwrite",
    ) -> FuturesWriteStats:
        p = _validate_futures_period(period)
        if df.is_empty():
            return FuturesWriteStats(0, 0, 0, 0, 0, ())
        if "trading_date" not in df.columns or df["trading_date"].null_count() > 0:
            raise ValueError("Futures minute DataFrame must have non-null 'trading_date' column")
        aligned = self._normalize_futures_minute_frame(df)
        inserted = overwritten = skipped = 0
        parts: list[str] = []
        base = self._minute_dir_for("futures")
        with self._write_lock:
            for td_df in aligned.partition_by("trading_date"):
                td = td_df["trading_date"][0]
                out = self._futures_minute_partition_file(td, period=p, for_write=True)
                assert out is not None
                out.parent.mkdir(parents=True, exist_ok=True)
                legacy = base / f"date={td.isoformat()}" / "part.parquet" if p == "1m" else None
                read_src = out if out.exists() else (legacy if legacy and legacy.exists() else None)
                existing = (
                    guarded_collect(scan_futures_minute_parquet(str(read_src), glob=False))
                    if read_src is not None
                    else None
                )
                merged, ins, ovw, skp = _merge_by_policy(
                    existing, td_df, key_cols=("symbol", "datetime"), policy=conflict_policy
                )
                if ins > 0 or ovw > 0 or (legacy is not None and legacy.exists() and not out.exists()):
                    self._atomic_write_parquet(merged, out)
                    parts.append(f"period={p}/date={td.isoformat()}")
                    if legacy is not None and legacy.exists():
                        legacy.unlink(missing_ok=True)
                        with suppress(OSError):
                            legacy.parent.rmdir()
                inserted += ins
                overwritten += ovw
                skipped += skp
        self._refresh_futures_minute_view()
        return FuturesWriteStats(
            total_rows=df.height,
            written=inserted + overwritten,
            inserted=inserted,
            overwritten=overwritten,
            skipped=skipped,
            partitions=tuple(parts),
        )

    def get_futures_minute_range(
        self,
        start_date: date,
        end_date: date,
        symbols: Sequence[str] | None = None,
        *,
        period: str = "1m",
    ) -> pl.DataFrame:
        p = _validate_futures_period(period)
        base = self._minute_dir_for("futures")
        by_date: dict[date, Path] = {}
        period_dir = base / f"period={p}"
        for root in ([period_dir, base] if p == "1m" else [period_dir]):
            if not root.exists():
                continue
            for child in sorted(root.iterdir()):
                if not child.is_dir() or not child.name.startswith("date="):
                    continue
                try:
                    part_date = date.fromisoformat(child.name[5:])
                except ValueError:
                    continue
                if start_date <= part_date <= end_date and part_date not in by_date:
                    part_file = child / "part.parquet"
                    if part_file.exists():
                        by_date[part_date] = part_file
        if not by_date:
            return pl.DataFrame(schema=FUTURES_MINUTE_STORAGE_SCHEMA)
        files = [str(by_date[d]) for d in sorted(by_date)]
        lf = scan_futures_minute_parquet(files, glob=False).filter(
            (pl.col("trading_date") >= start_date) & (pl.col("trading_date") <= end_date)
        )
        if symbols is not None:
            lf = lf.filter(pl.col("symbol").is_in(list(symbols)))
        return guarded_collect(lf.sort(["symbol", "datetime"]))
```

---

## 2. 离线历史数据导入器（`offline_import.py`）

- **目标文件**：新增 `backend/app/futures/offline_import.py`
- **职责**：Web 与 CLI 共用内核；负责上传暂存 token（≤50MB、30m TTL）、列映射推导、代码归一、时区转北京墙钟、夜盘 `trading_date` 归属、周期一致性校验、两阶段原子落盘与日K自动推导换月表。
- **Review 关注点**：
  1. `import_token` 严格校验 32 位 hex，拒绝路径穿越；
  2. Pass 1 全量校验失败时绝不触碰任何分区；
  3. 周期错配校验如何排除节间休市（如 10:15→10:30、11:30→13:30、夜盘→日盘）而不误报。

```python
# [拟议代码 — backend/app/futures/offline_import.py]
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import polars as pl

from app.futures.rollover import detect_rollover_events
from app.futures.sessions import resolve_trading_date
from app.futures.symbols import from_tqsdk_symbol, normalize_futures_symbol, parse_futures_symbol
from app.repository import ConflictPolicy, FUTURES_MINUTE_PERIODS, KlineRepository

DatasetType = Literal["daily", "minute", "rollover"]
PresetType = Literal["auto", "tqsdk", "standard"]

MAX_WEB_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
IMPORT_TOKEN_TTL_S = 1800.0
_TOKEN_RE = re.compile(r"^[a-f0-9]{32}$")
_BEIJING_TZ = ZoneInfo("Asia/Shanghai")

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


class OfflineImportValidationError(ValueError):
    def __init__(self, message: str, errors: list[dict]):
        super().__init__(message)
        self.errors = errors


def parse_timestamp_to_beijing_naive(value: object) -> tuple[datetime, bool]:
    """解析时间值并返回 (naive 北京墙钟 datetime, 是否发生时区/Unix 转换)。"""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(_BEIJING_TZ).replace(tzinfo=None), True
        return value, False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        if abs(num) >= 1e17:    # Unix ns (TqSdk 默认)
            sec = num / 1e9
        elif abs(num) >= 1e14:  # Unix us
            sec = num / 1e6
        elif abs(num) >= 1e11:  # Unix ms
            sec = num / 1e3
        elif abs(num) >= 1e9:   # Unix s
            sec = num
        else:
            raise ValueError(f"Unrecognized numeric timestamp: {value!r}")
        return datetime.fromtimestamp(sec, tz=UTC).astimezone(_BEIJING_TZ).replace(tzinfo=None), True

    text = str(value or "").strip()
    if not text:
        raise ValueError("Empty datetime value")
    # 支持 ISO-8601 带 Z 或偏移 (+08:00 / -05:00)
    iso_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    dt = datetime.fromisoformat(iso_text)
    if dt.tzinfo is not None:
        return dt.astimezone(_BEIJING_TZ).replace(tzinfo=None), True
    return dt, False


def _normalize_external_symbol(raw: str, *, exchange: str | None, ref_year: int | None) -> str:
    text = (raw or "").strip()
    if text.startswith(("KQ.m@", "KQ.i@")) or (
        "." in text and text.split(".", 1)[0].upper() in {"SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"}
    ):
        return from_tqsdk_symbol(text, ref_year=ref_year)
    return normalize_futures_symbol(text, exchange=exchange, ref_year=ref_year)


def _check_minute_period_consistency(
    rows_by_sym_td: dict[tuple[str, date], list[datetime]],
    declared_period: str,
) -> tuple[list[dict], list[str]]:
    """按众数 + 比例阈值校验周期一致性，兼容中国期货 10:15 休市前 30m/60m 截断 bar 与非活跃合约。

    返回 (blocking_errors, warnings)。
    """
    from collections import Counter

    expected_min = _PERIOD_MINUTES[declared_period]
    standard_periods = set(_PERIOD_MINUTES.values())
    deltas: list[int] = []
    for dts in rows_by_sym_td.values():
        if len(dts) < 2:
            continue
        ordered = sorted(set(dts))
        for prev, cur in zip(ordered, ordered[1:]):
            diff_s = (cur - prev).total_seconds()
            if 0 < diff_s <= 3600 and diff_s % 60 == 0:
                deltas.append(int(diff_s // 60))
    if len(deltas) < 3:
        return [], []

    counts = Counter(deltas)
    dominant_min, _ = counts.most_common(1)[0]
    finer_ratio = sum(1 for d in deltas if d < expected_min) / len(deltas)

    # 情况 A：更粗周期数据误选细周期（如 15m 数据误选 1m），众数为另一标准周期且完全无 expected_min 间隔
    if (
        dominant_min in standard_periods
        and dominant_min > expected_min
        and counts.get(expected_min, 0) == 0
    ):
        return ([{
            "row_no": 0,
            "field": "period",
            "value": declared_period,
            "reason": f"检测到分钟K主间隔为 {dominant_min}m，与所选周期 {declared_period} 不符",
        }], [])

    # 情况 B：更细周期数据误选粗周期（如 1m 数据误选 15m），排除节尾单根 15m/30m 截断 bar
    if dominant_min < expected_min and finer_ratio > 0.20:
        return ([{
            "row_no": 0,
            "field": "period",
            "value": declared_period,
            "reason": f"检测到分钟K主间隔为 {dominant_min}m（占比 {finer_ratio:.0%} 小于 {declared_period}），与所选周期不符",
        }], [])

    # 非活跃合约偶发跳分钟，不阻断，仅告警
    if dominant_min != expected_min:
        return ([], [f"检测到部分分钟K间隔为 {dominant_min}m（声明周期 {declared_period}），请确认是否为非活跃合约缺 bar"])
    return [], []


def derive_rollover_from_daily(
    repo: KlineRepository,
    *,
    products: list[str] | None = None,
    confirm_days: int = 2,
    conflict_policy: ConflictPolicy = "overwrite",
) -> dict:
    """基于本地 kline_futures_daily 自动推导主连换月表并合并写入 futures_rollover.parquet。"""
    daily_df = repo.get_futures_daily()
    if daily_df.is_empty():
        raise ValueError("本地尚无期货日K数据，无法推导主连换月表")

    target_products = {p.strip().upper() for p in products} if products else None
    groups: dict[tuple[str, str], list[str]] = {}
    for sym in daily_df["symbol"].unique().to_list():
        try:
            parsed = parse_futures_symbol(str(sym))
        except ValueError:
            continue
        if parsed.contract_type != "contract":
            continue
        prod_key = f"{parsed.product_id}.{parsed.exchange}"
        if target_products and prod_key not in target_products and parsed.product_id not in target_products:
            continue
        groups.setdefault((parsed.product_id, parsed.exchange), []).append(str(sym))

    frames: list[pl.DataFrame] = []
    warnings: list[str] = []
    skipped_products: list[str] = []

    for (product_id, exchange), syms in sorted(groups.items()):
        main_symbol = f"{product_id}888.{exchange}"
        sub = daily_df.filter(pl.col("symbol").is_in(syms))
        has_oi = sub["open_interest"].drop_nulls().filter(pl.col("open_interest") > 0).len() > 0
        metric: Literal["open_interest", "volume"] = "open_interest" if has_oi else "volume"
        if not has_oi:
            warnings.append(f"{main_symbol} 历史日K缺失持仓量，已降级按成交量推导换月")
        events = detect_rollover_events(
            sub, main_symbol=main_symbol, metric=metric, confirm_days=confirm_days, source="derived"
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
```

---

## 3. 通用插件凭据 Schema 扩展（`loader.py` + `api/settings.py`）

- **目标文件**：修改 `backend/app/data_providers/custom/loader.py`、`backend/app/api/settings.py`、`backend/app/main.py`
- **Review 关注点**：
  1. `credentials` 与既有 `api_key_env` 互不干扰；
  2. 探测失败绝不写入 `secrets.json`，刷新失败严格回滚旧值；
  3. 错误消息与响应对所有 `secret=True` 字段做脱敏替换。

```python
# [拟议代码 — backend/app/data_providers/custom/loader.py]
def _build_credentials_status(manifest: dict) -> list[dict]:
    """解析 plugin.yaml 的 credentials 声明并附带当前脱敏状态与来源（绝不返回明文）。"""
    raw_fields = manifest.get("credentials") or []
    if not isinstance(raw_fields, list):
        return []
    saved = secrets_store.load()
    result: list[dict] = []
    for item in raw_fields:
        if not isinstance(item, dict) or not item.get("key") or not item.get("env"):
            continue
        key = str(item["key"]).strip()
        env = str(item["env"]).strip()
        field_type = "password" if str(item.get("type", "text")).lower() == "password" else "text"
        is_secret = bool(item.get("secret", field_type == "password"))
        sec_val = str(saved.get(key) or "").strip()
        env_val = os.environ.get(env, "").strip()
        effective = sec_val or env_val
        source = "secrets" if sec_val else ("env" if env_val else "")
        result.append({
            "key": key,
            "env": env,
            "label": str(item.get("label") or key),
            "type": field_type,
            "required": bool(item.get("required", True)),
            "secret": is_secret,
            "placeholder": str(item.get("placeholder") or ""),
            "configured": bool(effective),
            "masked": secrets_store.mask(effective) if effective else "",
            "source": source,
        })
    return result


def probe_plugin_credentials(name: str, values: dict[str, str]) -> tuple[bool | None, str]:
    manifest = plugin_manifest(name)
    if manifest is None:
        return None, f"插件 '{name}' 不存在"
    schema = manifest.get("credentials") or []
    if not schema:
        return None, f"插件 '{name}' 未声明多字段凭据 Schema"
    secret_vals = [
        str(values.get(f["key"]) or "")
        for f in schema
        if f.get("secret", f.get("type") == "password") and values.get(f["key"])
    ]
    entry = str(manifest.get("entry") or "")
    module = importlib.import_module(entry.split(":", 1)[0])
    probe = getattr(module, "probe_credentials", None)
    if probe is None:
        return None, f"插件 '{name}' 未提供凭据探测函数"
    try:
        ok, reason = probe(values)
        msg = str(reason or "")
        for s in secret_vals:
            msg = msg.replace(s, "[已隐藏]")
        return (None if ok is None else bool(ok)), msg
    except Exception:  # noqa: BLE001 — 防止异常体泄漏凭据
        return None, "凭据探测未完成，请检查依赖与网络连接"


def close_all() -> None:
    """应用关闭时释放所有已加载数据源连接与后台线程（如 TqApi 工作线程）。"""
    for name, provider in list(_PROVIDERS.items()):
        try:
            provider.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("关闭数据源 %s 失败: %s", name, exc)


# [拟议代码 — backend/app/services/preferences.py]
def _validated_optional_provider(raw: str, pref_key: str) -> str:
    """期货可选源白名单校验：保留已声明但暂不可用的插件名，以支持前端展示「能力不可用」态。"""
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return ""
    try:
        from app.data_providers import custom as custom_sources
        allowed = set(custom_sources.names()) | {
            str(p.get("name") or "").lower() for p in custom_sources.list_plugins()
        }
    except Exception:  # noqa: BLE001
        allowed = set()
    if cleaned in allowed:
        return cleaned
    logger.warning("数据源偏好 %s=%r 不在已声明源列表 %s, 回退为空配置", pref_key, cleaned, sorted(allowed))
    return ""
```

---

## 4. 天勤免费版插件（`plugins/tqsdk/`）

- **目标文件**：新增 `backend/app/plugins/tqsdk/{plugin.yaml,requirements.txt,worker.py,provider.py}`
- **Review 关注点**：
  1. `TqWorkerThread` 单线程独占 `TqApi`，外部调用经 `Queue + Future` 带超时返回；
  2. `probe_credentials` 使用短生命周期线程，不污染或替换当前运行中的实例；
  3. 超过免费版 8000 根限制时显式报错/提示，绝不静默截断伪装完整历史。

```python
# [拟议代码 — backend/app/plugins/tqsdk/worker.py]
import queue
import threading
from concurrent.futures import Future
from typing import Any, Callable


class TqWorkerTimeoutError(TimeoutError):
    pass


class TqWorkerThread:
    """在独立 daemon 线程中运行 TqApi，隔离其内置 asyncio 事件循环。"""

    def __init__(self, api_factory: Callable[[], Any], *, startup_timeout: float = 15.0):
        self._api_factory = api_factory
        self._tasks: queue.Queue[tuple[Callable[[Any], Any], Future] | None] = queue.Queue()
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="tqsdk-worker", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout=startup_timeout):
            self.close()
            raise TqWorkerTimeoutError("天勤 TqApi 初始化超时")
        if self._startup_error is not None:
            raise self._startup_error

    def _run(self) -> None:
        api = None
        try:
            api = self._api_factory()
        except BaseException as exc:  # noqa: BLE001
            self._startup_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            while not self._closed.is_set():
                item = self._tasks.get()
                if item is None:
                    break
                fn, fut = item
                if fut.set_running_or_notify_cancel():
                    try:
                        fut.set_result(fn(api))
                    except BaseException as exc:  # noqa: BLE001
                        fut.set_exception(exc)
        finally:
            if api is not None:
                try:
                    api.close()
                except Exception:  # noqa: BLE001
                    pass

    def call(self, fn: Callable[[Any], Any], *, timeout: float = 30.0) -> Any:
        if self._closed.is_set() or not self._thread.is_alive():
            raise RuntimeError("TqSdk 工作线程已关闭")
        fut: Future = Future()
        self._tasks.put((fn, fut))
        try:
            return fut.result(timeout=timeout)
        except TimeoutError as exc:
            fut.cancel()
            raise TqWorkerTimeoutError(f"天勤请求超时（>{timeout:g}s）") from exc

    def close(self, *, join_timeout: float = 5.0) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        self._tasks.put(None)
        if self._thread.is_alive():
            self._thread.join(timeout=join_timeout)
```

```python
# [拟议代码 — backend/app/plugins/tqsdk/provider.py (核心契约片段)]
FREE_TIER_MAX_BARS = 8000
_PERIOD_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "60m": 3600}


def availability() -> tuple[bool, str]:
    if importlib.util.find_spec("tqsdk") is None:
        return False, "未检测到 tqsdk 依赖，请先安装 tqsdk"
    user = secrets_store.get_env_backed_secret("tqsdk_user", "TQSDK_USER")
    pwd = secrets_store.get_env_backed_secret("tqsdk_password", "TQSDK_PASSWORD")
    if not user or not pwd:
        return False, "未配置快期账号或密码（可在下方表单填写，或配置 TQSDK_USER / TQSDK_PASSWORD）"
    return True, "ok"


def probe_credentials(values: dict[str, str]) -> tuple[bool, str]:
    if importlib.util.find_spec("tqsdk") is None:
        return False, "未检测到 tqsdk 依赖，请先安装 tqsdk"
    user = (values.get("tqsdk_user") or "").strip()
    pwd = (values.get("tqsdk_password") or "").strip()
    if not user or not pwd:
        return False, "快期账号和密码不能为空"

    def _factory():
        from tqsdk import TqApi, TqAuth
        return TqApi(auth=TqAuth(user, pwd))

    worker = None
    try:
        worker = TqWorkerThread(_factory, startup_timeout=15.0)
        return True, "ok"
    except TqWorkerTimeoutError:
        return False, "连接天勤服务器超时，请检查网络后重试"
    except Exception as exc:  # noqa: BLE001
        return False, f"快期鉴权失败: {exc}"
    finally:
        if worker is not None:
            worker.close()


class TqSdkProvider:
    """天勤量化（TqSdk 免费版）内置期货数据源 Provider。"""

    name = "tqsdk"
    _DATASETS = ("futures_instruments", "futures_daily", "futures_minute", "futures_realtime")

    def __init__(self, *, api_factory: Callable[[str, str], Any] | None = None) -> None:
        self.config = SimpleNamespace(datasets=dict.fromkeys(self._DATASETS, {}))
        self._api_factory = api_factory
        self._worker_lock = threading.Lock()
        self._worker: TqWorkerThread | None = None

    def _ensure_worker(self) -> TqWorkerThread:
        with self._worker_lock:
            if self._worker is None or not self._worker._thread.is_alive():
                user = secrets_store.get_env_backed_secret("tqsdk_user", "TQSDK_USER")
                pwd = secrets_store.get_env_backed_secret("tqsdk_password", "TQSDK_PASSWORD")
                if not user or not pwd:
                    raise ProviderRequestError("天勤快期账号或密码未配置")
                factory = (
                    (lambda: self._api_factory(user, pwd))
                    if self._api_factory is not None
                    else (lambda: self._default_api_factory(user, pwd))
                )
                self._worker = TqWorkerThread(factory, startup_timeout=15.0)
            return self._worker

    def _run_on_worker(self, fn: Callable[[Any], Any], *, timeout: float = 30.0) -> Any:
        try:
            return self._ensure_worker().call(fn, timeout=timeout)
        except TqWorkerTimeoutError as exc:
            self.close()  # 超时/断连回收坏 worker，下次请求懒重建；本次 fail-closed
            raise ProviderRequestError(str(exc)) from exc
        except ProviderRequestError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise ProviderRequestError(f"天勤数据请求失败（不自动切换其他源）: {exc}") from exc

    @staticmethod
    def _estimate_bars(start_dt: datetime, end_dt: datetime, period: str) -> int:
        # 保守按每自然日 5/7 交易日估算（日K 1 根/日；分钟K按每交易日最多 600 分钟估算）
        days = max((end_dt.date() - start_dt.date()).days + 1, 1)
        trading_days = max(int(days * 5 / 7) + 1, 1)
        if period == "daily":
            return trading_days
        return trading_days * max(600 // _PERIOD_MINUTES[period], 1)

    def get_futures_instruments(self, symbols: list[str] | None = None) -> pl.DataFrame:
        return self._run_on_worker(lambda api: self._fetch_instruments(api, symbols))

    def get_futures_daily(
        self, symbols: list[str], start_date: date | None = None, end_date: date | None = None
    ) -> pl.DataFrame:
        if start_date and end_date:
            est = self._estimate_bars(
                datetime.combine(start_date, time.min), datetime.combine(end_date, time.max), "daily"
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
        if start_dt and end_dt and self._estimate_bars(start_dt, end_dt, period) > FREE_TIER_MAX_BARS:
            raise ProviderRequestError(
                f"天勤免费版单合约最多约 {FREE_TIER_MAX_BARS} 根 {period} K 线，请求区间超出免费版深度；"
                "请改选更大周期（15m/60m）或使用「离线历史数据导入」"
            )
        return self._run_on_worker(lambda api: self._fetch_minute(api, symbols, start_dt, end_dt, period))

    def get_futures_realtime(self, symbols: list[str]) -> list[dict]:
        return self._run_on_worker(lambda api: self._fetch_realtime(api, symbols), timeout=15.0)

    def close(self) -> None:
        with self._worker_lock:
            if self._worker is not None:
                self._worker.close()
                self._worker = None
```

---

## 5. AkShare 期货插件（`akshare_futures/`）

- **目标文件**：新增 `backend/app/plugins/akshare_futures/{plugin.yaml,requirements.txt,provider.py}`
- **Review 关注点**：
  1. 严格通过 `to_akshare_symbol` 映射（`888` → `{PRODUCT}0`，`999` 直接 fail-closed 报错）；
  2. 维表补齐缺失字段调用 F1 `specs.resolve_instrument_spec`，绝不硬编码品种乘数/保证金。

```python
# [拟议代码 — backend/app/plugins/akshare_futures/provider.py (核心契约片段)]
class AkShareFuturesProvider:
    name = "akshare_futures"

    def __init__(self) -> None:
        self.config = SimpleNamespace(
            datasets={"futures_daily": {}, "futures_instruments": {}}
        )

    def get_futures_daily(
        self,
        symbols: list[str],
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pl.DataFrame:
        import akshare as ak  # 延迟导入，避免缺依赖时影响应用启动

        frames: list[pl.DataFrame] = []
        errors: list[str] = []
        for sym in symbols:
            parsed = parse_futures_symbol(sym)
            try:
                ak_sym = to_akshare_symbol(parsed.symbol)  # 999 指数此处抛出 ValueError
            except ValueError as exc:
                raise ProviderRequestError(str(exc)) from exc
            try:
                pdf = (
                    ak.futures_main_sina(symbol=ak_sym)
                    if parsed.contract_type == "main"
                    else ak.futures_zh_daily_sina(symbol=ak_sym)
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{parsed.symbol}: {exc}")
                continue
            if pdf is None or pdf.empty:
                continue
            norm = _normalize_ak_daily_df(pdf, parsed.symbol, start_date, end_date)
            if not norm.is_empty():
                frames.append(norm)

        if not frames:
            detail = "; ".join(errors[:3]) if errors else "上游返回空数据"
            raise ProviderRequestError(f"AkShare 期货日K拉取失败（不自动切换其他源）: {detail}")
        return pl.concat(frames, how="vertical").sort(["symbol", "date"])

    def close(self) -> None:
        pass
```

---

## 6. 期货同步接线与专属 API（`kline_sync.py` + `api/futures.py`）

- **目标文件**：修改 `backend/app/services/kline_sync.py`、`backend/app/main.py`；新增 `backend/app/api/futures.py`
- **Review 关注点**：
  1. `_resolve_futures_provider` 严格按 `capability_gate` + 生效源名路由，绝不回退 TickFlow 或其他期货源；
  2. `api/futures.py` 所有写接口挂载 `dependencies=_MANAGE`。

```python
# [拟议代码 — backend/app/services/kline_sync.py (新增期货同步分支)]
def _resolve_futures_provider(cap_id: str) -> tuple[str, Any]:
    """解析期货能力生效 Provider；未配置或不可用时直接 fail-closed，严禁静默跨源回退。"""
    from app.data_providers import custom as custom_sources
    from app.data_providers.capabilities import capability_gate

    usable, gate_label = capability_gate(cap_id)
    getter_map = {
        "futures_instruments": preferences.get_futures_instruments_provider,
        "futures_daily": preferences.get_futures_daily_provider,
        "futures_minute": preferences.get_futures_minute_provider,
    }
    provider_name = getter_map[cap_id]()
    if not usable or not provider_name:
        logger.warning("期货同步不可用: %s", gate_label)
        raise DailySourceUnavailableError(f"{gate_label}，请在「设置 → 数据源」配置可用提供方")
    if not custom_sources.provider_has_dataset(provider_name, cap_id):
        logger.warning("期货同步源 %s 未声明 %s 能力（禁止跨源回退）", provider_name, cap_id)
        raise DailySourceUnavailableError(f"数据源 {provider_name} 未提供 {cap_id} 能力")
    return provider_name, custom_sources.get_provider(provider_name)


def sync_futures_daily(
    repo: KlineRepository,
    *,
    symbols: list[str] | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    include_expired: bool = False,
) -> dict:
    provider_name, provider = _resolve_futures_provider("futures_daily")
    if symbols:
        target_symbols = list(symbols)
    else:
        inst = repo.get_futures_instruments()
        if not include_expired and not inst.is_empty():
            today = cn_today()
            inst = inst.filter(pl.col("expire_date").is_null() | (pl.col("expire_date") >= today))
        target_symbols = inst["symbol"].to_list()
    if not target_symbols:
        raise ValueError("本地尚无可用期货合约维表，请先同步期货合约维表或指定合约列表")
    logger.info("期货日K同步开始: provider=%s symbols=%d", provider_name, len(target_symbols))
    df = provider.get_futures_daily(target_symbols, start_date=start_date, end_date=end_date)
    if df is None or df.is_empty():
        raise ProviderRequestError(f"数据源 {provider_name} 返回空期货日K数据（不自动切换其他源）")
    stats = repo.upsert_futures_daily(df, conflict_policy="overwrite")
    return {
        "sync_type": "daily",
        "provider": provider_name,
        "symbols_requested": len(target_symbols),
        "symbols_succeeded": df["symbol"].n_unique(),
        "rows_written": stats.written,
        "inserted": stats.inserted,
        "overwritten": stats.overwritten,
        "skipped": stats.skipped,
        "warnings": [],
    }
```

[返回主技术方案](TECH_DESIGN.md)
