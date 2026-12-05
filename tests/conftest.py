from datetime import date

import pytest

from retention_sched.dates import parse_date
from retention_sched.expr import parse_retention
from retention_sched.model import Hold, Record, RetentionException, Schedule, Series


def series(sid, retention, disposition="destroy", events=(), cutoff=None):
    try:
        rule, err = (parse_retention(retention), None) if retention else (None, "no retention period")
    except ValueError as exc:
        rule, err = None, str(exc)
    return Series(sid, sid.title(), retention, rule, err, tuple(events), disposition, "", cutoff)


def schedule(*items, cutoff="exact", events=None):
    return Schedule("test", {s.series_id: s for s in items}, events, cutoff, (6, 30), "clamp")


def record(rid, series_ids, created="2015-01-01", owner="Custodian 01", system="Share", **events):
    return Record(rid, tuple(series_ids.split(";")) if series_ids else (), system, owner, parse_date(created),
                  {k: parse_date(v) for k, v in events.items()})


def hold(hid, series=(), record_ids=(), custodians=(), date_from=None, date_to=None, start="2020-01-01", release=None):
    return Hold(hid, hid, tuple(series), frozenset(record_ids), frozenset(custodians), parse_date(date_from),
                parse_date(date_to), parse_date(start), parse_date(release))


def exception(rid, override="", retain_until=None):
    return RetentionException("X", rid, override, parse_retention(override) if override else None,
                              parse_date(retain_until), "")


@pytest.fixture
def as_of():
    return date(2026, 12, 1)
