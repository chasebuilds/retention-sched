"""Differential eval: engine vs oracle over random schedules and records, plus a mutation test.

Each random case is written to real TOML/CSV files and loaded through the normal loaders, so
the parser, loaders and engine are all on the tested path. The oracle reads the in-memory
case directly. A mutant is a deliberately wrong version of one engine function, patched in
with ``unittest.mock.patch``; the checker should report mismatches for every mutant.
"""

from __future__ import annotations

import random
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from . import dates, engine, expr, oracle
from .exports import write_csv
from .loaders import load_exceptions, load_holds, load_inventory, load_schedule

EVENT_POOL = ["contract_end", "superseded", "closed", "phase2_end", "termination"]
FY_ENDS = [(6, 30), (9, 30), (3, 31), (12, 31), (2, 28), (1, 31)]


def _rand_duration(rng: random.Random) -> str:
    style = rng.random()
    y, m, d, w = rng.randint(0, 12), rng.randint(0, 23), rng.randint(0, 400), rng.randint(0, 10)
    if style < 0.35:
        return f"{max(y, 1)}{rng.choice(['y', ' years', 'yr', ' YEARS'])}"
    if style < 0.55:
        return f"{max(m, 1)}{rng.choice(['m', ' months', 'mo', ' mos'])}"
    if style < 0.70:
        return f"{d}{rng.choice(['d', ' days'])}"
    if style < 0.78:
        return f"{max(w, 1)}{rng.choice(['w', ' weeks'])}"
    sep = rng.choice(["", " ", " + "])
    return f"{max(y, 1)}y{sep}{m}m" + (f"{sep}{d}d" if rng.random() < 0.4 else "")


def _rand_expression(rng: random.Random, events: list[str]) -> str:
    roll = rng.random()
    ev = rng.choice(events)
    if roll < 0.06:
        return rng.choice(["permanent", "PERMANENT", "Permanently"])
    if roll < 0.09:
        return ""
    if roll < 0.12:
        return rng.choice(["7 after created", "3y after nothing", "until", "7y after", "forever", "7x after created"])
    if roll < 0.22:
        tail = "" if rng.random() < 0.2 else f" + {_rand_duration(rng)}"
        return "until " + ("superseded" if rng.random() < 0.5 else f"event:{ev}") + tail
    trig = "created" if rng.random() < 0.5 else f"event:{ev}"
    return f"{_rand_duration(rng)} after {trig}"


def _rand_date(rng: random.Random, as_of: date) -> date:
    roll = rng.random()
    if roll < 0.08:
        return date(rng.choice(range(1996, 2032, 4)), 2, 29)
    if roll < 0.18:
        y, m = rng.randint(1996, 2031), rng.choice([1, 3, 5, 7, 8, 10, 12, 2, 4, 6, 9, 11])
        return dates.add_months(date(y, m, 1), 1) - timedelta(days=1)
    if roll < 0.24:
        fy = rng.choice(FY_ENDS)
        return date(rng.randint(1996, 2031), *fy) + timedelta(days=rng.choice([0, 1, -1]))
    if roll < 0.34:
        return as_of - timedelta(days=rng.randint(0, 3000))
    return date(1996, 1, 1) + timedelta(days=rng.randint(0, 36 * 365))


