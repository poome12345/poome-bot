import shutil
from datetime import UTC, datetime, timedelta

import pytest

from forecast_bot import brief, plan_test
from forecast_bot.plan_guard import ClaudeSkipped, Limits, PlanGuard, Reading
from forecast_bot.prompts import RULES

from .test_claude_plan import real_claude, stand_in  # noqa: F401  (fixtures)

BEFORE, AFTER = datetime(2027, 1, 3, 23, 59, tzinfo=UTC), datetime(2027, 1, 4, 0, 0, tzinfo=UTC)


def test_the_sample_briefs_are_as_long_as_a_brief_can_get_and_all_differ():
    samples = [plan_test.sample(number, AFTER) for number in range(1, 11)]
    assert all(3800 < brief.tokens(RULES) + brief.tokens(text) <= 4000 for text in samples)
    assert len(set(samples)) == 10


def points(*values):
    return list(values)


@pytest.mark.parametrize(
    ("week", "started", "passed", "words"),
    [
        (points(*[10 + 0.13 * i for i in range(10)]), AFTER, True, "about 1.3 points"),
        (points(*[10 + 0.13 * i for i in range(10)]), BEFORE, False, "about 2.6 points"),  # counts double
        (points(*[10 + 0.25 * i for i in range(10)]), AFTER, True, "about 2.5 points"),
        (points(*[10 + 0.26 * i for i in range(10)]), AFTER, False, "FAILED"),
        (points(*[10] * 9, 11), AFTER, True, "only moves in whole points, so the answer is a range"),
        (points(*[10] * 9, 11), BEFORE, False, "NOT CLEAR"),
        (points(*[10] * 10), BEFORE, True, "between 0 and 2.2 points"),
        (points(*[10] * 8, 13, 14), AFTER, False, "FAILED"),
        (points(10.1, 10.2, 10.4), AFTER, True, "steps of 0.1 points"),
        (points(60, 1), AFTER, False, "started again"),
        (points(10), AFTER, False, "Not enough"),
        ([], AFTER, False, "Not enough"),
    ],
)
def test_the_verdict(week, started, passed, words):
    ok, lines = plan_test.verdict([round(p, 4) for p in week], started)
    assert ok is passed and words in " ".join(lines)
    assert ("counts half" in " ".join(lines)) == (started < plan_test.HALF_COUNT_ENDS and len(week) > 1)


class Metered:
    """A ClaudePlan stand-in whose weekly meter climbs by a fixed amount with every call."""

    def __init__(self, tmp_path, step, stop_after=99):
        self.guard = PlanGuard(tmp_path / "s.json", Limits(), True, True)
        self.step, self.stop_after, self.calls = step, stop_after, 0

    def complete(self, prompt):
        if self.calls >= self.stop_after:
            raise ClaudeSkipped("paused until later")
        self.calls += 1
        self.guard.settle(Reading(week=0.10 + self.step * self.calls, session=0.05), AFTER)


def test_the_meter_is_printed_after_each_call_and_the_first_reading_is_the_baseline(tmp_path):
    said = []
    assert plan_test.run(Metered(tmp_path, 0.0021), lambda: AFTER, 10, said.append) == 0
    assert "Call 1: answered; week 10.21%, five hours 5%" in said
    assert "rose 1.89 points over 9 calls" in " ".join(said) and "about 2.1 points" in " ".join(said)


def test_the_test_ends_when_the_guard_says_no_and_uses_what_it_has(tmp_path):
    said = []
    assert plan_test.run(Metered(tmp_path, 0.0021, stop_after=4), lambda: AFTER, 10, said.append) == 0
    assert "Call 5: the guard said no (paused until later). The test stops here." in said
    assert "over 3 calls" in " ".join(said)


@pytest.mark.skipif(shutil.which("claude") is None, reason="Claude Code is not installed")
def test_real_plan_test_against_the_stand_in(real_claude):  # noqa: F811
    claude, requests = real_claude("rise")
    clock = lambda: datetime.now(UTC) + timedelta(days=30)  # noqa: E731  (after the half-count days)
    said = []
    assert plan_test.run(claude, clock, 5, said.append) == 1  # 0.3 points a call is over the limit
    assert len(requests()) == 5 and "and 3.2 points of the week" in " ".join(said) and "FAILED" in said[-1]
