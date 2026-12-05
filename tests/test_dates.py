"""Every expected date below was worked out by hand on a calendar, not by the code under test."""

from datetime import date

import pytest

from retention_sched.dates import add_duration, add_months, cutoff_start, parse_date, parse_fy_end
from retention_sched.engine import candidate_for
from retention_sched.expr import parse_retention
from retention_sched.model import Record, Schedule


def due(text, created=None, events=None, cutoff="exact", fy=(12, 31), overflow="clamp"):
    sched = Schedule("t", {}, None, cutoff, fy, overflow)
    rec = Record("R1", ("S",), "", "", created, events or {})
    return candidate_for(parse_retention(text), rec, cutoff, sched)


# --- each expression form, exact cutoff ---------------------------------------------------------

def test_years_after_event():
    assert due("7y after event:contract_end", events={"contract_end": date(2018, 5, 10)}) == ("date", date(2025, 5, 10), None)


def test_years_after_created():
    assert due("3y after created", created=date(2020, 3, 15)) == ("date", date(2023, 3, 15), None)


def test_permanent():
    assert due("permanent", created=date(2020, 1, 1)) == ("permanent", None, None)


def test_until_superseded_plus_one_year():
    assert due("until superseded + 1y", events={"superseded": date(2021, 3, 31)}) == ("date", date(2022, 3, 31), None)


def test_until_superseded_missing_event_is_pending():
    assert due("until superseded + 1y", created=date(2020, 1, 1)) == ("pending", None, "superseded")


def test_missing_trigger_event_is_pending():
    assert due("7y after event:contract_end", created=date(2010, 1, 1)) == ("pending", None, "contract_end")


def test_missing_created_is_pending():
    assert due("3y after created") == ("pending", None, "created")


def test_months_days_weeks():
    assert due("18m after created", created=date(2020, 8, 31)) == ("date", date(2022, 2, 28), None)
    assert due("30d after created", created=date(2020, 2, 1)) == ("date", date(2020, 3, 2), None)
    assert due("2w after created", created=date(2019, 12, 25)) == ("date", date(2020, 1, 8), None)
    assert due("1y6m after created", created=date(2020, 2, 29)) == ("date", date(2021, 8, 29), None)


# --- leap days and short months -----------------------------------------------------------------

def test_leap_day_plus_one_year_clamps_to_feb_28():
    assert add_months(date(2020, 2, 29), 12) == date(2021, 2, 28)


def test_leap_day_plus_one_year_rolls_to_mar_1():
    assert add_months(date(2020, 2, 29), 12, "roll") == date(2021, 3, 1)


def test_leap_day_plus_four_years_stays_feb_29():
    assert add_months(date(2020, 2, 29), 48) == date(2024, 2, 29)
    assert add_months(date(2020, 2, 29), 48, "roll") == date(2024, 2, 29)


def test_century_rules():
    assert add_months(date(1996, 2, 29), 48) == date(2000, 2, 29)  # 2000 is a leap year
    assert add_months(date(2096, 2, 29), 48) == date(2100, 2, 28)  # 2100 is not
    assert add_months(date(2096, 2, 29), 48, "roll") == date(2100, 3, 1)


def test_jan_31_plus_one_month():
    assert add_months(date(2023, 1, 31), 1) == date(2023, 2, 28)
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert add_months(date(2023, 1, 31), 1, "roll") == date(2023, 3, 1)
    assert add_months(date(2023, 3, 31), 1) == date(2023, 4, 30)


def test_days_added_after_months():
    # Jan 31 + 1m clamps to Feb 28, then +1d is Mar 1. Days first would give Feb 1 + 1m = Mar 1 too,
    # so use a case where order matters: Jan 30 + 1m1d.
    from retention_sched.dates import Duration

    assert add_duration(date(2023, 1, 30), Duration(0, 1, 1)) == date(2023, 3, 1)  # Feb 28 + 1d
    assert add_duration(date(2023, 1, 30), Duration(0, 1, 2)) == date(2023, 3, 2)


def test_leap_day_plus_days_crosses_correctly():
    assert due("1d after created", created=date(2024, 2, 28)) == ("date", date(2024, 2, 29), None)
    assert due("365d after created", created=date(2024, 2, 29)) == ("date", date(2025, 2, 28), None)


# --- cutoff conventions -------------------------------------------------------------------------

def test_calendar_year_cutoff():
    assert cutoff_start(date(2018, 5, 10), "calendar_year") == date(2019, 1, 1)
    assert cutoff_start(date(2019, 12, 31), "calendar_year") == date(2020, 1, 1)
    assert due("3y after created", created=date(2018, 5, 10), cutoff="calendar_year") == ("date", date(2022, 1, 1), None)


def test_fiscal_year_cutoff_june_30():
    fy = (6, 30)
    assert cutoff_start(date(2018, 5, 10), "fiscal_year", fy) == date(2018, 7, 1)
    assert cutoff_start(date(2018, 6, 30), "fiscal_year", fy) == date(2018, 7, 1)
    assert cutoff_start(date(2018, 7, 1), "fiscal_year", fy) == date(2019, 7, 1)
    assert due("3y after created", created=date(2018, 5, 10), cutoff="fiscal_year", fy=fy) == ("date", date(2021, 7, 1), None)


def test_fiscal_year_end_feb_28_with_leap_trigger():
    fy = (2, 28)
    assert cutoff_start(date(2024, 2, 28), "fiscal_year", fy) == date(2024, 2, 29)
    assert cutoff_start(date(2024, 2, 29), "fiscal_year", fy) == date(2025, 3, 1)


def test_calendar_cutoff_with_leap_day_trigger_and_roll():
    # Cutoff moves the start to Jan 1, so the leap day no longer matters.
    assert due("1y after created", created=date(2020, 2, 29), cutoff="calendar_year", overflow="roll") == (
        "date", date(2022, 1, 1), None)


def test_parse_fy_end_rejects_feb_29():
    assert parse_fy_end("06-30") == (6, 30)
    with pytest.raises(ValueError):
        parse_fy_end("02-29")
    with pytest.raises(ValueError):
        parse_fy_end("13-01")


def test_parse_date_forms():
    assert parse_date("2024-02-29") == date(2024, 2, 29)
    assert parse_date("2024/2/9") == date(2024, 2, 9)
    assert parse_date("2024-02-29T10:00:00") == date(2024, 2, 29)
    assert parse_date("") is None
    with pytest.raises(ValueError):
        parse_date("2023-02-29")
    with pytest.raises(ValueError):
        parse_date("29/02/2024")
