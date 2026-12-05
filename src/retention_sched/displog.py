"""Append-only disposition log with a SHA-256 hash chain.

Each CSV row stores ``prev_hash`` (the previous row's ``entry_hash``, or 64 zeros for the
first row) and ``entry_hash = sha256(json([prev_hash, field1, field2, ...]))`` over the exact
strings written to the file. ``verify_log`` recomputes the chain, so an edited field, a
deleted row or a reordered row breaks it at a reported line. Cutting rows off the end leaves
a valid shorter chain; pass the head hash printed by ``dispose`` (``--expect-head``) to catch
that too.
"""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .exports import guard_cell

GENESIS = "0" * 64
LOG_FIELDS = [
    "seq", "logged_at", "run_id", "as_of", "record_id", "series_id", "action", "eligible_on",
    "owner", "system", "approved_by", "prev_hash", "entry_hash",
]
_HASHED = LOG_FIELDS[:-1]


def entry_hash(values: dict[str, str]) -> str:
    payload = json.dumps([values.get(f, "") for f in _HASHED], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class VerifyResult:
    ok: bool
    entries: int
    head: str
    problems: list[str] = field(default_factory=list)


def read_log(path: str | Path) -> list[dict[str, str]]:
    path = Path(path)
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames and list(reader.fieldnames) != LOG_FIELDS:
            raise ValueError(f"{path.name}: header does not match the disposition log format")
        return [dict(r) for r in reader]


def verify_log(path: str | Path, expect_head: str | None = None) -> VerifyResult:
    path = Path(path)
    problems: list[str] = []
    if not path.exists():
        return VerifyResult(False, 0, GENESIS, [f"{path} does not exist"])
    try:
        rows = read_log(path)
    except ValueError as exc:
        return VerifyResult(False, 0, GENESIS, [str(exc)])
    prev = GENESIS
    for i, row in enumerate(rows, start=1):
        line = i + 1  # header is line 1
        if None in row or any(v is None for v in row.values()):
            problems.append(f"line {line}: wrong number of columns")
        if row.get("seq") != str(i):
            problems.append(f"line {line}: seq is {row.get('seq')!r}, expected {i} (row deleted, inserted or moved)")
        if row.get("prev_hash") != prev:
            problems.append(f"line {line}: prev_hash does not match the previous entry (chain broken here)")
        recomputed = entry_hash(row)
        if row.get("entry_hash") != recomputed:
            problems.append(f"line {line}: entry_hash does not match its contents (entry was modified)")
        prev = row.get("entry_hash") or ""
    if expect_head is not None and prev != expect_head:
        problems.append(f"head hash is {prev[:16]}..., expected {expect_head[:16]}... (entries missing or added at the end)")
    return VerifyResult(not problems, len(rows), prev, problems)


def append_entries(path: str | Path, entries: list[dict[str, str]]) -> tuple[int, str]:
    """Append entries (fields except seq/prev_hash/entry_hash). Refuses to extend a broken log."""
    path = Path(path)
    existing = verify_log(path) if path.exists() else VerifyResult(True, 0, GENESIS)
    if not existing.ok:
        raise ValueError("refusing to append to a log that fails verification:\n  " + "\n  ".join(existing.problems))
    prev, seq = existing.head, existing.entries
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        if new_file:
            w.writerow(LOG_FIELDS)
        for e in entries:
            seq += 1
            row = {f: guard_cell(e.get(f, "")) for f in _HASHED}
            row["seq"] = str(seq)
            row["prev_hash"] = prev
            row["entry_hash"] = entry_hash(row)
            w.writerow([row[f] for f in LOG_FIELDS])
            prev = row["entry_hash"]
    return seq, prev


def logged_keys(path: str | Path) -> set[tuple[str, str]]:
    """(record_id, action) pairs as stored (guarded) in the log, so a rerun does not log them twice."""
    return {(r["record_id"], r["action"]) for r in read_log(path)}
