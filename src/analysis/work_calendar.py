"""Local work-calendar selection and non-working day reasons."""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
import os
import subprocess
import sys

from .timezones import swedish_public_holidays

CALENDARS = {"SE": "Sweden", "US": "United States", "NONE": "Weekends only"}


def _home_region() -> str:
    if sys.platform == "win32":
        import ctypes

        region = ctypes.create_unicode_buffer(16)
        if ctypes.windll.kernel32.GetUserDefaultGeoName(region, len(region)):
            return region.value
        return ""

    if sys.platform == "darwin":
        locale_name = subprocess.check_output(
            ["/usr/bin/defaults", "read", "-g", "AppleLocale"],
            stderr=subprocess.DEVNULL, text=True, timeout=2,
        ).strip()
    else:
        locale_name = os.getenv("LC_ALL") or os.getenv("LC_TIME") or os.getenv("LANG") or ""

    # Accept both en_US.UTF-8 and language-script-region identifiers.
    identifier = locale_name.split("@", 1)[0].split(".", 1)[0]
    parts = identifier.replace("-", "_").split("_")
    return parts[-1] if len(parts) > 1 else ""


def local_calendar() -> str:
    """Use the user's home region, never the current time zone or network."""
    try:
        region = _home_region().upper()
    except (AttributeError, OSError, subprocess.SubprocessError, UnicodeError):
        return "NONE"
    return region if region in CALENDARS else "NONE"


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@lru_cache(maxsize=32)
def _us_federal_holidays(year: int) -> frozenset[date]:
    """Observed federal holidays for a Monday–Friday schedule."""
    def monday(month: int, start: int) -> date:
        first = date(year, month, start)
        return first + timedelta(days=-first.weekday() % 7)

    thanksgiving_week = date(year, 11, 22)
    holidays = {
        _observed(date(year, 1, 1)),
        monday(2, 15),  # Washington's Birthday
        monday(5, 25),  # Memorial Day
        _observed(date(year, 7, 4)),
        monday(9, 1),   # Labor Day
        monday(10, 8),  # Columbus Day
        _observed(date(year, 11, 11)),
        thanksgiving_week + timedelta(days=(3 - thanksgiving_week.weekday()) % 7),
        _observed(date(year, 12, 25)),
    }
    if year >= 1986:
        holidays.add(monday(1, 15))  # Martin Luther King Jr. Day
    if year >= 2021:
        holidays.add(_observed(date(year, 6, 19)))  # Juneteenth
    # A Saturday New Year's Day is observed in the preceding year.
    december_31 = date(year, 12, 31)
    if december_31.weekday() == 4:
        holidays.add(december_31)
    return frozenset(holidays)


def day_off(day: date, code: str) -> str | None:
    """Return the reason for a day off, or None for a working day."""
    if code == "SE" and day.month == 12:
        if day.day == 24:
            return "Christmas Eve"
        if day.day == 31:
            return "New Year's Eve"
    if day.weekday() >= 5:
        return "Weekend"
    if code == "SE" and day in swedish_public_holidays(day.year):
        return "Public holiday"
    if code == "US" and day in _us_federal_holidays(day.year):
        return "Public holiday"
    return None
