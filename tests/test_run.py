from datetime import timedelta

import pytest

from forecast_bot import run
from forecast_bot.config import Settings
from forecast_bot.due import Posted
from forecast_bot.pipeline import Forecast, ForecastError, Member

from .fakes import NOW, question


class FakePlatform:
    def __init__(self, refuse_forecast=(), refuse_comment=()):
        self.posted = []
        self.refuse_forecast, self.refuse_comment = set(refuse_forecast), set(refuse_comment)

    def post_forecast(self, q, payload):
        if q.question_id in self.refuse_forecast:
            raise RuntimeError("the answer repeats 0.3123")
        self.posted.append(("forecast", q.question_id, payload))

    def post_comment(self, post_id, text):
        if post_id in self.refuse_comment:
            raise RuntimeError("the answer repeats 0.3123")
        self.posted.append(("comment", post_id, text))


class FakeForecaster:
    def __init__(self, fail_on=(), nothing_on=()):
        self.fail_on, self.nothing_on, self.seen = set(fail_on), set(nothing_on), []

    def forecast(self, q, as_of=None):
        self.seen.append(q.question_id)
        if q.question_id in self.fail_on:
            raise RuntimeError("boom 0.3123")
        if q.question_id in self.nothing_on:
            raise ForecastError("no model gave a usable forecast")
        return Forecast(q, 0.3123, {"probability_yes": 0.3123}, "**Forecast:** 31.2%", [Member("m0", "x", 0.3123)])


def closing(qid, hours):
    return question(question_id=qid, post_id=qid, close_time=NOW + timedelta(hours=hours))


@pytest.fixture
def play(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))

    def _play(questions, platform=None, forecaster=None, clock=lambda: NOW, **kw):
        platform, forecaster = platform or FakePlatform(), forecaster or FakeForecaster()
        posted = Posted(tmp_path / "posted.json")
        settings = Settings(workers=1, run_budget_minutes=35)
        outcomes = run.forecast_all(settings, platform, forecaster, questions, posted, clock, **kw)
        run.write_summary(outcomes, ["a note"])
        return outcomes, platform, forecaster, posted, (tmp_path / "summary.md").read_text()

    return _play


def test_each_question_gets_its_forecast_and_then_one_comment(play):
    outcomes, platform, _, posted, summary = play([closing(2, 3), closing(1, 5)])
    assert [p[:2] for p in platform.posted] == [("forecast", 2), ("comment", 2), ("forecast", 1), ("comment", 1)]
    assert all(o.ok for o in outcomes) and posted.ids == {1, 2}
    assert "forecast posted" in summary and "m0" in summary and "a note" in summary


def test_a_dry_run_posts_nothing_and_writes_the_forecasts(play, tmp_path):
    _, platform, _, posted, _ = play([closing(1, 5)], out=tmp_path / "out.json", dry_run=True)
    assert platform.posted == [] and posted.ids == set()
    assert '"probability_yes": 0.3123' in (tmp_path / "out.json").read_text()


def test_one_failure_does_not_stop_the_rest_and_nothing_shows_the_forecast(play, caplog):
    questions = [closing(i, i) for i in (1, 2, 3, 4, 5)]
    outcomes, platform, _, posted, summary = play(
        questions, FakePlatform(refuse_forecast={3}, refuse_comment={4}), FakeForecaster(fail_on={1}, nothing_on={2})
    )
    assert [o.ok for o in outcomes] == [False, False, False, False, True]
    assert [p[:2] for p in platform.posted] == [("forecast", 4), ("forecast", 5), ("comment", 5)]
    assert posted.ids == {4, 5}  # a forecast whose comment failed is still made and is never repeated
    assert "0.31" not in summary + caplog.text and "31.2" not in summary + caplog.text


def test_a_forecast_that_can_not_be_noted_is_still_posted_with_its_comment(play, monkeypatch):
    monkeypatch.setattr(Posted, "add", lambda self, number: 1 / 0)
    outcomes, platform, _, _, _ = play([closing(1, 5), closing(2, 6)])
    assert all(o.ok for o in outcomes) and len(platform.posted) == 4


def test_the_round_stops_starting_questions_when_its_time_is_up(play):
    times = iter([NOW, NOW, NOW + timedelta(minutes=40), NOW + timedelta(minutes=41)])
    outcomes, _, forecaster, _, _ = play([closing(1, 5), closing(2, 6), closing(3, 7)], clock=lambda: next(times))
    assert forecaster.seen == [1]
    assert [o.ok for o in outcomes] == [True, True, True] and "next run" in outcomes[2].status
