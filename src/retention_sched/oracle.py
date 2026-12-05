"""A deliberately simple second implementation, used only by the eval harness.

It shares no code with the engine: regex parsing instead of the tokenizer, month-by-month
stepping instead of index arithmetic, its own leap-year rule, and plain loops over dicts.
It reads the raw case data (dicts), not the loaders' objects. Agreement between the two
is evidence, not proof: both were written from the same spec by the same author.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

_UNIT = {"y": "y", "yr": "y", "yrs": "y", "year": "y", "years": "y",
         "m": "m", "mo": "m", "mos": "m", "month": "m", "months": "m",
         "w": "w", "wk": "w", "wks": "w", "week": "w", "weeks": "w",
         "d": "d", "day": "d", "days": "d"}
_EV = r"(?:superseded|event\s*:\s*([a-z_][a-z0-9_]*))"


def _dur(text: str):
    text = text.strip()
    if not text:
        return None
    pieces = re.findall(r"(\d+)\s*([a-z]+)\s*\+?\s*", text)
    if re.sub(r"(\d+)\s*([a-z]+)\s*\+?\s*", "", text).strip():
        return None
    total_m, total_d = 0, 0
    for num, unit in pieces:
        u = _UNIT.get(unit)
        if u is None:
            return None
        n = int(num)
        if u == "y":
            total_m += 12 * n
        elif u == "m":
            total_m += n
        elif u == "w":
            total_d += 7 * n
        else:
            total_d += n
    return total_m, total_d


def parse(text: str):
    """("perm",) | ("rule", months, days, trigger) | None when invalid."""
    t = (text or "").strip().lower()
    if re.fullmatch(r"permanent(ly)?", t):
        return ("perm",)
    m = re.fullmatch(r"until\s*" + _EV + r"\s*(?:\+\s*(.+))?", t)
    if m:
        trig = m.group(1) or "superseded"
        if m.group(2) is None:
            return ("rule", 0, 0, trig)
        d = _dur(m.group(2))
        return None if d is None else ("rule", d[0], d[1], trig)
    m = re.fullmatch(r"(.+?)\s*after\s*(created|" + _EV + r")", t)
    if m:
        d = _dur(m.group(1))
        if d is None:
            return None
        trig = "created" if m.group(2) == "created" else (m.group(3) or "superseded")
        return ("rule", d[0], d[1], trig)
    return None


def _leap(y: int) -> bool:
    if y % 400 == 0:
        return True
    if y % 100 == 0:
        return False
    return y % 4 == 0


def _mdays(y: int, m: int) -> int:
    return [31, 29 if _leap(y) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]


def add(d: date, months: int, days: int, overflow: str) -> date:
    y, m = d.year, d.month
    for _ in range(months):
        m += 1
        if m == 13:
            y, m = y + 1, 1
    if d.day > _mdays(y, m):
        out = date(y, m, _mdays(y, m))
        if overflow == "roll":
            out += timedelta(days=1)
    else:
        out = date(y, m, d.day)
    return out + timedelta(days=days)


def start(trig: date, mode: str, fy: tuple[int, int]) -> date:
    if mode == "calendar_year":
        return date(trig.year, 12, 31) + timedelta(days=1)
    if mode == "fiscal_year":
        for y in (trig.year, trig.year + 1):
            end = date(y, fy[0], fy[1])
            if end >= trig:
                return end + timedelta(days=1)
    return trig


def _apply(parsed, rec: dict, mode: str, case: dict):
    """(kind, date|None, pending_event|None)."""
    if parsed is None:
        return ("no_rule", None, None)
    if parsed[0] == "perm":
        return ("permanent", None, None)
    _, months, days, trig = parsed
    when = rec["created"] if trig == "created" else rec["events"].get(trig)
    if when is None:
        return ("pending", None, trig)
    return ("date", add(start(when, mode, case["fy"]), months, days, case["overflow"]), None)


def evaluate(case: dict) -> dict[str, tuple]:
    """case keys: series {id: {retention, disposition, cutoff}}, cutoff, fy, overflow, records
    [{id, series[], owner, created, events{}}], holds [dicts], exceptions [dicts], as_of."""
    as_of = case["as_of"]
    series = case["series"]
    order = {"no_rule": 4, "permanent": 3, "pending": 2, "date": 1}
    live = []
    for h in case["holds"]:
        if h["start"] is not None and as_of < h["start"]:
            continue
        if h["release"] is not None and as_of >= h["release"]:
            continue
        live.append(h)
    out = {}
    for rec in case["records"]:
        ids = [s for s in rec["series"] if s in series]
        if not ids:
            status, base, when, sid, action, pend = "unmapped", "unmapped", None, "", "", None
        else:
            best = None
            for s in ids:
                info = series[s]
                mode = info["cutoff"] or case["cutoff"]
                kind, d, p = _apply(parse(info["retention"]), rec, mode, case)
                cand = (kind, d, p, s, info["disposition"])
                if best is None or order[kind] > order[best[0]] or (kind == "date" == best[0] and d > best[1]):
                    best = cand
            kind, when, pend, sid, action = best
            win_mode = series[sid]["cutoff"] or case["cutoff"]
            for x in case["exceptions"]:
                if x["record_id"] != rec["id"]:
                    continue
                if x["override"]:
                    kind, when, pend = _apply(parse(x["override"]), rec, win_mode, case)
                if x["retain_until"] is not None and kind == "date" and x["retain_until"] > when:
                    when = x["retain_until"]
            if kind == "date":
                status = "eligible" if not when > as_of else "retained"
            else:
                status = {"no_rule": "no_rule", "permanent": "permanent", "pending": "event_pending"}[kind]
            base = status
        held = []
        for h in live:
            hit = rec["id"] in h["record_ids"]
            if not hit and (h["series"] or h["custodians"] or h["date_from"] or h["date_to"]):
                hit = True
                if h["series"] and not any(s in h["series"] for s in rec["series"]):
                    hit = False
                if h["custodians"] and rec["owner"] not in h["custodians"]:
                    hit = False
                c = rec["created"]
                if c is not None and h["date_from"] is not None and c < h["date_from"]:
                    hit = False
                if c is not None and h["date_to"] is not None and c > h["date_to"]:
                    hit = False
            if hit:
                held.append(h["id"])
        if held:
            status = "on_hold"
        out[rec["id"]] = (status, base, when.isoformat() if when else "", sid, action, ";".join(sorted(held)),
                          pend or "")
    return out
