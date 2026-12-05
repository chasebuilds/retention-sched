"""CSV, JSON and xlsx writers with a spreadsheet formula-injection guard."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

_TRIGGERS = ("=", "+", "-", "@", "\t", "\r", "\n")


def guard_cell(value: object) -> str:
    """Prefix a quote to text a spreadsheet would run as a formula (=, +, -, @, tab, CR, LF)."""
    text = "" if value is None else str(value)
    if text and text[0] in _TRIGGERS:
        return "'" + text
    return text


def write_csv(path: str | Path, fields: Sequence[str], rows: Iterable[Mapping[str, object]]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(fields)
        for row in rows:
            w.writerow([guard_cell(row.get(f, "")) for f in fields])
    return path


def write_json(path: str | Path, data: object) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return path


def write_xlsx(path: str | Path, sheets: Mapping[str, tuple[Sequence[str], Iterable[Mapping[str, object]]]]) -> Path:
    """One worksheet per entry. Every cell is written as guarded text, so nothing evaluates."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError as exc:  # pragma: no cover - depends on the optional extra
        raise SystemExit("xlsx output needs the optional extra: pip install 'retention-sched[xlsx]'") from exc
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    for name, (fields, rows) in sheets.items():
        ws = wb.create_sheet(title=name[:31])
        ws.append(list(fields))
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for row in rows:
            ws.append([guard_cell(row.get(f, "")) for f in fields])
            for cell in ws[ws.max_row]:
                cell.data_type = "s"
        ws.freeze_panes = "A2"
        for i, f in enumerate(fields, start=1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = max(10, min(40, len(f) + 4))
    wb.save(path)
    return path
