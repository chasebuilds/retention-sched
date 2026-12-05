from datetime import date

from conftest import exception, hold, record, schedule, series
from retention_sched.engine import evaluate
from retention_sched.lint import lint_holds, lint_schedule


def one(sched, rec, as_of, holds=(), excs=()):
    ev = evaluate(sched, [rec], holds, excs, as_of)
    return ev.results[0], ev.issues


# --- statuses -----------------------------------------------------------------------------------

def test_eligible_on_the_day(as_of):
    s = schedule(series("A", "3y after created"))
    r, _ = one(s, record("R", "A", created="2023-12-01"), as_of)
    assert (r.status, r.eligible_on) == ("eligible", date(2026, 12, 1))
    r, _ = one(s, record("R", "A", created="2023-12-02"), as_of)
    assert (r.status, r.eligible_on) == ("retained", date(2026, 12, 2))


def test_event_pending_stays_retained(as_of):
    s = schedule(series("C", "7y after event:contract_end", events=["contract_end"]))
    r, _ = one(s, record("R", "C", created="2001-01-01"), as_of)
    assert (r.status, r.pending_event, r.eligible_on) == ("event_pending", "contract_end", None)


def test_permanent_never_eligible(as_of):
    r, _ = one(schedule(series("P", "permanent", "transfer")), record("R", "P", created="1990-01-01"), as_of)
    assert r.status == "permanent"


def test_series_with_no_retention(as_of):
    r, issues = one(schedule(series("N", "")), record("R", "N"), as_of)
    assert r.status == "no_rule"
    assert any(i.code == "no-rule" for i in issues)


def test_unknown_series_only_is_unmapped(as_of):
    r, issues = one(schedule(series("A", "1y after created")), record("R", "ZZZ"), as_of)
    assert r.status == "unmapped"
    assert any(i.code == "unknown-series" for i in issues)


# --- multiple series: longest retention wins ----------------------------------------------------

def test_longest_date_wins(as_of):
    s = schedule(series("A", "3y after created", "destroy"), series("B", "7y after created", "review"))
    r, issues = one(s, record("R", "A;B", created="2018-06-01"), as_of)
    assert (r.series_id, r.eligible_on, r.action, r.status) == ("B", date(2025, 6, 1), "review", "eligible")
    assert any(i.code == "multi-series" and "longest retention wins: B" in i.message for i in issues)
    assert "multi_series" in r.flags


def test_permanent_beats_dates(as_of):
    s = schedule(series("A", "3y after created"), series("P", "permanent", "transfer"))
    r, _ = one(s, record("R", "A;P", created="2000-01-01"), as_of)
    assert (r.status, r.series_id) == ("permanent", "P")


def test_pending_beats_dates(as_of):
    s = schedule(series("A", "1y after created"), series("C", "2y after event:closed", events=["closed"]))
    r, _ = one(s, record("R", "A;C", created="2000-01-01"), as_of)
    assert (r.status, r.series_id) == ("event_pending", "C")


def test_no_rule_beats_everything(as_of):
    s = schedule(series("P", "permanent"), series("N", ""))
    r, _ = one(s, record("R", "P;N"), as_of)
    assert (r.status, r.series_id) == ("no_rule", "N")


def test_unknown_plus_known_uses_known(as_of):
    s = schedule(series("A", "1y after created"))
    r, _ = one(s, record("R", "A;GONE", created="2020-01-01"), as_of)
    assert (r.status, r.series_id) == ("eligible", "A")
    assert "unknown_series" in r.flags


def test_series_cutoff_overrides_schedule(as_of):
    s = schedule(series("F", "1y after created", cutoff="fiscal_year"), cutoff="calendar_year")
    r, _ = one(s, record("R", "F", created="2024-05-10"), as_of)
    assert r.eligible_on == date(2025, 7, 1)


# --- legal holds --------------------------------------------------------------------------------

def test_hold_beats_eligibility(as_of):
    s = schedule(series("A", "1y after created"))
    r, _ = one(s, record("R", "A", created="2010-01-01"), as_of, [hold("H1", series=["A"])])
    assert (r.status, r.base_status, r.hold_ids) == ("on_hold", "eligible", ["H1"])


def test_hold_applies_to_non_eligible_records_too(as_of):
    s = schedule(series("P", "permanent"))
    r, _ = one(s, record("R", "P"), as_of, [hold("H1", record_ids=["R"])])
    assert (r.status, r.base_status) == ("on_hold", "permanent")


