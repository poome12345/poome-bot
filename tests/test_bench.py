"""Judges on trial: they see what the other judges see, and nobody hears them."""

from types import SimpleNamespace

import pytest

from forecast_bot import replay
from forecast_bot.bench import Bench
from forecast_bot.config import Settings
from forecast_bot.llm import LlmError
from forecast_bot.plan_guard import ClaudeSkipped

from .fakes import NOW, ScriptedModel, question
from .test_pipeline import Claude, bot

ANSWER = "Probability: 90%"


def test_every_judge_gets_the_same_brief_and_none_of_them_changes_the_forecast():
    trial = {"helium": ScriptedModel("helium", [ANSWER]), "claude-x:high": Claude(ANSWER)}
    alone, tested = bot(), bot()
    before, after = alone.forecast(question()), tested.forecast(question())
    found = Bench(trial).answers(tested, question(), after)
    assert [(member.model, member.value) for member in found] == [("helium", 0.9), ("claude-x:high", 0.9)]
    assert after.value == before.value and len(after.members) == 2 and tested.claude is None
    assert trial["helium"].calls[0]["prompt"] == tested.second.calls[0]["prompt"]
    assert trial["claude-x:high"].calls[0]["question"] is None  # a trial is no reason to skip the question later


def test_a_judge_that_fails_or_has_no_quota_left_costs_nothing():
    b = bot()
    done = b.forecast(question())
    empty = ScriptedModel("empty", [ANSWER])
    empty.unusable = "no daily quota left"
    trial = {
        "broken": ScriptedModel("broken", [LlmError("HTTP 503")]),
        "empty": empty,
        "odd": SimpleNamespace(usable=lambda: 1 / 0),
        "claude-x:low": Claude(ClaudeSkipped("paused")),
        "fine": ScriptedModel("fine", [ANSWER]),
    }
    assert [member.model for member in Bench(trial).answers(b, question(), done)] == ["fine"]
    assert empty.calls == []


@pytest.mark.parametrize(("resolution", "sign"), [("yes", 1), ("no", -1), (None, None)])
def test_what_they_say_is_noted_with_points_once_the_answer_is_known(resolution, sign):
    b, settings = bot(), Settings()
    asked = question(resolution=resolution, open_time=NOW)
    bench = Bench({"helium": ScriptedModel("helium", [ANSWER])})
    (row,) = replay.replay([asked], b, settings, lambda: NOW, 5, bench) if resolution else [
        {"bench": replay.tried(asked, bench.answers(b, asked, b.forecast(asked)), settings)}
    ]  # fmt: skip
    (said,) = row["bench"]
    assert said["model"] == "helium" and said["exact"] == pytest.approx(0.9)
    assert said["points"] is None if sign is None else said["points"] * sign > 0


def test_the_bench_is_built_from_names_and_claude_stays_behind_the_same_guard(tmp_path):
    claude = SimpleNamespace(guard=object(), clock=lambda: NOW)
    names = "gemini-helium, claude-sonnet-5-6:high,claude-haiku-5-5,"
    settings = Settings(claude_token="t")
    bench = Bench.build(names, settings, claude)
    assert list(bench.judges) == ["gemini-helium", "claude-sonnet-5-6:high", "claude-haiku-5-5:medium"]
    sonnet, haiku = (bench.judges[name] for name in list(bench.judges)[1:])
    assert sonnet.guard is haiku.guard is claude.guard and sonnet.command()[2:6] == [
        "--model", "claude-sonnet-5-6", "--effort", "high",
    ]  # fmt: skip
    assert list(Bench.build(names, settings, None).judges) == ["gemini-helium"]
    kept = Bench.build(names, settings, claude, tmp_path).judges
    assert {judge.path.name for judge in kept.values()} == {
        "bench-gemini-helium.jsonl", "bench-claude-sonnet-5-6-high.jsonl", "bench-claude-haiku-5-5.jsonl",
    }  # fmt: skip
