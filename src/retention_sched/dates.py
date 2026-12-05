"""Date arithmetic for retention periods.

Rules (documented in the README, tested in tests/test_dates.py):

* Years and months are combined into one month count and added first, then days.
  ``1y6m`` after 2020-02-29 is 18 months later (2021-08-29), not "1 year, clamp, then 6 months".
* When the target month is shorter than the start day (Jan 31 + 1 month, Feb 29 + 1 year),
  ``day_overflow`` decides: ``clamp`` gives the last day of the target month, ``roll`` gives
  the first day of the following month.
* The retention clock starts at the trigger date (``exact``), or on the first day after the
  calendar year (``calendar_year``) or fiscal year (``fiscal_year``) that contains the trigger.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

OVERFLOW_MODES = ("clamp", "roll")
CUTOFF_MODES = ("exact", "calendar_year", "fiscal_year")

_ISO = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T].*)?$")


@dataclass(frozen=True)
class Duration:
    years: int = 0
    months: int = 0
    days: int = 0

    @property
    def total_months(self) -> int:
        return self.years * 12 + self.months

    def __str__(self) -> str:
        parts = [f"{v}{u}" for v, u in ((self.years, "y"), (self.months, "m"), (self.days, "d")) if v]
        return "".join(parts) or "0d"


def is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def days_in_month(year: int, month: int) -> int:
    if month == 2:
        return 29 if is_leap(year) else 28
    return 30 if month in (4, 6, 9, 11) else 31


def add_months(d: date, months: int, overflow: str = "clamp") -> date:
    index = d.year * 12 + (d.month - 1) + months
    year, month0 = divmod(index, 12)
    month = month0 + 1
    if not 1 <= year <= 9998:
        raise ValueError(f"date out of range adding {months} months to {d.isoformat()}")
    last = days_in_month(year, month)
    if d.day <= last:
        return date(year, month, d.day)
    if overflow == "roll":
        return date(year, month, last) + timedelta(days=1)
    return date(year, month, last)


def add_duration(d: date, dur: Duration, overflow: str = "clamp") -> date:
    return add_months(d, dur.total_months, overflow) + timedelta(days=dur.days)


def parse_fy_end(text: str) -> tuple[int, int]:
    """Parse a fiscal year end like ``06-30``. Feb 29 is refused (it does not exist every year)."""
    m = re.fullmatch(r"\s*(\d{1,2})-(\d{1,2})\s*", str(text))
    if not m:
        raise ValueError(f"fiscal_year_end must look like MM-DD, got {text!r}")
    month, day = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12 or not 1 <= day <= days_in_month(2001, month):
        raise ValueError(f"fiscal_year_end {text!r} is not a day that exists every year")
    return month, day


def cutoff_start(trigger: date, mode: str = "exact", fy_end: tuple[int, int] = (12, 31)) -> date:
    """First day the retention clock runs, given the trigger date and cutoff convention."""
    if mode == "exact":
        return trigger
    if mode == "calendar_year":
        return date(trigger.year + 1, 1, 1)
    if mode == "fiscal_year":
        month, day = fy_end
        end = date(trigger.year, month, day)
        if end < trigger:
            end = date(trigger.year + 1, month, day)
        return end + timedelta(days=1)
    raise ValueError(f"unknown cutoff mode {mode!r}; use one of {', '.join(CUTOFF_MODES)}")


def parse_date(value: object) -> date | None:
    """Parse ISO-ish dates (``2024-02-29``, ``2024/2/29``, datetimes). Blank gives None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    m = _ISO.match(text)
    if not m:
        raise ValueError(f"not a date (expected YYYY-MM-DD): {text!r}")
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError as exc:
        raise ValueError(f"not a real calendar date: {text!r} ({exc})") from None
