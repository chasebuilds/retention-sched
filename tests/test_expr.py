import pytest

from retention_sched.dates import Duration
from retention_sched.expr import RetentionSyntaxError, parse_retention


@pytest.mark.parametrize(
    ("text", "permanent", "duration", "trigger"),
    [
        ("7y after event:contract_end", False, Duration(7, 0, 0), "contract_end"),
        ("3y after created", False, Duration(3, 0, 0), "created"),
        ("permanent", True, Duration(), None),
        ("PERMANENTLY", True, Duration(), None),
        ("until superseded + 1y", False, Duration(1, 0, 0), "superseded"),
        ("until superseded", False, Duration(), "superseded"),
        ("until event:policy_retired + 6m", False, Duration(0, 6, 0), "policy_retired"),
        ("1y6m after created", False, Duration(1, 6, 0), "created"),
        ("1 year + 6 months after created", False, Duration(1, 6, 0), "created"),
        ("18 mos after created", False, Duration(0, 18, 0), "created"),
        ("2w after created", False, Duration(0, 0, 14), "created"),
        ("90 days after event:termination", False, Duration(0, 0, 90), "termination"),
        ("1y 2w 3d after created", False, Duration(1, 0, 17), "created"),
        ("5y after event:phase2_end", False, Duration(5, 0, 0), "phase2_end"),
        ("  7Y   AFTER   EVENT : Contract_End ", False, Duration(7, 0, 0), "contract_end"),
        ("0d after created", False, Duration(), "created"),
    ],
)
def test_valid_forms(text, permanent, duration, trigger):
    rule = parse_retention(text)
    assert rule.permanent is permanent
    assert rule.duration == duration
    assert rule.trigger == trigger


@pytest.mark.parametrize(
    ("text", "fragment", "pos"),
    [
        ("", "empty", 0),
        ("   ", "empty", 0),
        ("7 after created", "unknown unit 'after'", 2),
        ("7x after created", "unknown unit 'x'", 1),
        ("7y", "missing trigger", 2),
        ("7y after", "expected 'created' or 'event:NAME'", 8),
        ("7y after contract_end", "write 'event:contract_end'", 9),
        ("7y before created", "expected 'after'", 3),
        ("7y after created now", "unexpected 'now'", 17),
        ("until", "expected an event", 5),
        ("until created", "unknown trigger 'created'", 6),
        ("7y after event contract_end", "expected ':'", 15),
        ("7y after event:", "expected an event name", 15),
        ("forever", "expected 'permanent'", 0),
        ("7y after created; drop", "unexpected character ';'", 16),
        ("permanent + 1y", "unexpected '+'", 10),
    ],
)
def test_errors_point_at_the_problem(text, fragment, pos):
    with pytest.raises(RetentionSyntaxError) as info:
        parse_retention(text)
    err = info.value
    assert fragment in err.message
    assert err.pos == pos
    rendered = str(err).splitlines()
    assert rendered[-1].index("^") - 4 == pos


def test_canonical_round_trip():
    for text in ["7y after event:contract_end", "1y6m after created", "permanent", "30d after created"]:
        rule = parse_retention(text)
        again = parse_retention(rule.canonical())
        assert (again.permanent, again.duration, again.trigger) == (rule.permanent, rule.duration, rule.trigger)
