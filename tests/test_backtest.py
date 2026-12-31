import math
from datetime import date

import pytest

from forecast_bot import backtest, numeric
from forecast_bot.config import Settings
from forecast_bot.loop import FreeLoop
from forecast_bot.pipeline import Forecast, Forecaster
from forecast_bot.research import PAGE, Source

from .fakes import NOW, PLAN, FakeResearch, Response, ScriptedModel, Session, question, study_json


def test_binary_and_choice_scores_are_zero_at_chance():
    assert backtest.score(question(resolution="yes"), 0.5) == pytest.approx(0)
    assert backtest.score(question(resolution="no"), 0.25) == pytest.approx(100 * (math.log2(0.75) + 1))
    mc = question("multiple_choice", resolution="Green")
    assert backtest.score(mc, {"Red": 1 / 3, "Green": 1 / 3, "Blue": 1 / 3}) == pytest.approx(0)


def test_numeric_score_rewards_mass_on_the_outcome():
    q = question("numeric", resolution="40")
    sharp = numeric.from_percentiles({2.5: 35, 50: 40, 97.5: 45}, q)
    vague = numeric.from_percentiles({2.5: 1, 50: 50, 97.5: 99}, q)
    assert backtest.score(q, sharp) > backtest.score(q, vague)


class FakeForecaster:
    def __init__(self):
        self.calls = []

    def forecast(self, q, as_of=None):
        self.calls.append(as_of)
        if q.title == "broken":
            raise RuntimeError("no runs")
        return Forecast(q, 0.8, {}, "")


def test_run_replays_at_open_time_and_summarises(tmp_path):
    questions = [
        question(resolution="yes"),
        question(resolution="no"),
        question(title="broken", resolution="yes"),
        question(resolution="annulled"),
    ]
    forecaster = FakeForecaster()
    summary = backtest.run(questions, forecaster, out=tmp_path / "rows.jsonl")
    assert forecaster.calls[0] == questions[0].open_time
    assert summary["questions"] == 3 and summary["scored"] == 2 and summary["failed"] == 1
    assert summary["mean_brier"] == pytest.approx((0.04 + 0.64) / 2)
    assert len((tmp_path / "rows.jsonl").read_text().splitlines()) == 3


def test_save_and_load_round_trip(tmp_path):
    questions = [question("multiple_choice", resolution="Red"), question("numeric", resolution="12.5")]
    backtest.save(questions, tmp_path / "q.jsonl")
    assert backtest.load(tmp_path / "q.jsonl") == questions


def test_manifold_keeps_resolved_well_traded_markets_after_the_cutoff():
    def market(i, **kw):
        base = {
            "id": f"m{i}",
            "question": f"Q{i}?",
            "url": f"https://manifold.markets/x/q{i}",
            "resolution": "YES",
            "uniqueBettorCount": 50,
            "createdTime": 1_790_000_000_000,
            "closeTime": 1_796_000_000_000,
        }
        return {**base, **kw}

    page = [
        market(1),
        market(2, resolution="CANCEL"),
        market(3, uniqueBettorCount=3),
        market(4, closeTime=1_700_000_000_000),
        market(5, resolution="NO"),
    ]

    def answer(method, url, kw):
        if url.endswith("/search-markets"):
            return Response(body=page if kw["params"]["offset"] == 0 else [])
        return Response(body={"textDescription": "details"})

    found = backtest.manifold_questions(Session(answer), limit=10, closed_after=date(2026, 6, 1))
    assert [(q.title, q.resolution) for q in found] == [("Q1?", "yes"), ("Q5?", "no")]
    assert found[0].description == "details"


def test_research_is_searched_once_and_read_from_the_file_afterwards(tmp_path):
    inner = FakeResearch([Source(PAGE, "A", "https://a.org/", "", "text")], [Source(PAGE, "B", "https://b.org/")])
    cached = backtest.CachingResearch(inner, tmp_path / "research.jsonl")
    for _ in range(2):
        assert cached.first(question(), NOW, NOW) == inner.found
        assert cached.follow(["rain"], [], NOW, NOW) == inner.more
    assert len(inner.calls) == 2
    reloaded = backtest.CachingResearch(FakeResearch(), tmp_path / "research.jsonl")
    assert reloaded.first(question(), NOW, NOW) == inner.found and reloaded.inner.calls == []


def test_the_new_pipeline_can_be_backtested():
    q = question(resolution="yes", as_of=NOW)
    loop = FreeLoop(ScriptedModel("flash", [PLAN, study_json("Probability: 60%")]), FakeResearch(), Settings())
    forecaster = Forecaster(loop, ScriptedModel("lite", ["Probability: 80%"]), Settings())
    row = backtest._replay(q, forecaster)
    assert row["forecast"] == pytest.approx(0.7) and row["members"] == [0.6, 0.8]
    assert row["base_rate"] == 0.25 and row["complete"] is True
