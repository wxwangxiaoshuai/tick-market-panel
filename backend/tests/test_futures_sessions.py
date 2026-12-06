"""Tests for China futures session profiles and night-session trading_date attribution."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app.futures.sessions import (
    SESSION_TEMPLATES,
    SessionProfile,
    ensure_beijing_naive,
    has_night_session_on,
    resolve_trading_date,
)


class TestSessionTemplates:
    def test_all_six_profiles_registered(self):
        assert set(SESSION_TEMPLATES.keys()) == {
            SessionProfile.DAY_COMMODITY,
            SessionProfile.NIGHT_2300,
            SessionProfile.NIGHT_0100,
            SessionProfile.NIGHT_0230,
            SessionProfile.CFFEX_EQUITY,
            SessionProfile.CFFEX_BOND,
        }


class TestBeijingWallClock:
    def test_utc_aware_converted_to_beijing_naive(self):
        # 2026-04-06 13:05 UTC == 2026-04-06 21:05 Beijing
        utc_dt = datetime(2026, 4, 6, 13, 5, tzinfo=UTC)
        bj = ensure_beijing_naive(utc_dt)
        assert bj == datetime(2026, 4, 6, 21, 5)
        assert bj.tzinfo is None

    def test_naive_preserved_as_beijing_wall_clock(self):
        dt = datetime(2026, 4, 6, 9, 35)
        assert ensure_beijing_naive(dt) == dt


class TestResolveTradingDate:
    def test_weekday_daytime_and_night_attribution(self):
        # 2026-04-06 is Monday
        assert resolve_trading_date(datetime(2026, 4, 6, 9, 30)) == date(2026, 4, 6)
        assert resolve_trading_date(datetime(2026, 4, 6, 21, 5)) == date(2026, 4, 7)
        assert resolve_trading_date(datetime(2026, 4, 7, 1, 30)) == date(2026, 4, 7)

    def test_friday_night_and_saturday_early_morning_belong_to_monday(self):
        # 2026-04-10 is Friday, 2026-04-11 is Saturday, 2026-04-13 is Monday
        assert resolve_trading_date(datetime(2026, 4, 10, 21, 5)) == date(2026, 4, 13)
        assert resolve_trading_date(datetime(2026, 4, 11, 1, 30)) == date(2026, 4, 13)
        assert resolve_trading_date(datetime(2026, 4, 11, 2, 29)) == date(2026, 4, 13)

    def test_utc_timestamp_night_session_attributed_in_beijing_time(self):
        # Friday 2026-04-10 13:05 UTC == Friday 21:05 Beijing -> Monday 2026-04-13
        utc_dt = datetime(2026, 4, 10, 13, 5, tzinfo=UTC)
        assert resolve_trading_date(utc_dt) == date(2026, 4, 13)

    def test_daytime_on_non_trading_day_fails_closed(self):
        # Saturday 2026-04-11 10:00
        with pytest.raises(ValueError, match="non-trading day"):
            resolve_trading_date(datetime(2026, 4, 11, 10, 0))

    def test_injected_calendar_skips_statutory_holidays(self):
        # Suppose 2026-05-01..05-05 are Labour Day holidays; next trading day is 2026-05-06
        cal = {date(2026, 4, 30), date(2026, 5, 6), date(2026, 5, 7)}
        assert resolve_trading_date(
            datetime(2026, 4, 30, 21, 0), trading_days=cal
        ) == date(2026, 5, 6)

    def test_outside_injected_trading_days_range_fails_closed(self):
        cal = {date(2026, 4, 6), date(2026, 4, 7)}
        with pytest.raises(ValueError, match="outside provided trading_days range"):
            resolve_trading_date(datetime(2026, 4, 7, 21, 5), trading_days=cal)


class TestHasNightSessionOn:
    def test_day_only_profiles_always_false(self):
        assert not has_night_session_on(date(2026, 4, 6), SessionProfile.DAY_COMMODITY)
        assert not has_night_session_on(date(2026, 4, 6), SessionProfile.CFFEX_EQUITY)
        assert not has_night_session_on(date(2026, 4, 6), SessionProfile.CFFEX_BOND)

    def test_normal_weekday_and_friday_have_night_session(self):
        # Normal week Mon-Fri + next Mon
        cal = {
            date(2026, 4, 6),
            date(2026, 4, 7),
            date(2026, 4, 8),
            date(2026, 4, 9),
            date(2026, 4, 10),
            date(2026, 4, 13),
        }
        assert has_night_session_on(
            date(2026, 4, 6), SessionProfile.NIGHT_2300, trading_days=cal
        )
        assert has_night_session_on(
            date(2026, 4, 10), SessionProfile.NIGHT_0230, trading_days=cal
        )
        # Weekend itself has no night session
        assert not has_night_session_on(
            date(2026, 4, 11), SessionProfile.NIGHT_2300, trading_days=cal
        )

    def test_midweek_single_day_holiday_suspends_night_session(self):
        # Wednesday 2026-04-08 is a single-day statutory holiday -> Tuesday 04-07 has no night
        cal = {
            date(2026, 4, 6),
            date(2026, 4, 7),
            date(2026, 4, 9),
            date(2026, 4, 10),
        }
        assert has_night_session_on(
            date(2026, 4, 6), SessionProfile.NIGHT_2300, trading_days=cal
        )
        assert not has_night_session_on(
            date(2026, 4, 7), SessionProfile.NIGHT_2300, trading_days=cal
        )

    def test_friday_before_monday_holiday_suspends_night_session(self):
        # Monday 2026-04-13 is a holiday -> Friday 04-10 next trading day is Tuesday 04-14 (gap=4 > 3)
        cal = {date(2026, 4, 10), date(2026, 4, 14)}
        assert not has_night_session_on(
            date(2026, 4, 10), SessionProfile.NIGHT_0100, trading_days=cal
        )
