import csv
import itertools

import pytest

from retention_sched.displog import GENESIS, LOG_FIELDS, append_entries, entry_hash, verify_log


def entries(n, start=1):
    return [{"logged_at": "2026-12-01T00:00:00Z", "run_id": "RUN-1", "as_of": "2026-12-01", "record_id": f"R{i:03d}",
             "series_id": "A", "action": "destroy", "eligible_on": "2026-01-01", "owner": "Custodian 01",
             "system": "Share", "approved_by": "Custodian 07"} for i in range(start, start + n)]


def rows(path):
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))


def write(path, data):
    with path.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(data)


@pytest.fixture
def log(tmp_path):
    p = tmp_path / "log.csv"
    append_entries(p, entries(5))
    return p


def test_clean_chain(log):
    res = verify_log(log)
    assert res.ok and res.entries == 5
    data = rows(log)
    assert data[0] == LOG_FIELDS
    assert data[1][LOG_FIELDS.index("prev_hash")] == GENESIS
    for a, b in itertools.pairwise(data[1:]):
        assert b[LOG_FIELDS.index("prev_hash")] == a[LOG_FIELDS.index("entry_hash")]


def test_append_continues_chain(log):
    head_before = verify_log(log).head
    total, head = append_entries(log, entries(3, start=6))
    assert total == 8
    assert rows(log)[6][LOG_FIELDS.index("prev_hash")] == head_before
    assert verify_log(log).ok and verify_log(log).head == head


def test_modified_field_detected(log):
    data = rows(log)
    data[3][LOG_FIELDS.index("action")] = "transfer"
    write(log, data)
    res = verify_log(log)
    assert not res.ok
    assert any(p.startswith("line 4:") and "modified" in p for p in res.problems)


def test_modified_and_rehashed_entry_breaks_next_link(log):
    data = rows(log)
    row = dict(zip(LOG_FIELDS, data[2], strict=True))
    row["record_id"] = "R999"
    row["entry_hash"] = entry_hash(row)
    data[2] = [row[f] for f in LOG_FIELDS]
    write(log, data)
    res = verify_log(log)
    assert not res.ok
    assert any(p.startswith("line 4:") and "prev_hash" in p for p in res.problems)


def test_deleted_entry_detected(log):
    data = rows(log)
    del data[3]
    write(log, data)
    res = verify_log(log)
    assert not res.ok
    assert any("seq" in p for p in res.problems) and any("prev_hash" in p for p in res.problems)


def test_reordered_entries_detected(log):
    data = rows(log)
    data[2], data[3] = data[3], data[2]
    write(log, data)
    assert not verify_log(log).ok


def test_truncation_needs_head_anchor(log):
    head = verify_log(log).head
    data = rows(log)
    write(log, data[:-1])
    assert verify_log(log).ok  # a shorter chain is still a valid chain
    res = verify_log(log, expect_head=head)
    assert not res.ok and "head hash" in res.problems[-1]


def test_refuses_to_append_to_tampered_log(log):
    data = rows(log)
    data[1][LOG_FIELDS.index("owner")] = "Someone else"
    write(log, data)
    with pytest.raises(ValueError, match="refusing"):
        append_entries(log, entries(1, start=9))


def test_formula_values_are_guarded_and_still_verify(tmp_path):
    p = tmp_path / "log.csv"
    e = entries(1)[0] | {"system": "=HYPERLINK(\"x\")", "owner": "@Custodian"}
    append_entries(p, [e])
    data = rows(p)
    assert data[1][LOG_FIELDS.index("system")].startswith("'=")
    assert data[1][LOG_FIELDS.index("owner")] == "'@Custodian"
    assert verify_log(p).ok


def test_wrong_header_rejected(tmp_path):
    p = tmp_path / "log.csv"
    write(p, [["a", "b"], ["1", "2"]])
    res = verify_log(p)
    assert not res.ok and "header" in res.problems[0]
