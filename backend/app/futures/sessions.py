"""China futures trading session profiles and night-session trading_date attribution.

All minute timestamps are strictly Beijing wall-clock naive ``datetime`` values.
Night sessions (``>= 18:00``) belong to the next trading day; early-morning
sessions (``< 06:00``) belong to the current date if it is a trading day, or
otherwise the next trading day (e.g. Saturday 01:30 -> Monday).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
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


def build_unbounded_trading_day_fn(
    known_trading_days: Collection[date] | None,
) -> Callable[[date], bool]:
    """Convert a finite historical trading-day set into an unbounded predicate.

    Within ``[min_day, max_day]``, look up the known calendar; outside that range
    (e.g. night session looking ahead to next Monday), fall back to ``d.weekday() < 5``.
    """
    days = frozenset(known_trading_days) if known_trading_days else frozenset()
    if not days:
        return _default_weekday_checker
    min_day, max_day = min(days), max(days)

    def _check(d: date) -> bool:
        if min_day <= d <= max_day:
            return d in days
        return d.weekday() < 5

    return _check


def _in_window(t: time, start: time, end: time) -> bool:
    """Closed-interval check; ``end == time(0, 0)`` represents ``24:00``."""
    if end == time(0, 0):
        return t >= start
    return start <= t <= end


def is_profile_active_at(
    dt: datetime,
    profile: SessionProfile | str,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> bool:
    """Return True if Beijing wall-clock *dt* is inside an active window for *profile*."""
    bj = ensure_beijing_naive(dt)
    prof = SessionProfile(profile)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    t = bj.time()
    cal = bj.date()

    for win in SESSION_TEMPLATES[prof]:
        if not win.is_night:
            if checker(cal) and _in_window(t, win.start, win.end):
                return True
        elif win.start >= NIGHT_START_CUTOFF:
            if has_night_session_on(cal, prof, is_trading_day_fn=checker) and _in_window(t, win.start, win.end):
                return True
        else:
            prev_cal = cal - timedelta(days=1)
            if has_night_session_on(prev_cal, prof, is_trading_day_fn=checker) and _in_window(t, win.start, win.end):
                return True
    return False


def active_profiles_at(
    dt: datetime,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> tuple[str, frozenset[SessionProfile]]:
    """Return ``(session_state, active_profiles)`` at Beijing timestamp *dt*.

    - ``10:20`` on a trading day -> ``("day_trading", {CFFEX_EQUITY, CFFEX_BOND})``
    - ``12:00`` / ``03:00`` -> ``("closed", frozenset())``
    - ``21:15`` -> ``("night_trading", {NIGHT_2300, NIGHT_0100, NIGHT_0230})``
    - ``23:30`` -> ``("night_trading", {NIGHT_0100, NIGHT_0230})``
    - ``01:30`` -> ``("night_trading", {NIGHT_0230})``
    """
    bj = ensure_beijing_naive(dt)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    active = frozenset(
        p for p in SessionProfile
        if is_profile_active_at(bj, p, is_trading_day_fn=checker)
    )
    if not active:
        return "closed", active
    t = bj.time()
    is_night = t >= NIGHT_START_CUTOFF or t < EARLY_MORNING_CUTOFF
    return ("night_trading" if is_night else "day_trading"), active


def next_open_label(
    dt: datetime,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> str:
    """Return the next session opening ``HH:MM`` label (Beijing time) when market is closed."""
    bj = ensure_beijing_naive(dt)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    cal = bj.date()
    t = bj.time()

    if checker(cal):
        if t < time(9, 0):
            return "09:00"
        if t < time(13, 0):
            return "13:00"
        if t < time(21, 0) and has_night_session_on(
            cal, SessionProfile.NIGHT_2300, is_trading_day_fn=checker
        ):
            return "21:00"
    return "09:00"


def resolve_active_trading_date(
    dt: datetime,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> date:
    """Safe trading-date resolution for realtime snapshots and intraday default date.

    - Trading-day daytime and night sessions (including Friday night / Saturday early morning):
      identical to ``resolve_trading_date``.
    - Non-trading-day daytime (``06:00 <= t < 18:00`` and not a trading day):
      explicitly walks backward to the most recent completed trading day.
    """
    bj = ensure_beijing_naive(dt)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    t = bj.time()
    cal = bj.date()
    if EARLY_MORNING_CUTOFF <= t < NIGHT_START_CUTOFF and not checker(cal):
        cur = cal - timedelta(days=1)
        for _ in range(30):
            if checker(cur):
                return cur
            cur -= timedelta(days=1)
        return cal
    return resolve_trading_date(bj, is_trading_day_fn=checker)
