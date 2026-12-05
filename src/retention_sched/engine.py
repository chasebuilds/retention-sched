"""Evaluate every record against the schedule, holds and exceptions as of a date.

Statuses:

* ``eligible``       retention has run out (eligible_on <= as_of) and no hold applies
* ``retained``       eligible_on is in the future
* ``permanent``      the governing series is permanent
* ``event_pending``  the trigger event has no date yet, so the clock has not started
* ``no_rule``        a governing series has no usable retention rule (fix the schedule)
* ``unmapped``       the record names no known series
* ``on_hold``        an active legal hold covers the record; ``base_status`` keeps what it
                     would be without the hold

Functions are called through the module (``dates.add_duration``, ``hold_active``...) so the
eval harness can inject bugs with ``unittest.mock.patch`` and check that the differential
test notices.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from . import dates
from .expr import Rule
from .model import Hold, Issue, Record, RetentionException, Schedule, Series

# Rank for "longest retention wins": bigger rank is longer.
RANK = {"no_rule": 4, "permanent": 3, "pending": 2, "date": 1}


@dataclass
class Candidate:
    series_id: str
    kind: str  # date | permanent | pending | no_rule
    eligible_on: date | None
    pending_event: str | None
    action: str
    rule_text: str


@dataclass
class Result:
    record: Record
    status: str
    base_status: str
    eligible_on: date | None
    action: str
    series_id: str
    rule_text: str
    pending_event: str | None
    hold_ids: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)

    def as_row(self) -> dict[str, str]:
        r = self.record
        return {
            "record_id": r.record_id,
            "status": self.status,
            "base_status": self.base_status,
            "eligible_on": self.eligible_on.isoformat() if self.eligible_on else "",
            "action": self.action,
            "series_id": self.series_id,
            "rule": self.rule_text,
            "pending_event": self.pending_event or "",
            "hold_ids": ";".join(self.hold_ids),
            "owner": r.owner,
            "system": r.system,
            "created": r.created.isoformat() if r.created else "",
            "mapped_series": ";".join(r.series_ids),
            "flags": ";".join(self.flags),
        }


RESULT_FIELDS = [
    "record_id", "status", "base_status", "eligible_on", "action", "series_id", "rule", "pending_event",
    "hold_ids", "owner", "system", "created", "mapped_series", "flags",
]


@dataclass
class Evaluation:
    as_of: date
    schedule: Schedule
    results: list[Result]
    issues: list[Issue]
    holds: list[Hold]

    def by_status(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.results:
            out[r.status] = out.get(r.status, 0) + 1
        return out


def candidate_for(rule: Rule, record: Record, cutoff: str, schedule: Schedule) -> tuple[str, date | None, str | None]:
    """(kind, eligible_on, pending_event) for one rule applied to one record."""
    if rule.permanent:
        return "permanent", None, None
    trigger = record.created if rule.trigger == "created" else record.events.get(rule.trigger)
    if trigger is None:
        return "pending", None, rule.trigger
    start = dates.cutoff_start(trigger, cutoff, schedule.fiscal_year_end)
    return "date", dates.add_duration(start, rule.duration, schedule.day_overflow), None


def series_candidate(series: Series, record: Record, schedule: Schedule) -> Candidate:
    if series.rule is None:
        return Candidate(series.series_id, "no_rule", None, None, series.disposition, series.retention_text)
    kind, when, pending = candidate_for(series.rule, record, schedule.cutoff_for(series), schedule)
    return Candidate(series.series_id, kind, when, pending, series.disposition, series.rule.text)


def pick_winner(cands: list[Candidate]) -> Candidate:
    """Longest retention wins: no_rule > permanent > pending > latest date. Ties keep inventory order."""
    best = cands[0]
    for c in cands[1:]:
        if RANK[c.kind] > RANK[best.kind] or (
            c.kind == best.kind == "date" and c.eligible_on > best.eligible_on  # type: ignore[operator]
        ):
            best = c
    return best


def hold_active(hold: Hold, as_of: date) -> bool:
    """Active from ``start`` (inclusive) until ``release`` (exclusive). No start = always active."""
    if hold.start is not None and hold.start > as_of:
        return False
    return hold.release is None or as_of < hold.release


def hold_matches(hold: Hold, record: Record) -> bool:
    """Named record ids always match. Otherwise every scope dimension that is set must match.
    A record with no created date matches a date-range scope (preserve when unsure)."""
    if record.record_id in hold.record_ids:
        return True
    if not hold.scoped:
        return False
    if hold.series and not set(hold.series) & set(record.series_ids):
        return False
    if hold.custodians and record.owner not in hold.custodians:
        return False
    if record.created is not None:
        if hold.date_from and record.created < hold.date_from:
            return False
        if hold.date_to and record.created > hold.date_to:
            return False
    return True


def is_eligible(eligible_on: date, as_of: date) -> bool:
    return eligible_on <= as_of


def evaluate_record(
    record: Record,
    schedule: Schedule,
    active: list[Hold],
    exceptions: list[RetentionException],
    as_of: date,
) -> tuple[Result, list[Issue]]:
    issues: list[Issue] = []
    flags: list[str] = []
    known = [schedule.series[s] for s in record.series_ids if s in schedule.series]
    unknown = [s for s in record.series_ids if s not in schedule.series]
    if unknown:
        flags.append("unknown_series")
        issues.append(
            Issue("error", "unknown-series", record.record_id, f"maps to unknown series {', '.join(unknown)}")
        )
    if not known:
        base = Result(record, "unmapped", "unmapped", None, "", "", "", None, flags=flags)
        if not record.series_ids:
            issues.append(Issue("error", "unmapped-record", record.record_id, "record has no series_id"))
    else:
        cands = [series_candidate(s, record, schedule) for s in known]
        win = pick_winner(cands)
        if len(cands) > 1:
            flags.append("multi_series")
            issues.append(
                Issue(
                    "info",
                    "multi-series",
                    record.record_id,
                    f"mapped to {', '.join(c.series_id for c in cands)}; longest retention wins: {win.series_id}",
                )
            )
        kind, when, pending, text = win.kind, win.eligible_on, win.pending_event, win.rule_text
        for x in exceptions:
            if x.override is not None:
                flags.append("exception_override")
                text = x.override.text
                kind, when, pending = candidate_for(
                    x.override, record, schedule.cutoff_for(schedule.series[win.series_id]), schedule
                )
            if x.retain_until is not None and kind == "date" and when < x.retain_until:  # type: ignore[operator]
                flags.append("exception_floor")
                when = x.retain_until
        if kind == "no_rule":
            status = "no_rule"
            issues.append(Issue("error", "no-rule", record.record_id, f"series {win.series_id} has no usable rule"))
        elif kind == "permanent":
            status = "permanent"
        elif kind == "pending":
            status = "event_pending"
            flags.append("event_pending")
        else:
            status = "eligible" if is_eligible(when, as_of) else "retained"  # type: ignore[arg-type]
        base = Result(record, status, status, when, win.action, win.series_id, text, pending, flags=flags,
                      candidates=cands)
    hold_ids = [h.hold_id for h in active if hold_matches(h, record)]
    if hold_ids:
        base.hold_ids = hold_ids
        base.status = "on_hold"
    return base, issues


def evaluate(
    schedule: Schedule,
    records: Iterable[Record],
    holds: Iterable[Hold] = (),
    exceptions: Iterable[RetentionException] = (),
    as_of: date | None = None,
) -> Evaluation:
    as_of = as_of or date.today()
    holds = list(holds)
    active = [h for h in holds if hold_active(h, as_of)]
    by_record: dict[str, list[RetentionException]] = {}
    for x in exceptions:
        by_record.setdefault(x.record_id, []).append(x)
    results: list[Result] = []
    issues: list[Issue] = []
    for rec in records:
        res, iss = evaluate_record(rec, schedule, active, by_record.get(rec.record_id, []), as_of)
        results.append(res)
        issues.extend(iss)
    return Evaluation(as_of, schedule, results, issues, holds)
