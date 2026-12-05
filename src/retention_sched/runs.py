"""Disposition runs (what is eligible now, grouped for sign-off) and monthly forecasts."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import UTC, date, datetime

from . import dates
from .engine import Evaluation, Result

RUN_FIELDS = ["owner", "system", "action", "record_id", "series_id", "eligible_on", "rule", "created"]
APPROVAL_FIELDS = ["owner", "system", "action", "records", "approver_name", "decision", "signature", "date"]
FORECAST_FIELDS = ["month", "destroy", "transfer", "review", "total", "held"]


def eligible_results(ev: Evaluation) -> list[Result]:
    rows = [r for r in ev.results if r.status == "eligible"]
    return sorted(rows, key=lambda r: (r.record.owner, r.record.system, r.action, r.record.record_id))


def run_rows(ev: Evaluation) -> list[dict[str, str]]:
    return [
        {
            "owner": r.record.owner,
            "system": r.record.system,
            "action": r.action,
            "record_id": r.record.record_id,
            "series_id": r.series_id,
            "eligible_on": r.eligible_on.isoformat() if r.eligible_on else "",
            "rule": r.rule_text,
            "created": r.record.created.isoformat() if r.record.created else "",
        }
        for r in eligible_results(ev)
    ]


def grouped(ev: Evaluation) -> dict[str, dict[str, Counter]]:
    """owner -> system -> Counter(action -> n)."""
    out: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    for r in eligible_results(ev):
        out[r.record.owner][r.record.system][r.action] += 1
    return out


def approval_rows(ev: Evaluation) -> list[dict[str, str]]:
    rows = []
    for owner, systems in sorted(grouped(ev).items()):
        for system, actions in sorted(systems.items()):
            for action, n in sorted(actions.items()):
                rows.append({"owner": owner, "system": system, "action": action, "records": str(n),
                             "approver_name": "", "decision": "approve / reject", "signature": "", "date": ""})
    return rows


def make_run_id(as_of: date, approver: str, now: datetime) -> str:
    seed = f"{as_of.isoformat()}|{approver}|{now.isoformat()}"
    return "RUN-" + as_of.strftime("%Y%m%d") + "-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]


def log_entries(ev: Evaluation, approver: str, now: datetime | None = None) -> tuple[str, list[dict[str, str]]]:
    now = now or datetime.now(UTC).replace(microsecond=0)
    run_id = make_run_id(ev.as_of, approver, now)
    stamp = now.isoformat().replace("+00:00", "Z")
    entries = [
        {**{k: row[k] for k in ("record_id", "series_id", "action", "eligible_on", "owner", "system")},
         "logged_at": stamp, "run_id": run_id, "as_of": ev.as_of.isoformat(), "approved_by": approver}
        for row in run_rows(ev)
    ]
    return run_id, entries


def month_start(d: date) -> date:
    return date(d.year, d.month, 1)


def forecast(ev: Evaluation, months: int = 12) -> tuple[dict[str, int], list[dict[str, str]]]:
    """Records whose eligible date falls in each of the next ``months`` calendar months, starting
    with the month that contains as_of (counting only dates after as_of). ``held`` counts
    records that would become eligible that month but sit under an active hold."""
    first = month_start(ev.as_of)
    keys = [dates.add_months(first, i) for i in range(months)]
    table = {k: Counter() for k in keys}
    backlog = Counter()
    for r in ev.results:
        if r.eligible_on is None or r.base_status not in ("retained", "eligible"):
            continue
        if r.eligible_on <= ev.as_of:
            backlog["held" if r.status == "on_hold" else r.action] += 1
            continue
        k = month_start(r.eligible_on)
        if k in table:
            table[k]["held" if r.status == "on_hold" else r.action] += 1
    rows = []
    for k in keys:
        c = table[k]
        total = c["destroy"] + c["transfer"] + c["review"]
        rows.append({"month": k.strftime("%Y-%m"), "destroy": str(c["destroy"]), "transfer": str(c["transfer"]),
                     "review": str(c["review"]), "total": str(total), "held": str(c["held"])})
    summary = {"eligible_now": sum(v for a, v in backlog.items() if a != "held"), "held_now": backlog["held"]}
    return summary, rows