def test_release_recomputes(as_of):
    s = schedule(series("A", "1y after created"))
    rec = record("R", "A", created="2010-01-01")
    h = hold("H1", series=["A"], start="2020-01-01", release="2026-12-01")
    r, _ = one(s, rec, date(2026, 11, 30), [h])
    assert r.status == "on_hold"
    r, _ = one(s, rec, date(2026, 12, 1), [h])  # release day: hold no longer active
    assert (r.status, r.hold_ids) == ("eligible", [])


def test_hold_not_started_yet(as_of):
    s = schedule(series("A", "1y after created"))
    r, _ = one(s, record("R", "A", created="2010-01-01"), as_of, [hold("H1", series=["A"], start="2026-12-02")])
    assert r.status == "eligible"
    r, _ = one(s, record("R", "A", created="2010-01-01"), as_of, [hold("H1", series=["A"], start="2026-12-01")])
    assert r.status == "on_hold"


def test_hold_scope_dimensions_all_must_match(as_of):
    s = schedule(series("A", "1y after created"), series("B", "1y after created"))
    h = hold("H1", series=["A"], custodians=["Custodian 07"], date_from="2015-01-01", date_to="2016-12-31")
    hit = record("R1", "A", created="2015-06-01", owner="Custodian 07")
    wrong_owner = record("R2", "A", created="2015-06-01", owner="Custodian 08")
    wrong_series = record("R3", "B", created="2015-06-01", owner="Custodian 07")
    too_new = record("R4", "A", created="2017-01-01", owner="Custodian 07")
    no_date = record("R5", "A", created="", owner="Custodian 07")
    ev = evaluate(s, [hit, wrong_owner, wrong_series, too_new, no_date], [h], [], as_of)
    got = {r.record.record_id: bool(r.hold_ids) for r in ev.results}
    assert got == {"R1": True, "R2": False, "R3": False, "R4": False, "R5": True}


def test_named_record_ids_match_regardless_of_scope(as_of):
    s = schedule(series("A", "1y after created"))
    h = hold("H1", series=["ZZ"], record_ids=["R9"])
    r, _ = one(s, record("R9", "A", created="2010-01-01"), as_of, [h])
    assert r.hold_ids == ["H1"]


def test_multiple_holds_listed(as_of):
    s = schedule(series("A", "1y after created"))
    hs = [hold("H1", series=["A"]), hold("H2", record_ids=["R"]), hold("H3", series=["A"], release="2021-01-01")]
    r, _ = one(s, record("R", "A", created="2010-01-01"), as_of, hs)
    assert r.hold_ids == ["H1", "H2"]


# --- exceptions ---------------------------------------------------------------------------------

def test_exception_floor(as_of):
    s = schedule(series("A", "1y after created"))
    r, _ = one(s, record("R", "A", created="2010-01-01"), as_of, excs=[exception("R", retain_until="2029-12-31")])
    assert (r.status, r.eligible_on) == ("retained", date(2029, 12, 31))


def test_exception_override(as_of):
    s = schedule(series("A", "1y after created"))
    r, _ = one(s, record("R", "A", created="2020-01-01"), as_of, excs=[exception("R", override="10y after created")])
    assert (r.status, r.eligible_on, r.rule_text) == ("retained", date(2030, 1, 1), "10y after created")


# --- lint ---------------------------------------------------------------------------------------

def test_lint_finds_schedule_conflicts():
    s = schedule(
        series("A", "7y after event:contract_end", events=["contract_end"]),
        series("B", "3y after event:nowhere"),
        series("C", ""),
        series("D", "7y after created", disposition="shred"),
        series("E", "7y after creatd"),
        events=("contract_end",),
    )
    codes = {(i.code, i.subject) for i in lint_schedule(s)}
    assert ("unknown-event", "B") in codes
    assert ("no-retention", "C") in codes
    assert ("bad-disposition", "D") in codes
    assert ("bad-expression", "E") in codes
    assert not any(c[1] == "A" and c[0] != "no-citation" for c in codes)


def test_lint_holds_unknown_series():
    s = schedule(series("A", "1y after created"))
    issues = lint_holds(s, [hold("H1", series=["A", "OLD"]), hold("H2"), hold("H3", series=["A"], release="2019-01-01")])
    codes = {(i.code, i.subject) for i in issues}
    assert ("hold-unknown-series", "H1") in codes
    assert ("hold-empty-scope", "H2") in codes
    assert ("hold-release-before-start", "H3") in codes
