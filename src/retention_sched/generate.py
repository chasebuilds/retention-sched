"""Synthetic demo data for a fictional organization. No real people, systems or citations."""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

from .exports import write_csv

ORG = "Larkspur Fictional Freight Co."
EVENTS = ["termination", "contract_end", "superseded", "claim_closed", "campaign_end", "project_close"]
CITE = "Example citation text supplied by the user (fictional, replace with your own)"

# id, title, retention, trigger_events, disposition, cutoff
SERIES = [
    ("FIN-AP", "Accounts payable invoices", "7y after created", "", "destroy", "fiscal_year"),
    ("FIN-GL", "General ledger", "permanent", "", "transfer", ""),
    ("HR-PER", "Personnel files", "6y after event:termination", "termination", "destroy", ""),
    ("HR-APP", "Job applications, not hired", "1y after created", "", "destroy", "exact"),
    ("CON-AGR", "Contracts and agreements", "7y after event:contract_end", "contract_end", "review", ""),
    ("POL-DOC", "Policies and procedures", "until superseded + 3y", "superseded", "transfer", ""),
    ("IT-LOG", "System access logs", "18m after created", "", "destroy", "exact"),
    ("OPS-SHP", "Shipping manifests", "3y after created", "", "destroy", ""),
    ("LEG-CLM", "Claims files", "10y after event:claim_closed", "claim_closed", "review", ""),
    ("MKT-CMP", "Marketing campaign assets", "2y after event:campaign_end", "campaign_end", "destroy", ""),
    ("PRJ-DOC", "Project records", "5y after event:project_close", "project_close", "transfer", ""),
]
# Deliberate problems so the demo shows lint and conflict handling.
PROBLEM_SERIES = [
    ("FAC-INS", "Facility inspections", "", "", "destroy", ""),
    ("SAF-INC", "Safety incident reports", "5y after event:incident_closed", "incident_closed", "review", ""),
]
SYSTEMS = ["Finance share", "HR system", "Contract repository", "Offsite box store", "Email archive", "Project site"]
SERIES_EVENT = {s[0]: (s[2].split("event:")[1] if "event:" in s[2] else ("superseded" if "superseded" in s[2] else None))
                for s in SERIES + PROBLEM_SERIES}


def _toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def schedule_toml(with_problems: bool = True) -> str:
    lines = [
        "# Synthetic retention schedule for a fictional organization. Not legal advice.",
        "[schedule]",
        f"name = {_toml_str(ORG + ' records schedule')}",
        'cutoff = "calendar_year"        # exact | calendar_year | fiscal_year',
        'fiscal_year_end = "06-30"',
        'day_overflow = "clamp"          # clamp | roll',
        "events = [" + ", ".join(_toml_str(e) for e in EVENTS) + "]",
        "",
    ]
    for sid, title, ret, trig, disp, cut in SERIES + (PROBLEM_SERIES if with_problems else []):
        lines += ["[[series]]", f"id = {_toml_str(sid)}", f"title = {_toml_str(title)}", f"retention = {_toml_str(ret)}",
                  "trigger_events = [" + (_toml_str(trig) if trig else "") + "]",
                  f"disposition = {_toml_str(disp)}", f"citation = {_toml_str(CITE)}"]
        if cut:
            lines.append(f"cutoff = {_toml_str(cut)}")
        lines.append("")
    return "\n".join(lines)


def _rand_date(rng: random.Random, lo: date, hi: date) -> date:
    roll = rng.random()
    if roll < 0.04:  # leap days
        return date(rng.choice([y for y in range(lo.year, hi.year + 1) if y % 4 == 0 and lo.year <= y]), 2, 29)
    if roll < 0.10:  # month ends
        y, m = rng.randint(lo.year, hi.year - 1), rng.randint(1, 12)
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        return nxt - timedelta(days=1)
    return lo + timedelta(days=rng.randint(0, (hi - lo).days))


def generate(out_dir: str | Path, records: int = 2000, seed: int = 7, with_problems: bool = True) -> dict[str, Path]:
    rng = random.Random(seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {"schedule": out / "schedule.toml", "inventory": out / "inventory.csv",
             "holds": out / "holds.csv", "exceptions": out / "exceptions.csv"}
    paths["schedule"].write_text(schedule_toml(with_problems), encoding="utf-8")

    series_ids = [s[0] for s in SERIES] + ([s[0] for s in PROBLEM_SERIES] if with_problems else [])
    weights = [10, 2, 6, 6, 6, 3, 8, 10, 3, 4, 4] + ([2, 2] if with_problems else [])
    owners = [f"Custodian {i:02d}" for i in range(1, 13)]
    event_cols = sorted({e for e in SERIES_EVENT.values() if e and (with_problems or e in EVENTS)})
    rows = []
    for n in range(1, records + 1):
        sid = rng.choices(series_ids, weights)[0]
        mapped = [sid]
        if rng.random() < 0.03:
            mapped.append(rng.choice([s for s in series_ids if s != sid]))
        if with_problems and rng.random() < 0.004:
            mapped = ["OPS-OLD"]
        created = _rand_date(rng, date(2008, 1, 1), date(2026, 11, 30))
        row = {"record_id": f"LFF-{n:06d}", "series_id": ";".join(mapped), "system": rng.choice(SYSTEMS),
               "owner": rng.choice(owners), "created": created.isoformat()}
        for s in mapped:
            ev = SERIES_EVENT.get(s)
            if ev and rng.random() < 0.72:
                when = created + timedelta(days=rng.randint(30, 365 * 6))
                if when <= date(2026, 11, 30):
                    row[f"event:{ev}"] = when.isoformat()
        rows.append(row)
    write_csv(paths["inventory"], ["record_id", "series_id", "system", "owner", "created"]
              + [f"event:{e}" for e in event_cols], rows)

    named = [r["record_id"] for r in rng.sample(rows, min(15, len(rows)))]
    holds = [
        {"hold_id": "LH-2025-001", "title": "Fictional vendor dispute", "series": "CON-AGR",
         "custodians": "Custodian 03;Custodian 07", "start": "2025-03-01"},
        {"hold_id": "LH-2024-002", "title": "Fictional audit request (released)", "record_ids": ";".join(named),
         "start": "2024-01-15", "release": "2026-06-30"},
        {"hold_id": "LH-2026-003", "title": "Fictional employment matter", "series": "HR-PER",
         "date_from": "2015-01-01", "date_to": "2018-12-31", "start": "2026-01-15"},
    ]
    if with_problems:
        holds.append({"hold_id": "LH-2026-004", "title": "Hold naming a retired series", "series": "OPS-OLD",
                      "start": "2026-02-01"})
    write_csv(paths["holds"], ["hold_id", "title", "series", "record_ids", "custodians", "date_from", "date_to",
                               "start", "release"], holds)

    picks = rng.sample(rows, min(4, len(rows)))
    exc = []
    for i, r in enumerate(picks, start=1):
        if i % 2:
            exc.append({"exception_id": f"EX-{i:03d}", "record_id": r["record_id"], "retain_until": "2029-12-31",
                        "reason": "Fictional business need: retain for open audit cycle"})
        else:
            exc.append({"exception_id": f"EX-{i:03d}", "record_id": r["record_id"], "override": "10y after created",
                        "reason": "Fictional approved extension"})
    write_csv(paths["exceptions"], ["exception_id", "record_id", "override", "retain_until", "reason"], exc)
    return paths
