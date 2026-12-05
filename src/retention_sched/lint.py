"""Static checks on a schedule, its holds and an inventory, before any dates are computed."""

from __future__ import annotations

from collections.abc import Iterable

from .model import DISPOSITIONS, Hold, Issue, Record, Schedule


def lint_schedule(schedule: Schedule) -> list[Issue]:
    issues = list(schedule.issues)
    known = schedule.known_events()
    for s in schedule.series.values():
        if s.rule is None:
            code = "no-retention" if not s.retention_text else "bad-expression"
            issues.append(Issue("error", code, s.series_id, s.rule_error or "no retention period"))
        else:
            ev = s.rule.event
            if ev is not None and ev not in known:
                issues.append(
                    Issue("error", "unknown-event", s.series_id,
                          f"rule {s.retention_text!r} uses event {ev!r}, which the schedule does not declare")
                )
            if ev is not None and s.trigger_events and ev not in s.trigger_events:
                issues.append(
                    Issue("warning", "event-not-listed", s.series_id,
                          f"rule uses {ev!r} but trigger_events lists {', '.join(s.trigger_events)}")
                )
            if s.rule.permanent and s.disposition == "destroy":
                issues.append(Issue("warning", "permanent-destroy", s.series_id,
                                    "permanent series has disposition 'destroy'; it will never be eligible"))
        if s.disposition not in DISPOSITIONS:
            issues.append(Issue("error", "bad-disposition", s.series_id,
                                f"disposition {s.disposition!r} must be one of {', '.join(DISPOSITIONS)}"))
        if s.cutoff and s.cutoff not in ("exact", "calendar_year", "fiscal_year"):
            issues.append(Issue("error", "bad-setting", s.series_id, f"cutoff {s.cutoff!r} is not recognised"))
        if not s.citation:
            issues.append(Issue("info", "no-citation", s.series_id, "no citation text recorded"))
    for e in schedule.events or ():
        if not any(s.rule and s.rule.event == e for s in schedule.series.values()):
            issues.append(Issue("info", "unused-event", e, "declared event type is not used by any rule"))
    return issues


def lint_holds(schedule: Schedule, holds: Iterable[Hold], records: Iterable[Record] | None = None) -> list[Issue]:
    issues: list[Issue] = []
    ids = {r.record_id for r in records} if records is not None else None
    seen: set[str] = set()
    for h in holds:
        if h.hold_id in seen:
            issues.append(Issue("error", "duplicate-hold", h.hold_id, "hold id appears more than once"))
        seen.add(h.hold_id)
        for s in h.series:
            if s not in schedule.series:
                issues.append(Issue("error", "hold-unknown-series", h.hold_id, f"hold scope names unknown series {s}"))
        if ids is not None:
            missing = sorted(r for r in h.record_ids if r not in ids)
            if missing:
                issues.append(Issue("warning", "hold-unknown-record", h.hold_id,
                                    f"{len(missing)} named record(s) not in inventory: {', '.join(missing[:5])}"))
        if not h.scoped and not h.record_ids:
            issues.append(Issue("error", "hold-empty-scope", h.hold_id, "hold names no series, records, custodians or dates"))
        if h.start is None:
            issues.append(Issue("warning", "hold-no-start", h.hold_id, "no start date; treated as always active"))
        if h.start and h.release and h.release < h.start:
            issues.append(Issue("error", "hold-release-before-start", h.hold_id, "release date is before start date"))
        if h.date_from and h.date_to and h.date_to < h.date_from:
            issues.append(Issue("error", "hold-bad-range", h.hold_id, "date_to is before date_from"))
    return issues


def lint_inventory(schedule: Schedule, records: Iterable[Record]) -> list[Issue]:
    issues: list[Issue] = []
    known_events = schedule.known_events()
    undeclared: dict[str, int] = {}
    for r in records:
        for e in r.events:
            if e not in known_events:
                undeclared[e] = undeclared.get(e, 0) + 1
        if r.created is None:
            issues.append(Issue("warning", "no-created-date", r.record_id, "record has no created date"))
        for e, d in r.events.items():
            if r.created and d < r.created:
                issues.append(Issue("warning", "event-before-created", r.record_id, f"event {e} ({d}) precedes created"))
    for e, n in sorted(undeclared.items()):
        issues.append(Issue("warning", "undeclared-event-column", f"event:{e}",
                            f"{n} record(s) carry an event the schedule does not declare"))
    return issues


def count_levels(issues: Iterable[Issue]) -> dict[str, int]:
    out = {"error": 0, "warning": 0, "info": 0}
    for i in issues:
        out[i.level] = out.get(i.level, 0) + 1
    return out
