"""Command line: retention-sched <command> ..."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import __version__
from .dates import parse_date
from .displog import append_entries, logged_keys, verify_log
from .engine import RESULT_FIELDS, Evaluation, evaluate
from .exports import guard_cell, write_csv, write_json, write_xlsx
from .lint import count_levels, lint_holds, lint_inventory, lint_schedule
from .loaders import load_exceptions, load_holds, load_inventory, load_schedule
from .model import Issue
from .report import DISCLAIMER, html_report, markdown_memo, report_data
from .runs import APPROVAL_FIELDS, FORECAST_FIELDS, RUN_FIELDS, approval_rows, forecast, log_entries, run_rows

ISSUE_FIELDS = ["level", "code", "subject", "message"]
DATA_FILES = {"schedule": ("schedule.toml", "schedule.csv"), "inventory": ("inventory.csv", "inventory.xlsx"),
              "holds": ("holds.csv", "holds.toml"), "exceptions": ("exceptions.csv",)}


def _date_arg(text: str) -> date:
    try:
        d = parse_date(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    if d is None:
        raise argparse.ArgumentTypeError("date is empty")
    return d


def _resolve(args: argparse.Namespace, key: str, required: bool) -> Path | None:
    given = getattr(args, key, None)
    if given:
        return Path(given)
    if getattr(args, "data", None):
        for name in DATA_FILES[key]:
            p = Path(args.data) / name
            if p.exists():
                return p
    if required:
        raise SystemExit(f"error: --{key} is required (or --data DIR containing {DATA_FILES[key][0]})")
    return None


def _add_inputs(p: argparse.ArgumentParser) -> None:
    p.add_argument("--data", help="folder holding schedule.toml, inventory.csv, holds.csv, exceptions.csv")
    p.add_argument("--schedule", help="schedule (.toml or .csv)")
    p.add_argument("--inventory", help="record inventory (.csv or .xlsx)")
    p.add_argument("--holds", help="legal holds (.csv or .toml)")
    p.add_argument("--exceptions", help="exceptions (.csv)")
    p.add_argument("--cutoff", choices=["exact", "calendar_year", "fiscal_year"], help="override the schedule cutoff")
    p.add_argument("--fiscal-year-end", help="override the fiscal year end, MM-DD")
    p.add_argument("--day-overflow", choices=["clamp", "roll"], help="override day overflow handling")
    p.add_argument("--as-of", type=_date_arg, default=None, help="evaluation date YYYY-MM-DD (default today)")


def _load(args: argparse.Namespace) -> tuple[Evaluation, list[Issue]]:
    schedule = load_schedule(_resolve(args, "schedule", True), cutoff=args.cutoff,
                             fiscal_year_end=args.fiscal_year_end, day_overflow=args.day_overflow)
    records, inv_issues = load_inventory(_resolve(args, "inventory", True))
    holds, hold_issues = [], []
    if hp := _resolve(args, "holds", False):
        holds, hold_issues = load_holds(hp)
    excs, exc_issues = [], []
    if xp := _resolve(args, "exceptions", False):
        excs, exc_issues = load_exceptions(xp)
    ev = evaluate(schedule, records, holds, excs, args.as_of or date.today())
    issues = (lint_schedule(schedule) + hold_issues + lint_holds(schedule, holds, records) + inv_issues
              + exc_issues + lint_inventory(schedule, records) + ev.issues)
    return ev, issues


def _print_counts(ev: Evaluation, issues: list[Issue]) -> None:
    counts = ev.by_status()
    print(f"as of {ev.as_of}: {len(ev.results)} records")
    for k in ["eligible", "on_hold", "retained", "event_pending", "permanent", "no_rule", "unmapped"]:
        print(f"  {k:<14} {counts.get(k, 0):>7}")
    lv = count_levels(issues)
    print(f"issues: {lv['error']} errors, {lv['warning']} warnings, {lv['info']} notes")


def cmd_lint(args: argparse.Namespace) -> int:
    schedule = load_schedule(args.schedule, cutoff=args.cutoff)
    issues = lint_schedule(schedule)
    records = None
    if args.inventory:
        records, inv = load_inventory(args.inventory)
        issues += inv + lint_inventory(schedule, records)
    if args.holds:
        holds, hi = load_holds(args.holds)
        issues += hi + lint_holds(schedule, holds, records)
    if args.json:
        print(json.dumps([i.as_row() for i in issues], indent=2))
    else:
        for i in issues:
            if i.level != "info" or args.verbose:
                print(f"{i.level.upper():<7} {i.code:<24} {i.subject}: {i.message}")
        lv = count_levels(issues)
        print(f"{len(schedule.series)} series; {lv['error']} errors, {lv['warning']} warnings, {lv['info']} notes")
    return 1 if any(i.level == "error" for i in issues) else 0


def write_outputs(ev: Evaluation, issues: list[Issue], out: Path, formats: set[str], months: int) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written = []
    rows = [r.as_row() for r in ev.results]
    issue_rows = [i.as_row() for i in issues]
    _, frows = forecast(ev, months)
    if "csv" in formats:
        written += [write_csv(out / "results.csv", RESULT_FIELDS, rows),
                    write_csv(out / "eligible.csv", RUN_FIELDS, run_rows(ev)),
                    write_csv(out / "approval_sheet.csv", APPROVAL_FIELDS, approval_rows(ev)),
                    write_csv(out / "issues.csv", ISSUE_FIELDS, issue_rows),
                    write_csv(out / "forecast.csv", FORECAST_FIELDS, frows)]
    if "json" in formats:
        data = report_data(ev, issues, months, max_rows=10**9)
        data["results"] = rows
        written.append(write_json(out / "results.json", data))
    if "xlsx" in formats:
        written.append(write_xlsx(out / "results.xlsx", {
            "Results": (RESULT_FIELDS, rows), "Eligible": (RUN_FIELDS, run_rows(ev)),
            "Approval": (APPROVAL_FIELDS, approval_rows(ev)), "Forecast": (FORECAST_FIELDS, frows),
            "Issues": (ISSUE_FIELDS, issue_rows)}))
    if "md" in formats:
        p = out / "memo.md"
        p.write_text(markdown_memo(ev, issues, months), encoding="utf-8")
        written.append(p)
    if "html" in formats:
        p = out / "report.html"
        p.write_text(html_report(ev, issues, months), encoding="utf-8")
        written.append(p)
    return written


def _formats(text: str) -> set[str]:
    f = {x.strip().lower() for x in text.split(",") if x.strip()}
    bad = f - {"csv", "json", "xlsx", "md", "html"}
    if bad:
        raise SystemExit(f"error: unknown format(s) {', '.join(sorted(bad))}")
    return f


def cmd_evaluate(args: argparse.Namespace) -> int:
    ev, issues = _load(args)
    _print_counts(ev, issues)
    if args.out:
        for p in write_outputs(ev, issues, Path(args.out), _formats(args.formats), args.months):
            print(f"wrote {p}")
    return 0


def cmd_dispose(args: argparse.Namespace) -> int:
    approver = args.approve_by.strip()
    if not approver:
        raise SystemExit("error: --approve-by needs a name")
    ev, issues = _load(args)
    if any(i.level == "error" and i.code in ("no-retention", "bad-expression", "unknown-event") for i in issues):
        print("note: the schedule has errors; affected records are never listed as eligible", file=sys.stderr)
    log = Path(args.log)
    done = logged_keys(log) if log.exists() else set()
    run_id, entries = log_entries(ev, approver)
    fresh = [e for e in entries if (guard_cell(e["record_id"]), guard_cell(e["action"])) not in done]
    skipped = len(entries) - len(fresh)
    if args.out:
        out = Path(args.out)
        write_csv(out / "approval_sheet.csv", APPROVAL_FIELDS,
                  [{**a, "approver_name": approver} for a in approval_rows(ev)])
        write_csv(out / "disposition_list.csv", RUN_FIELDS, run_rows(ev))
        (out / "memo.md").parent.mkdir(parents=True, exist_ok=True)
        (out / "memo.md").write_text(markdown_memo(ev, issues, args.months), encoding="utf-8")
    try:
        total, head = append_entries(log, fresh)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"{run_id}: {len(fresh)} entries logged by {approver} ({skipped} already in the log)")
    print(f"log: {log} ({total} entries)")
    print(f"head hash: {head}")
    print("Keep the head hash somewhere separate; verify-log --expect-head detects truncation with it.")
    print(DISCLAIMER)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    res = verify_log(args.log, args.expect_head)
    if res.ok:
        print(f"OK: {res.entries} entries, chain intact, head {res.head}")
        return 0
    print(f"FAILED: {len(res.problems)} problem(s) in {args.log}")
    for p in res.problems:
        print(f"  {p}")
    return 1


def cmd_forecast(args: argparse.Namespace) -> int:
    ev, _ = _load(args)
    summary, rows = forecast(ev, args.months)
    print(f"as of {ev.as_of}: {summary['eligible_now']} eligible now, {summary['held_now']} eligible but held")
    print(f"{'month':<8} {'destroy':>8} {'transfer':>9} {'review':>7} {'total':>6} {'held':>5}")
    for r in rows:
        print(f"{r['month']:<8} {r['destroy']:>8} {r['transfer']:>9} {r['review']:>7} {r['total']:>6} {r['held']:>5}")
    if args.out:
        print(f"wrote {write_csv(Path(args.out), FORECAST_FIELDS, rows)}")
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    from .generate import generate

    paths = generate(args.out, records=args.records, seed=args.seed, with_problems=not args.clean)
    for p in paths.values():
        print(f"wrote {p}")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .evalharness import run_eval

    res = run_eval(cases=args.cases, records=args.records, seed=args.seed, mutants=not args.no_mutants,
                   mutant_cases=args.mutant_cases)
    d = res["differential"]
    print(f"differential: {d['cases']} cases, {d['records']} records, {d['mismatches']} mismatches "
          f"({res['differential_seconds']}s)")
    for k, v in sorted(d["statuses"].items()):
        print(f"  {k:<14} {v:>7}")
    for ex in d["examples"]:
        print(f"  MISMATCH {ex}")
    if res["mutants"]:
        print(f"mutation test: {res['mutants_killed']}/{res['mutants_total']} mutants caught ({res['mutation_seconds']}s)")
        for m in res["mutants"]:
            print(f"  {'caught' if m['killed'] else 'MISSED':<7} {m['mutant']:<26} {m['mismatches']:>6} mismatches  {m['what']}")
    if args.out:
        print(f"wrote {write_json(Path(args.out), res)}")
    ok = d["mismatches"] == 0 and res["mutants_killed"] == res["mutants_total"]
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="retention-sched", description="Records retention schedule engine. " + DISCLAIMER)
    ap.add_argument("--version", action="version", version=f"retention-sched {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("lint-schedule", help="check a schedule (and optionally holds and inventory)")
    p.add_argument("schedule")
    p.add_argument("--holds")
    p.add_argument("--inventory")
    p.add_argument("--cutoff", choices=["exact", "calendar_year", "fiscal_year"])
    p.add_argument("--json", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true", help="also print notes")
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser("evaluate", help="status and eligible date for every record")
    _add_inputs(p)
    p.add_argument("--out", help="output folder")
    p.add_argument("--formats", default="csv,json,md,html", help="any of csv,json,xlsx,md,html")
    p.add_argument("--months", type=int, default=12, help="forecast months in the reports")
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("dispose", help="sign off the eligible list and append it to the hash-chained log")
    _add_inputs(p)
    p.add_argument("--approve-by", required=True, metavar="NAME")
    p.add_argument("--log", default="disposition_log.csv")
    p.add_argument("--out", help="folder for the approval sheet, list and memo")
    p.add_argument("--months", type=int, default=12)
    p.set_defaults(func=cmd_dispose)

    p = sub.add_parser("verify-log", help="check the disposition log hash chain")
    p.add_argument("log", nargs="?", default="disposition_log.csv")
    p.add_argument("--expect-head", help="head hash recorded at the last dispose run")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("forecast", help="records becoming eligible per month")
    _add_inputs(p)
    p.add_argument("--months", type=int, default=12)
    p.add_argument("--out", help="CSV file to write")
    p.set_defaults(func=cmd_forecast)

    p = sub.add_parser("generate", help="write a synthetic demo dataset")
    p.add_argument("--out", default="demo")
    p.add_argument("--records", type=int, default=2000)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--clean", action="store_true", help="omit the deliberate schedule problems")
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("eval", help="differential test against an independent implementation, plus mutants")
    p.add_argument("--cases", type=int, default=200)
    p.add_argument("--records", type=int, default=60)
    p.add_argument("--mutant-cases", type=int, default=60)
    p.add_argument("--seed", type=int, default=20261205)
    p.add_argument("--no-mutants", action="store_true")
    p.add_argument("--out", help="JSON file to write")
    p.set_defaults(func=cmd_eval)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
