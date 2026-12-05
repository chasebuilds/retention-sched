"""Read schedules, inventories, holds and exceptions from TOML, CSV or xlsx."""

from __future__ import annotations

import csv
import re
import tomllib
from datetime import date, datetime
from pathlib import Path

from .dates import CUTOFF_MODES, OVERFLOW_MODES, parse_date, parse_fy_end
from .expr import RetentionSyntaxError, parse_retention
from .model import DISPOSITIONS, Hold, Issue, Record, RetentionException, Schedule, Series

_SPLIT = re.compile(r"[;|]")


def split_list(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [str(v) for v in value] if isinstance(value, (list, tuple)) else _SPLIT.split(str(value))
    return tuple(i.strip() for i in items if str(i).strip())


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def read_table(path: str | Path) -> list[dict[str, str]]:
    """Rows of a CSV or xlsx file as dicts of stripped strings, header names lower-cased."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise SystemExit("reading .xlsx needs the optional extra: pip install 'retention-sched[xlsx]'") from exc
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            rows = list(wb.worksheets[0].iter_rows(values_only=True))
        finally:
            wb.close()
        if not rows:
            return []
        header = [_cell(h).lower() for h in rows[0]]
        out = []
        for row in rows[1:]:
            values = [_cell(v) for v in row]
            if not any(values):
                continue
            out.append({h: (values[i] if i < len(values) else "") for i, h in enumerate(header) if h})
        return out
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        return [
            {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
            for row in reader
            if any((v or "").strip() for v in row.values() if isinstance(v, str))
        ]


def _date_field(row: dict, key: str, subject: str, issues: list[Issue]) -> date | None:
    try:
        return parse_date(row.get(key))
    except ValueError as exc:
        issues.append(Issue("error", "bad-date", subject, f"{key}: {exc}"))
        return None


def _make_series(raw: dict, issues: list[Issue], where: str) -> Series | None:
    sid = str(raw.get("id") or raw.get("series_id") or "").strip()
    if not sid:
        issues.append(Issue("error", "series-missing-id", where, "series entry has no id"))
        return None
    text = str(raw.get("retention") or "").strip()
    rule, err = None, None
    if not text:
        err = "no retention period"
    else:
        try:
            rule = parse_retention(text)
        except RetentionSyntaxError as exc:
            err = exc.one_line()
    disposition = str(raw.get("disposition") or "").strip().lower()
    cutoff = str(raw.get("cutoff") or "").strip().lower() or None
    return Series(
        series_id=sid,
        title=str(raw.get("title") or "").strip(),
        retention_text=text,
        rule=rule,
        rule_error=err,
        trigger_events=tuple(e.lower() for e in split_list(raw.get("trigger_events"))),
        disposition=disposition,
        citation=str(raw.get("citation") or "").strip(),
        cutoff=cutoff,
    )


def load_schedule(
    path: str | Path,
    *,
    cutoff: str | None = None,
    fiscal_year_end: str | None = None,
    day_overflow: str | None = None,
) -> Schedule:
    """Load a schedule from TOML (``[schedule]`` + ``[[series]]``) or CSV (one series per row)."""
    path = Path(path)
    issues: list[Issue] = []
    settings: dict = {}
    raw_series: list[dict] = []
    if path.suffix.lower() == ".toml":
        with path.open("rb") as fh:
            data = tomllib.load(fh)
        settings = dict(data.get("schedule", {}))
        raw_series = list(data.get("series", []))
    else:
        raw_series = read_table(path)
    name = str(settings.get("name") or path.stem)
    cut = (cutoff or settings.get("cutoff") or "exact").lower()
    overflow = (day_overflow or settings.get("day_overflow") or "clamp").lower()
    fy_text = fiscal_year_end or settings.get("fiscal_year_end") or "12-31"
    if cut not in CUTOFF_MODES:
        issues.append(Issue("error", "bad-setting", "schedule", f"cutoff {cut!r} not one of {CUTOFF_MODES}"))
        cut = "exact"
    if overflow not in OVERFLOW_MODES:
        issues.append(
            Issue("error", "bad-setting", "schedule", f"day_overflow {overflow!r} not one of {OVERFLOW_MODES}")
        )
        overflow = "clamp"
    try:
        fy = parse_fy_end(fy_text)
    except ValueError as exc:
        issues.append(Issue("error", "bad-setting", "schedule", str(exc)))
        fy = (12, 31)
    events = settings.get("events")
    declared = tuple(str(e).strip().lower() for e in events) if events is not None else None

    series: dict[str, Series] = {}
    for n, raw in enumerate(raw_series, start=1):
        s = _make_series(raw, issues, f"series #{n}")
        if s is None:
            continue
        if s.series_id in series:
            issues.append(Issue("error", "duplicate-series", s.series_id, "series id appears more than once"))
            continue
        series[s.series_id] = s
    return Schedule(name, series, declared, cut, fy, overflow, issues)


def load_inventory(path: str | Path) -> tuple[list[Record], list[Issue]]:
    """Inventory columns: record_id, series_id (``;`` separated for multi-mapping), system
    (or location), owner, created, and one ``event:<name>`` column per event type."""
    issues: list[Issue] = []
    records: list[Record] = []
    seen: set[str] = set()
    for n, row in enumerate(read_table(path), start=2):
        rid = row.get("record_id", "")
        if not rid:
            issues.append(Issue("error", "record-missing-id", f"row {n}", "record has no record_id"))
            continue
        if rid in seen:
            issues.append(Issue("error", "duplicate-record", rid, "record id appears more than once; kept first"))
            continue
        seen.add(rid)
        events = {}
        for key, value in row.items():
            if key.startswith("event:") and value:
                d = _date_field(row, key, rid, issues)
                if d:
                    events[key[6:].strip()] = d
        records.append(
            Record(
                record_id=rid,
                series_ids=split_list(row.get("series_id")),
                system=row.get("system") or row.get("location") or "",
                owner=row.get("owner", ""),
                created=_date_field(row, "created", rid, issues),
                events=events,
            )
        )
    return records, issues


def _holds_rows(path: Path) -> list[dict]:
    if path.suffix.lower() == ".toml":
        with path.open("rb") as fh:
            return list(tomllib.load(fh).get("hold", []))
    return read_table(path)


def load_holds(path: str | Path) -> tuple[list[Hold], list[Issue]]:
    """Hold columns: hold_id, title, series, record_ids, custodians (``;`` lists),
    date_from / date_to (on the record's created date), start, release."""
    issues: list[Issue] = []
    holds: list[Hold] = []
    for n, raw in enumerate(_holds_rows(Path(path)), start=1):
        row = {str(k).lower(): v for k, v in raw.items()}
        hid = str(row.get("hold_id") or "").strip()
        if not hid:
            issues.append(Issue("error", "hold-missing-id", f"hold #{n}", "hold has no hold_id"))
            continue
        h = Hold(
            hold_id=hid,
            title=str(row.get("title") or "").strip(),
            series=split_list(row.get("series")),
            record_ids=frozenset(split_list(row.get("record_ids"))),
            custodians=frozenset(split_list(row.get("custodians"))),
            date_from=_date_field(row, "date_from", hid, issues),
            date_to=_date_field(row, "date_to", hid, issues),
            start=_date_field(row, "start", hid, issues),
            release=_date_field(row, "release", hid, issues),
        )
        holds.append(h)
    return holds, issues


def load_exceptions(path: str | Path) -> tuple[list[RetentionException], list[Issue]]:
    """Exception columns: exception_id, record_id, override (a retention expression that
    replaces the schedule rule for this record), retain_until (a floor date), reason."""
    issues: list[Issue] = []
    out: list[RetentionException] = []
    for n, row in enumerate(read_table(path), start=2):
        xid = row.get("exception_id") or f"row {n}"
        rid = row.get("record_id", "")
        if not rid:
            issues.append(Issue("error", "exception-missing-record", xid, "exception has no record_id"))
            continue
        text = row.get("override", "")
        rule = None
        if text:
            try:
                rule = parse_retention(text)
            except RetentionSyntaxError as exc:
                issues.append(Issue("error", "bad-exception", xid, exc.one_line()))
                continue
        until = _date_field(row, "retain_until", xid, issues)
        if rule is None and until is None:
            issues.append(Issue("warning", "empty-exception", xid, "exception has neither override nor retain_until"))
        out.append(RetentionException(xid, rid, text, rule, until, row.get("reason", "")))
    return out, issues


def disposition_ok(value: str) -> bool:
    return value in DISPOSITIONS
