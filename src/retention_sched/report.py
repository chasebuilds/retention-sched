"""Markdown memo and self-contained frosted-glass HTML report."""

from __future__ import annotations

import html
import json
from collections import Counter
from pathlib import Path

from .engine import Evaluation, hold_active
from .lint import count_levels
from .model import Issue
from .runs import approval_rows, forecast, grouped

DISCLAIMER = (
    "Not legal advice. Retention periods, triggers, citations and legal hold obligations depend on "
    "jurisdiction and are supplied by the user. This tool does not delete anything; it produces lists "
    "and a log for people to act on."
)
STATUS_ORDER = ["eligible", "on_hold", "retained", "event_pending", "permanent", "no_rule", "unmapped"]


def report_data(ev: Evaluation, issues: list[Issue], months: int = 12, max_rows: int = 400) -> dict:
    counts = ev.by_status()
    actions = Counter(r.action for r in ev.results if r.status == "eligible")
    held_by: dict[str, list[str]] = {}
    for r in ev.results:
        for h in r.hold_ids:
            held_by.setdefault(h, []).append(r.record.record_id)
    holds = []
    for h in ev.holds:
        ids = held_by.get(h.hold_id, [])
        would = sum(1 for r in ev.results if h.hold_id in r.hold_ids and r.base_status == "eligible")
        active = hold_active(h, ev.as_of)
        holds.append({"id": h.hold_id, "title": h.title, "start": h.start.isoformat() if h.start else "",
                      "release": h.release.isoformat() if h.release else "", "active": bool(active),
                      "records": len(ids), "would_be_eligible": would, "sample": ids[:8],
                      "scope": "; ".join(filter(None, [
                          "series " + ", ".join(h.series) if h.series else "",
                          f"{len(h.record_ids)} named records" if h.record_ids else "",
                          "custodians " + ", ".join(sorted(h.custodians)) if h.custodians else "",
                          f"created {h.date_from or '...'} to {h.date_to or '...'}" if h.date_from or h.date_to else "",
                      ]))})
    groups = [{"owner": o, "system": s, **dict(a), "total": sum(a.values())}
              for o, sy in sorted(grouped(ev).items()) for s, a in sorted(sy.items())]
    fsum, frows = forecast(ev, months)
    eligible = [r.as_row() for r in ev.results if r.status == "eligible"][:max_rows]
    return {
        "schedule": ev.schedule.name,
        "as_of": ev.as_of.isoformat(),
        "total": len(ev.results),
        "counts": {k: counts.get(k, 0) for k in STATUS_ORDER},
        "actions": {k: actions.get(k, 0) for k in ("destroy", "transfer", "review")},
        "groups": groups,
        "holds": holds,
        "forecast": frows,
        "forecast_summary": fsum,
        "issues": [i.as_row() for i in issues],
        "issue_levels": count_levels(issues),
        "eligible_sample": eligible,
        "eligible_total": counts.get("eligible", 0),
        "series": [{"id": s.series_id, "title": s.title, "retention": s.retention_text, "disposition": s.disposition,
                    "citation": s.citation, "ok": s.rule is not None} for s in ev.schedule.series.values()],
        "settings": {"cutoff": ev.schedule.cutoff, "fiscal_year_end": "{:02d}-{:02d}".format(*ev.schedule.fiscal_year_end),
                     "day_overflow": ev.schedule.day_overflow},
        "disclaimer": DISCLAIMER,
    }


def _md_table(headers: list[str], rows: list[list[object]]) -> str:
    def cell(v: object) -> str:
        return str(v).replace("|", "\\|").replace("\n", " ")
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(cell(v) for v in r) + " |" for r in rows]
    return "\n".join(out)


def markdown_memo(ev: Evaluation, issues: list[Issue], months: int = 12) -> str:
    d = report_data(ev, issues, months)
    c = d["counts"]
    lines = [
        f"# Disposition memo: {d['schedule']}",
        "",
        f"As of **{d['as_of']}**. {d['total']} records evaluated.",
        "",
        f"> {DISCLAIMER}",
        "",
        "## Summary",
        "",
        _md_table(["Status", "Records"], [[k, c[k]] for k in STATUS_ORDER]),
        "",
        f"Eligible now by action: destroy {d['actions']['destroy']}, transfer {d['actions']['transfer']}, "
        f"review {d['actions']['review']}.",
        "",
        "## Eligible records by owner and system",
        "",
        _md_table(["Owner", "System", "Destroy", "Transfer", "Review", "Total"],
                  [[g["owner"], g["system"], g.get("destroy", 0), g.get("transfer", 0), g.get("review", 0), g["total"]]
                   for g in d["groups"]]) if d["groups"] else "_Nothing is eligible on this date._",
        "",
        "## Legal holds",
        "",
        _md_table(["Hold", "Title", "Active", "Records covered", "Would otherwise be eligible", "Scope"],
                  [[h["id"], h["title"], "yes" if h["active"] else "no", h["records"], h["would_be_eligible"], h["scope"]]
                   for h in d["holds"]]) if d["holds"] else "_No holds supplied._",
        "",
        f"## Forecast, next {months} months",
        "",
        _md_table(["Month", "Destroy", "Transfer", "Review", "Total", "Held"],
                  [[f["month"], f["destroy"], f["transfer"], f["review"], f["total"], f["held"]] for f in d["forecast"]]),
        "",
        "## Schedule and data issues",
        "",
        f"{d['issue_levels']['error']} errors, {d['issue_levels']['warning']} warnings, {d['issue_levels']['info']} notes.",
        "",
    ]
    shown = [i for i in issues if i.level != "info"][:60]
    if shown:
        table = [[i.level, i.code, i.subject, i.message] for i in shown]
        lines += [_md_table(["Level", "Code", "Subject", "Message"], table), ""]
    lines += [
        "## Approval",
        "",
        _md_table(["Owner", "System", "Action", "Records", "Approver", "Decision", "Signature", "Date"],
                  [[a["owner"], a["system"], a["action"], a["records"], "", "approve / reject", "", ""]
                   for a in approval_rows(ev)]) if d["groups"] else "_No approval needed._",
        "",
    ]
    return "\n".join(lines)


def _json_for_script(data: object) -> str:
    text = json.dumps(data, ensure_ascii=False, default=str)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def html_report(ev: Evaluation, issues: list[Issue], months: int = 12) -> str:
    d = report_data(ev, issues, months)
    template = (Path(__file__).parent / "report_template.html").read_text(encoding="utf-8")
    return (template.replace("__TITLE__", html.escape(d["schedule"]))
            .replace("__DATA__", _json_for_script(d)))
