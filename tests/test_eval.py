from retention_sched.evalharness import MUTANTS, differential, mutation_test


def test_engine_matches_oracle():
    res = differential(cases=40, records=60, seed=11)
    assert res["records"] == 2400
    assert res["mismatches"] == 0, res["examples"]
    assert {"eligible", "retained", "on_hold", "event_pending", "permanent", "no_rule", "unmapped"} <= set(res["statuses"])


def test_every_mutant_is_caught():
    rows = mutation_test(cases=40, records=60, seed=12)
    assert len(rows) == len(MUTANTS)
    missed = [r["mutant"] for r in rows if not r["killed"]]
    assert not missed, missed


def test_patches_are_undone():
    assert differential(cases=5, records=40, seed=13)["mismatches"] == 0
