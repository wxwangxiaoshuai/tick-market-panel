"""China futures trading session profiles and night-session trading_date attribution.

All minute timestamps are strictly Beijing wall-clock naive ``datetime`` values.
Night sessions (``>= 18:00``) belong to the next trading day; early-morning
sessions (``< 06:00``) belong to the current date if it is a trading day, or
otherwise the next trading day (e.g. Saturday 01:30 -> Monday).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

_BEIJING_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_START_CUTOFF = time(18, 0)
EARLY_MORNING_CUTOFF = time(6, 0)


class SessionProfile(StrEnum):
    """Standard China futures trading session templates."""

    DAY_COMMODITY = "DAY_COMMODITY"
    NIGHT_2300 = "NIGHT_2300"
    NIGHT_0100 = "NIGHT_0100"
    NIGHT_0230 = "NIGHT_0230"
    CFFEX_EQUITY = "CFFEX_EQUITY"
    CFFEX_BOND = "CFFEX_BOND"


@dataclass(frozen=True)
class SessionWindow:
    """A continuous trading interval in Beijing wall-clock time.

    ``end == time(0, 0)`` represents midnight ``24:00`` for overnight splits.
    """

    start: time
    end: time
    is_night: bool = False


_COMMODITY_DAY: tuple[SessionWindow, ...] = (
    SessionWindow(time(9, 0), time(10, 15), is_night=False),
    SessionWindow(time(10, 30), time(11, 30), is_night=False),
    SessionWindow(time(13, 30), time(15, 0), is_night=False),
)

SESSION_TEMPLATES: dict[SessionProfile, tuple[SessionWindow, ...]] = {
    SessionProfile.DAY_COMMODITY: _COMMODITY_DAY,
    SessionProfile.NIGHT_2300: (
        SessionWindow(time(21, 0), time(23, 0), is_night=True),
        *_COMMODITY_DAY,
    ),
    SessionProfile.NIGHT_0100: (
        SessionWindow(time(21, 0), time(0, 0), is_night=True),
        SessionWindow(time(0, 0), time(1, 0), is_night=True),
        *_COMMODITY_DAY,
    ),
    SessionProfile.NIGHT_0230: (
        SessionWindow(time(21, 0), time(0, 0), is_night=True),
        SessionWindow(time(0, 0), time(2, 30), is_night=True),
        *_COMMODITY_DAY,
    ),
    SessionProfile.CFFEX_EQUITY: (
        SessionWindow(time(9, 30), time(11, 30), is_night=False),
        SessionWindow(time(13, 0), time(15, 0), is_night=False),
    ),
    SessionProfile.CFFEX_BOND: (
        SessionWindow(time(9, 30), time(11, 30), is_night=False),
        SessionWindow(time(13, 0), time(15, 15), is_night=False),
    ),
}

_NIGHT_PROFILES: frozenset[SessionProfile] = frozenset({
    SessionProfile.NIGHT_2300,
    SessionProfile.NIGHT_0100,
    SessionProfile.NIGHT_0230,
})


def ensure_beijing_naive(dt: datetime) -> datetime:
    """Convert aware datetimes to Asia/Shanghai and return naive Beijing wall-clock time."""
    if dt.tzinfo is not None:
        return dt.astimezone(_BEIJING_TZ).replace(tzinfo=None)
    return dt


def _default_weekday_checker(d: date) -> bool:
    return d.weekday() < 5


def _build_trading_day_checker(
    trading_days: Sequence[date] | set[date] | None,
    is_trading_day_fn: Callable[[date], bool] | None,
) -> Callable[[date], bool]:
    if trading_days is not None and is_trading_day_fn is not None:
        raise ValueError("Provide at most one of trading_days or is_trading_day_fn")
    if is_trading_day_fn is not None:
        return is_trading_day_fn
    if trading_days is not None:
        day_set = set(trading_days)
        if not day_set:
            raise ValueError("trading_days cannot be empty")
        min_day = min(day_set)
        max_day = max(day_set)

        def _checked(d: date) -> bool:
            if d < min_day or d > max_day:
                raise ValueError(
                    f"Date {d.isoformat()} is outside provided trading_days range "
                    f"[{min_day.isoformat()}, {max_day.isoformat()}]"
                )
            return d in day_set

        return _checked
    return _default_weekday_checker


def next_trading_day(
    d: date,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
    max_lookahead_days: int = 30,
) -> date:
    """Return the first trading day strictly after *d*."""
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    cur = d + timedelta(days=1)
    for _ in range(max_lookahead_days):
        if checker(cur):
            return cur
        cur += timedelta(days=1)
    raise ValueError(
        f"No trading day found within {max_lookahead_days} days after {d.isoformat()}"
    )


def resolve_trading_date(
    dt: datetime,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> date:
    """Attribute a Beijing wall-clock timestamp to its futures ``trading_date``.

    Rules:
    - ``t >= 18:00``: belongs to ``next_trading_day(d)`` (e.g. Friday night -> Monday).
    - ``t < 06:00``: belongs to ``d`` if ``d`` is a trading day, else ``next_trading_day(d)``
      (e.g. Saturday 01:30 -> Monday).
    - ``06:00 <= t < 18:00``: belongs to ``d`` if ``d`` is a trading day, else raises
      ``ValueError`` (fail-closed).
    """
    bj = ensure_beijing_naive(dt)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    d = bj.date()
    t = bj.time()

    if t >= NIGHT_START_CUTOFF:
        return next_trading_day(d, is_trading_day_fn=checker)
    if t < EARLY_MORNING_CUTOFF:
        return d if checker(d) else next_trading_day(d, is_trading_day_fn=checker)
    if not checker(d):
        raise ValueError(
            f"Daytime timestamp on non-trading day cannot be attributed: {bj.isoformat()}"
        )
    return d


def has_night_session_on(
    calendar_date: date,
    profile: SessionProfile | str,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> bool:
    """Return True if *calendar_date* evening has a night session for *profile*.

    China futures exchanges suspend the night session on the last trading day
    before any statutory public holiday (including single mid-week holidays).
    Normal gap to the next trading day is 3 calendar days on Friday and 1 day
    on Monday-Thursday; any gap larger than that indicates a statutory holiday.
    """
    prof = SessionProfile(profile)
    if prof not in _NIGHT_PROFILES:
        return False
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    if not checker(calendar_date):
        return False

    nxt = next_trading_day(calendar_date, is_trading_day_fn=checker)
    expected_gap = 3 if calendar_date.weekday() == 4 else 1
    return (nxt - calendar_date).days <= expected_gap
