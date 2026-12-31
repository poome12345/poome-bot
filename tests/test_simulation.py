"""A few simulated rounds for each case. `python dev/simulate.py --seeds 40` plays many more."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dev"))

import simulate  # noqa: E402

SEEDS = range(4)


@pytest.fixture(scope="module")
def results():
    return {case: [simulate.play(case, seed) for seed in SEEDS] for case in simulate.CASES}


@pytest.mark.parametrize("case", simulate.CASES, ids=lambda case: case.name)
def test_the_bot_keeps_its_promises_in_every_round(results, case):
    assert [promise for report in results[case] for promise in simulate.broken_promises(report)] == []


def test_the_rounds_really_put_the_bot_under_pressure(results):
    by_name = {case.name: reports for case, reports in results.items()}
    assert all(report.forecast == 60 for report in by_name["normal"])
    assert sum(report.lost for report in by_name["10% of runs lost"]) > 10
    assert all(report.claude_calls <= 3 for report in by_name["Claude refusing"])
    assert any(report.missed for report in by_name["no free model at all"])
    assert max(r.most_in_a_day for reports in by_name.values() for r in reports) == simulate.LIMITS.daily_calls
    assert max(r.highest_meter_asked_at for reports in by_name.values() for r in reports) < 0.60
    print("\n" + simulate.table(results))


def test_the_simulator_notices_a_guard_that_does_not_stop(monkeypatch):
    """Proof that the checks can fail: with a guard that ignores the meter, the same rounds break promises."""
    monkeypatch.setattr(simulate.PlanGuard, "settle", lambda self, reading, now: None)
    reports = [simulate.play(simulate.CASES[5], seed) for seed in SEEDS]
    assert any("after a stop" in promise for report in reports for promise in simulate.broken_promises(report))
