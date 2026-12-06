"""Tests for futures night-session state machine and independent realtime preferences (T1 / AC-02)."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from app.futures.sessions import (
    SessionProfile,
    active_profiles_at,
    build_unbounded_trading_day_fn,
    is_profile_active_at,
    next_open_label,
    resolve_active_trading_date,
)


def _weekday_only(d: date) -> bool:
    return d.weekday() < 5


class TestSessionStateMachine:
    """AC-02: Night-session state machine and tiered session contraction."""

    def test_10_20_commodity_break_cffex_active(self):
        # 2026-04-08 is Wednesday
        dt = datetime(2026, 4, 8, 10, 20)
        state, active = active_profiles_at(dt, is_trading_day_fn=_weekday_only)
        assert state == "day_trading"
        assert SessionProfile.CFFEX_EQUITY in active
        assert SessionProfile.CFFEX_BOND in active
        assert SessionProfile.DAY_COMMODITY not in active
        assert SessionProfile.NIGHT_2300 not in active
        assert SessionProfile.NIGHT_0100 not in active
        assert SessionProfile.NIGHT_0230 not in active

    def test_12_00_lunch_and_03_00_closed(self):
        state_lunch, active_lunch = active_profiles_at(
            datetime(2026, 4, 8, 12, 0), is_trading_day_fn=_weekday_only
        )
        assert state_lunch == "closed"
        assert active_lunch == frozenset()
        assert next_open_label(datetime(2026, 4, 8, 12, 0), is_trading_day_fn=_weekday_only) == "13:00"

        state_early, active_early = active_profiles_at(
            datetime(2026, 4, 8, 3, 0), is_trading_day_fn=_weekday_only
        )
        assert state_early == "closed"
        assert active_early == frozenset()
        assert next_open_label(datetime(2026, 4, 8, 3, 0), is_trading_day_fn=_weekday_only) == "09:00"

    def test_night_tiered_contraction(self):
        # 21:15 -> all 3 night profiles active, CFFEX inactive
        state_2115, active_2115 = active_profiles_at(
            datetime(2026, 4, 8, 21, 15), is_trading_day_fn=_weekday_only
        )
        assert state_2115 == "night_trading"
        assert active_2115 == frozenset({
            SessionProfile.NIGHT_2300,
            SessionProfile.NIGHT_0100,
            SessionProfile.NIGHT_0230,
        })

        # 23:30 -> NIGHT_2300 closed; NIGHT_0100 & NIGHT_0230 active
        state_2330, active_2330 = active_profiles_at(
            datetime(2026, 4, 8, 23, 30), is_trading_day_fn=_weekday_only
        )
        assert state_2330 == "night_trading"
        assert active_2330 == frozenset({
            SessionProfile.NIGHT_0100,
            SessionProfile.NIGHT_0230,
        })

        # 01:30 -> only NIGHT_0230 active
        state_0130, active_0130 = active_profiles_at(
            datetime(2026, 4, 9, 1, 30), is_trading_day_fn=_weekday_only
        )
        assert state_0130 == "night_trading"
        assert active_0130 == frozenset({SessionProfile.NIGHT_0230})

    def test_friday_night_and_saturday_early_morning_belong_to_monday(self):
        # 2026-04-10 is Friday; 2026-04-11 is Saturday; 2026-04-13 is Monday
        known_days = {date(2026, 4, 8), date(2026, 4, 9), date(2026, 4, 10)}
        is_td = build_unbounded_trading_day_fn(known_days)

        # Friday 21:30 -> does NOT raise ValueError even though max_day == Friday
        fri_night = datetime(2026, 4, 10, 21, 30)
        state, active = active_profiles_at(fri_night, is_trading_day_fn=is_td)
        assert state == "night_trading"
        assert SessionProfile.NIGHT_2300 in active
        assert resolve_active_trading_date(fri_night, is_trading_day_fn=is_td) == date(2026, 4, 13)

        # Saturday 01:30 -> NIGHT_0230 active, trading_date == Monday
        sat_early = datetime(2026, 4, 11, 1, 30)
        assert is_profile_active_at(sat_early, SessionProfile.NIGHT_0230, is_trading_day_fn=is_td)
        assert not is_profile_active_at(sat_early, SessionProfile.NIGHT_0100, is_trading_day_fn=is_td)
        assert resolve_active_trading_date(sat_early, is_trading_day_fn=is_td) == date(2026, 4, 13)

        # Saturday 10:00 daytime -> closed, active trading_date falls back to Friday
        sat_day = datetime(2026, 4, 11, 10, 0)
        assert active_profiles_at(sat_day, is_trading_day_fn=is_td) == ("closed", frozenset())
        assert resolve_active_trading_date(sat_day, is_trading_day_fn=is_td) == date(2026, 4, 10)
        assert next_open_label(sat_day, is_trading_day_fn=is_td) == "09:00"

    def test_pre_holiday_evening_has_no_night_session(self):
        # Simulate Friday 2026-04-30 followed by holiday 2026-05-01..05-05, next trading day 2026-05-06
        trading_set = {date(2026, 4, 29), date(2026, 4, 30), date(2026, 5, 6)}
        is_td = build_unbounded_trading_day_fn(trading_set)

        # Pre-holiday evening 21:15 -> closed
        assert active_profiles_at(datetime(2026, 4, 30, 21, 15), is_trading_day_fn=is_td) == (
            "closed",
            frozenset(),
        )
        # Next early morning 01:30 -> also closed because prev day had no night session
        assert not is_profile_active_at(
            datetime(2026, 5, 1, 1, 30), SessionProfile.NIGHT_0230, is_trading_day_fn=is_td
        )
        # Afternoon 16:00 on pre-holiday day -> next open is 09:00 (not 21:00)
        assert next_open_label(datetime(2026, 4, 30, 16, 0), is_trading_day_fn=is_td) == "09:00"


class TestFuturesRealtimePreferences:
    """FR-10: Independent futures realtime preferences."""

    def test_defaults_and_roundtrip(self, tmp_path, monkeypatch):
        from app.config import settings
        from app.services import preferences

        monkeypatch.setattr(settings, "data_dir", tmp_path)
        preferences._invalidate_cache()

        assert preferences.get_futures_realtime_enabled() is False
        assert preferences.get_futures_realtime_interval() == pytest.approx(3.0)
        assert preferences.get_futures_subscribe_main_contracts() is True
        assert preferences.get_futures_subscribe_limit() == 120

        saved = preferences.set_futures_realtime_prefs(
            enabled=True,
            interval_s=5.0,
            subscribe_main_contracts=False,
            subscribe_limit=80,
        )
        assert saved == {
            "futures_realtime_enabled": True,
            "futures_realtime_interval": 5.0,
            "futures_subscribe_main_contracts": False,
            "futures_subscribe_limit": 80,
        }
        # Stock realtime toggle remains untouched
        assert preferences.get_realtime_quotes_enabled() is False

        # Clamping boundaries
        clamped = preferences.set_futures_realtime_prefs(interval_s=0.1, subscribe_limit=9999)
        assert clamped["futures_realtime_interval"] == pytest.approx(1.0)
        assert clamped["futures_subscribe_limit"] == 500