def make_case(rng: random.Random, n_records: int) -> dict:
    as_of = date(2016, 1, 1) + timedelta(days=rng.randint(0, 16 * 365))
    events = rng.sample(EVENT_POOL, rng.randint(2, len(EVENT_POOL)))
    series = {}
    for i in range(rng.randint(3, 8)):
        series[f"S{i:02d}"] = {"retention": _rand_expression(rng, events),
                               "disposition": rng.choice(["destroy", "transfer", "review"]),
                               "cutoff": rng.choice(["", "", "", "exact", "calendar_year", "fiscal_year"])}
    bdays = rng.randint(1, 400)
    series["SBND"] = {"retention": f"{bdays}d after created", "disposition": "destroy", "cutoff": "exact"}
    ids = list(series)
    owners = [f"Custodian {i:02d}" for i in range(1, 9)]
    records = []
    for n in range(n_records):
        roll = rng.random()
        if roll < 0.06:
            mapped, created = ["SBND"], as_of - timedelta(days=bdays + rng.choice([-1, 0, 0, 1]))
        else:
            created = None if rng.random() < 0.02 else _rand_date(rng, as_of)
            if roll < 0.80:
                mapped = [rng.choice(ids)]
            elif roll < 0.95:
                mapped = rng.sample(ids, rng.randint(2, 3))
            elif roll < 0.98:
                mapped = [rng.choice(ids), "ZZ-UNKNOWN"]
            else:
                mapped = [] if rng.random() < 0.5 else ["ZZ-UNKNOWN"]
        evs = {}
        for e in events:
            if rng.random() < 0.65:
                evs[e] = _rand_date(rng, as_of) if rng.random() < 0.3 or created is None else \
                    created + timedelta(days=rng.randint(0, 4000))
        records.append({"id": f"R{n:06d}", "series": mapped, "owner": rng.choice(owners),
                        "system": rng.choice(["Sys A", "Sys B", "=cmd|x"]), "created": created, "events": evs})
    holds = []
    for h in range(rng.randint(0, 4)):
        start = None if rng.random() < 0.1 else as_of + timedelta(days=rng.choice([-900, -30, -1, 0, 1, 30]))
        release = None
        if rng.random() < 0.6:
            release = as_of + timedelta(days=rng.choice([-400, -1, 0, 1, 200]))
        dfrom = _rand_date(rng, as_of) if rng.random() < 0.3 else None
        dto = (dfrom or as_of) + timedelta(days=rng.randint(0, 3000)) if rng.random() < 0.3 else None
        holds.append({"id": f"H{h}", "series": rng.sample(ids, 1) if rng.random() < 0.5 else [],
                      "record_ids": {r["id"] for r in rng.sample(records, min(3, len(records)))}
                      if rng.random() < 0.4 else set(),
                      "custodians": set(rng.sample(owners, 2)) if rng.random() < 0.4 else set(),
                      "date_from": dfrom, "date_to": dto, "start": start, "release": release})
    exceptions = []
    for r in rng.sample(records, max(1, n_records // 40)):
        if rng.random() < 0.5:
            exceptions.append({"record_id": r["id"], "override": "", "retain_until": _rand_date(rng, as_of)})
        else:
            exceptions.append({"record_id": r["id"], "override": f"{_rand_duration(rng)} after created",
                               "retain_until": None})
    fy = rng.choice(FY_ENDS)
    return {"as_of": as_of, "events": events, "series": series, "records": records, "holds": holds,
            "exceptions": exceptions, "cutoff": rng.choice(["exact", "calendar_year", "fiscal_year"]),
            "fy": fy, "overflow": rng.choice(["clamp", "roll"])}


def _iso(d: date | None) -> str:
    return d.isoformat() if d else ""


def write_case(case: dict, folder: Path) -> dict[str, Path]:
    lines = ["[schedule]", f'cutoff = "{case["cutoff"]}"', f'fiscal_year_end = "{case["fy"][0]:02d}-{case["fy"][1]:02d}"',
             f'day_overflow = "{case["overflow"]}"', "events = [" + ", ".join(f'"{e}"' for e in case["events"]) + "]", ""]
    for sid, s in case["series"].items():
        lines += ["[[series]]", f'id = "{sid}"', f'retention = "{s["retention"]}"', f'disposition = "{s["disposition"]}"']
        if s["cutoff"]:
            lines.append(f'cutoff = "{s["cutoff"]}"')
        lines.append("")
    paths = {k: folder / v for k, v in (("schedule", "schedule.toml"), ("inventory", "inventory.csv"),
                                         ("holds", "holds.csv"), ("exceptions", "exceptions.csv"))}
    paths["schedule"].write_text("\n".join(lines), encoding="utf-8")
    write_csv(paths["inventory"], ["record_id", "series_id", "system", "owner", "created"]
              + [f"event:{e}" for e in case["events"]],
              [{"record_id": r["id"], "series_id": ";".join(r["series"]), "system": r["system"], "owner": r["owner"],
                "created": _iso(r["created"]), **{f"event:{k}": _iso(v) for k, v in r["events"].items()}}
               for r in case["records"]])
    write_csv(paths["holds"], ["hold_id", "series", "record_ids", "custodians", "date_from", "date_to", "start", "release"],
              [{"hold_id": h["id"], "series": ";".join(h["series"]), "record_ids": ";".join(sorted(h["record_ids"])),
                "custodians": ";".join(sorted(h["custodians"])), "date_from": _iso(h["date_from"]),
                "date_to": _iso(h["date_to"]), "start": _iso(h["start"]), "release": _iso(h["release"])}
               for h in case["holds"]])
    write_csv(paths["exceptions"], ["exception_id", "record_id", "override", "retain_until"],
              [{"exception_id": f"X{i}", "record_id": x["record_id"], "override": x["override"],
                "retain_until": _iso(x["retain_until"])} for i, x in enumerate(case["exceptions"])])
    return paths


def engine_view(paths: dict[str, Path], as_of: date) -> dict[str, tuple]:
    schedule = load_schedule(paths["schedule"])
    records, _ = load_inventory(paths["inventory"])
    holds, _ = load_holds(paths["holds"])
    excs, _ = load_exceptions(paths["exceptions"])
    ev = engine.evaluate(schedule, records, holds, excs, as_of)
    return {r.record.record_id: (r.status, r.base_status, _iso(r.eligible_on), r.series_id, r.action,
                                 ";".join(sorted(r.hold_ids)), r.pending_event or "") for r in ev.results}


FIELDS = ["status", "base_status", "eligible_on", "series_id", "action", "hold_ids", "pending_event"]


def differential(cases: int, records: int, seed: int, keep_examples: int = 5) -> dict:
    rng = random.Random(seed)
    stats = Counter()
    statuses = Counter()
    field_mismatch = Counter()
    examples = []
    with tempfile.TemporaryDirectory(prefix="rsched-eval-") as tmp:
        for c in range(cases):
            case = make_case(rng, records)
            folder = Path(tmp) / f"case{c:04d}"
            folder.mkdir()
            got = engine_view(write_case(case, folder), case["as_of"])
            want = oracle.evaluate(case)
            for rid, w in want.items():
                g = got.get(rid)
                stats["records"] += 1
                statuses[w[0]] += 1
                if g != w:
                    stats["mismatches"] += 1
                    for name, a, b in zip(FIELDS, g or (None,) * len(FIELDS), w, strict=True):
                        if a != b:
                            field_mismatch[name] += 1
                    if len(examples) < keep_examples:
                        examples.append({"case": c, "record_id": rid, "engine": g, "oracle": w})
            stats["cases"] += 1
    return {"cases": stats["cases"], "records": stats["records"], "mismatches": stats["mismatches"],
            "statuses": dict(statuses), "field_mismatch": dict(field_mismatch), "examples": examples}


# ---- mutants ---------------------------------------------------------------------------------

_real_add_months = dates.add_months
_real_add_duration = dates.add_duration
_real_cutoff = dates.cutoff_start
_real_candidate = engine.candidate_for


def _m_roll_ignored(d, months, overflow="clamp"):
    return _real_add_months(d, months, "clamp")


def _m_feb_always_28(year, month):
    return 28 if month == 2 else (30 if month in (4, 6, 9, 11) else 31)


def _m_days_first(d, dur, overflow="clamp"):
    return _real_add_months(d + timedelta(days=dur.days), dur.total_months, overflow)


def _m_fy_no_plus_one(trigger, mode="exact", fy_end=(12, 31)):
    out = _real_cutoff(trigger, mode, fy_end)
    return out - timedelta(days=1) if mode == "fiscal_year" else out


def _m_calendar_same_year(trigger, mode="exact", fy_end=(12, 31)):
    return date(trigger.year, 12, 31) if mode == "calendar_year" else _real_cutoff(trigger, mode, fy_end)


def _m_release_ignored(hold, as_of):
    return hold.start is None or hold.start <= as_of


def _m_release_inclusive(hold, as_of):
    if hold.start is not None and hold.start > as_of:
        return False
    return hold.release is None or as_of <= hold.release


def _m_shortest_wins(cands):
    dated = [c for c in cands if c.kind == "date"]
    return min(dated, key=lambda c: c.eligible_on) if dated else cands[0]


def _m_pending_uses_created(rule, record, cutoff, schedule):
    if not rule.permanent and rule.trigger != "created" and rule.trigger not in record.events and record.created:
        start = dates.cutoff_start(record.created, cutoff, schedule.fiscal_year_end)
        return "date", dates.add_duration(start, rule.duration, schedule.day_overflow), None
    return _real_candidate(rule, record, cutoff, schedule)


def _m_strict_as_of(eligible_on, as_of):
    return eligible_on < as_of


def _m_custodian_ignored(hold, record):
    if record.record_id in hold.record_ids:
        return True
    if not (hold.series or hold.date_from or hold.date_to):
        return False
    if hold.series and not set(hold.series) & set(record.series_ids):
        return False
    if record.created is not None:
        if hold.date_from and record.created < hold.date_from:
            return False
        if hold.date_to and record.created > hold.date_to:
            return False
    return True


def _patch(target, name, value):
    return lambda: mock.patch.object(target, name, value)


_WEEK5 = {u: ("days", 5) for u in ("w", "wk", "wks", "week", "weeks")}

MUTANTS: dict[str, tuple[str, Callable[[], object]]] = {
    "roll_treated_as_clamp": ("day_overflow=roll ignored", _patch(dates, "add_months", _m_roll_ignored)),
    "feb_always_28": ("leap years ignored", _patch(dates, "days_in_month", _m_feb_always_28)),
    "days_before_months": ("days added before months", _patch(dates, "add_duration", _m_days_first)),
    "fy_cutoff_off_by_one": ("fiscal clock starts on FY end", _patch(dates, "cutoff_start", _m_fy_no_plus_one)),
    "calendar_cutoff_dec31": ("calendar clock starts Dec 31", _patch(dates, "cutoff_start", _m_calendar_same_year)),
    "hold_release_ignored": ("released holds stay active", _patch(engine, "hold_active", _m_release_ignored)),
    "hold_release_inclusive": ("hold active on release day", _patch(engine, "hold_active", _m_release_inclusive)),
    "hold_custodian_ignored": ("custodian scope skipped", _patch(engine, "hold_matches", _m_custodian_ignored)),
    "shortest_retention_wins": ("multi-series picks earliest", _patch(engine, "pick_winner", _m_shortest_wins)),
    "pending_uses_created": ("missing event falls back to created",
                             _patch(engine, "candidate_for", _m_pending_uses_created)),
    "eligible_strictly_after": ("as_of boundary uses <", _patch(engine, "is_eligible", _m_strict_as_of)),
    "weeks_as_5_days": ("week unit = 5 days", lambda: mock.patch.dict(expr.UNITS, _WEEK5)),
}


def mutation_test(cases: int, records: int, seed: int) -> list[dict]:
    rows = []
    for name, (desc, patcher) in MUTANTS.items():
        with patcher():
            res = differential(cases, records, seed, keep_examples=0)
        rows.append({"mutant": name, "what": desc, "records": res["records"], "mismatches": res["mismatches"],
                     "killed": res["mismatches"] > 0})
    return rows


def run_eval(cases: int = 60, records: int = 100, seed: int = 20261205, mutants: bool = True,
             mutant_cases: int = 25) -> dict:
    t0 = time.perf_counter()
    diff = differential(cases, records, seed)
    t1 = time.perf_counter()
    muts = mutation_test(mutant_cases, records, seed + 1) if mutants else []
    t2 = time.perf_counter()
    return {"seed": seed, "differential": diff, "differential_seconds": round(t1 - t0, 2), "mutants": muts,
            "mutants_killed": sum(m["killed"] for m in muts), "mutants_total": len(muts),
            "mutation_seconds": round(t2 - t1, 2)}
