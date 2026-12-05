import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

from retention_sched.cli import main
from retention_sched.exports import guard_cell, write_csv
from retention_sched.loaders import load_inventory, load_schedule

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def demo(tmp_path):
    assert main(["generate", "--out", str(tmp_path / "data"), "--records", "400", "--seed", "3"]) == 0
    return tmp_path / "data"


def test_lint_schedule_reports_demo_problems(demo, capsys):
    code = main(["lint-schedule", str(demo / "schedule.toml"), "--holds", str(demo / "holds.csv"),
                 "--inventory", str(demo / "inventory.csv")])
    out = capsys.readouterr().out
    assert code == 1
    for frag in ("no-retention", "unknown-event", "hold-unknown-series"):
        assert frag in out


def test_clean_schedule_lints_clean(tmp_path, capsys):
    main(["generate", "--out", str(tmp_path), "--records", "50", "--clean"])
    assert main(["lint-schedule", str(tmp_path / "schedule.toml")]) == 0


def test_evaluate_writes_all_formats(demo, tmp_path):
    out = tmp_path / "run"
    assert main(["evaluate", "--data", str(demo), "--as-of", "2026-12-01", "--out", str(out),
                 "--formats", "csv,json,md,html,xlsx"]) == 0
    for name in ("results.csv", "eligible.csv", "approval_sheet.csv", "issues.csv", "forecast.csv",
                 "results.json", "results.xlsx", "memo.md", "report.html"):
        assert (out / name).exists(), name
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["total"] == 400 == len(data["results"])
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "http://" not in html and "https://" not in html
    assert "</script><" not in html.split('id="data">', 1)[1].split("</script>", 1)[0]
    assert "Not legal advice" in (out / "memo.md").read_text(encoding="utf-8")


def test_xlsx_inventory_round_trip(demo, tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    with (demo / "inventory.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    wb.save(tmp_path / "inv.xlsx")
    a, _ = load_inventory(demo / "inventory.csv")
    b, _ = load_inventory(tmp_path / "inv.xlsx")
    assert [(r.record_id, r.created, r.events, r.series_ids) for r in a] == \
        [(r.record_id, r.created, r.events, r.series_ids) for r in b]


def test_dispose_then_verify_then_rerun(demo, tmp_path, capsys):
    log = tmp_path / "logs" / "disposition_log.csv"
    args = ["dispose", "--data", str(demo), "--as-of", "2026-12-01", "--approve-by", "Custodian 07",
            "--log", str(log), "--out", str(tmp_path / "signoff")]
    assert main(args) == 0
    first = capsys.readouterr().out
    head = next(line.split()[-1] for line in first.splitlines() if line.startswith("head hash"))
    assert main(["verify-log", str(log), "--expect-head", head]) == 0
    assert main(args) == 0
    assert " 0 entries logged" in capsys.readouterr().out
    assert (tmp_path / "signoff" / "approval_sheet.csv").exists()
    text = log.read_text(encoding="utf-8").replace("destroy", "transfer", 1)
    log.write_text(text, encoding="utf-8")
    assert main(["verify-log", str(log)]) == 1


def test_forecast_command(demo, tmp_path, capsys):
    assert main(["forecast", "--data", str(demo), "--as-of", "2026-12-01", "--months", "3",
                 "--out", str(tmp_path / "f.csv")]) == 0
    with (tmp_path / "f.csv").open(encoding="utf-8", newline="") as fh:
        assert [r["month"] for r in csv.DictReader(fh)] == ["2026-12", "2027-01", "2027-02"]


def test_bad_date_argument_is_a_usage_error():
    with pytest.raises(SystemExit) as info:
        main(["evaluate", "--data", ".", "--as-of", "2023-02-29"])
    assert info.value.code == 2


def test_csv_formula_guard(tmp_path):
    assert guard_cell("=SUM(A1)") == "'=SUM(A1)"
    assert guard_cell("+1") == "'+1"
    assert guard_cell("-2") == "'-2"
    assert guard_cell("@cmd") == "'@cmd"
    assert guard_cell("\tx") == "'\tx"
    assert guard_cell("plain") == "plain"
    p = write_csv(tmp_path / "x.csv", ["a"], [{"a": "=cmd|' /C calc'!A0"}])
    assert p.read_text(encoding="utf-8").splitlines()[1].startswith("'=cmd")


def test_paths_with_spaces_and_unicode(tmp_path):
    folder = tmp_path / "Records Dept" / "Ärchive 2026"
    main(["generate", "--out", str(folder), "--records", "20"])
    s = load_schedule(folder / "schedule.toml")
    assert len(s.series) >= 11


def test_schedule_csv_format(tmp_path):
    p = tmp_path / "schedule.csv"
    write_csv(p, ["series_id", "title", "retention", "trigger_events", "disposition", "citation"],
              [{"series_id": "A", "title": "A", "retention": "7y after event:closed", "trigger_events": "closed",
                "disposition": "destroy", "citation": "User text"}])
    s = load_schedule(p, cutoff="calendar_year")
    assert s.series["A"].rule.trigger == "closed" and s.cutoff == "calendar_year"
    assert s.known_events() == {"closed"}


def test_module_entry_point():
    res = subprocess.run([sys.executable, "-m", "retention_sched", "--version"], capture_output=True, text=True,
                         cwd=ROOT, env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")})
    assert res.returncode == 0 and "retention-sched" in res.stdout


def test_no_em_dashes_in_repo():
    dash = chr(0x2014)
    for p in ROOT.rglob("*"):
        if p.is_file() and p.suffix in {".py", ".md", ".toml", ".html", ".yml", ".csv", ".txt"} \
                and not any(part in {".venv", "venv", "out", "build"} or (part.startswith(".") and part != ".github")
                            for part in p.relative_to(ROOT).parts[:-1]):
            assert dash not in p.read_text(encoding="utf-8"), p
