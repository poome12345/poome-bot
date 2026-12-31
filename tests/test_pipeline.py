from datetime import timedelta

import pytest

from forecast_bot import numeric
from forecast_bot.comment import render_comment
from forecast_bot.config import Settings
from forecast_bot.facts import Fact
from forecast_bot.llm import LlmError
from forecast_bot.loop import FreeLoop, Member, Study
from forecast_bot.pipeline import Forecaster, ForecastError
from forecast_bot.plan_guard import ClaudeSkipped
from forecast_bot.prompts import PERCENTILES
from forecast_bot.research import HEADLINE, RESULT, Source

from .fakes import NOW, PLAN, FakeResearch, ScriptedModel, question, study_json
from .test_claude_plan import real, real_claude, stand_in  # noqa: F401  (fixtures)

NEWS = Source(HEADLINE, "It rained in the valley - Reuters", "", "2026-12-05")
SNIPPET = Source(RESULT, "Radar", "https://a.org/x", "", "heavy rain is falling now")


class Claude(ScriptedModel):
    def __init__(self, *answers):
        super().__init__("claude-opus-5-6", answers)

    def complete(self, prompt, question=None):
        reply = super().complete(prompt)
        self.calls[-1]["question"] = question
        return reply


STUDY = study_json()


def bot(free=(PLAN, STUDY), second=("Probability: 40%",), claude=None, clock=lambda: NOW, **settings):
    settings = Settings(**settings)
    loop = FreeLoop(ScriptedModel("flash", free), FakeResearch([NEWS, SNIPPET]), settings, clock)
    return Forecaster(loop, ScriptedModel("lite", second), settings, claude, clock)


def test_the_forecast_is_the_plain_mean_of_two_free_models_and_claude():
    claude = Claude("Reasoned.\nProbability: 80%")
    result = bot(claude=claude).forecast(question())
    assert result.payload == {"probability_yes": pytest.approx((0.3 + 0.4 + 0.8) / 3)}
    assert [member.model for member in result.members] == ["flash", "lite", "claude-opus-5-6"]
    assert result.claude == "Claude used" and claude.calls[0]["question"] == 10 and len(claude.calls) == 1


def test_claude_gets_the_facts_but_not_what_the_free_models_think():
    fact = {"claim": "It rained.", "quote": "heavy rain is falling now", "url": SNIPPET.url}
    claude = Claude("Probability: 50%")
    free = [PLAN, study_json("Probability: 37.37%", facts=[fact], reasoning="FREE-REASONING")]
    bot(free, ["SECOND-REASONING\nProbability: 41.41%"], claude).forecast(question())
    brief = claude.calls[0]["prompt"]
    assert "heavy rain is falling now" in brief and "one time in four" in brief and "It rained in the valley" in brief
    for secret in ("37.37", "41.41", "FREE-REASONING", "SECOND-REASONING"):
        assert secret not in brief


def test_the_second_opinion_comes_from_another_model_with_the_same_facts():
    asked = []

    class Second(ScriptedModel):
        def complete(self, prompt, skip=()):
            asked.append((set(skip), prompt))
            return super().complete(prompt)

    b = bot()
    b.second = Second("lite", ["Probability: 40%"])
    b.forecast(question())
    ((skipped, prompt),) = asked
    assert skipped == {"flash"} and "It rained in the valley" in prompt and "30%" not in prompt


@pytest.mark.parametrize(
    ("answer", "note"),
    [
        (ClaudeSkipped("paused until 2026-12-09 12:00 UTC"), "Claude skipped: paused until 2026-12-09 12:00 UTC"),
        (
            LlmError("claude-opus-5-6: no answer"),
            "Claude failed: claude-opus-5-6: no answer",
        ),
        (RuntimeError("PRIVATE"), "Claude failed: RuntimeError"),
        ("I can't say, maybe 73.", "Claude used, but its forecast could not be read"),
    ],
)
def test_without_claude_the_free_models_carry_on_and_the_reason_is_noted(answer, note):
    claude = Claude(answer)
    result = bot(claude=claude).forecast(question())
    assert result.value == pytest.approx(0.35) and len(result.members) == 2 and len(claude.calls) == 1
    assert note in result.claude and "PRIVATE" not in result.claude and "73" not in result.claude


def test_when_every_free_model_fails_claude_answers_from_the_first_search():
    claude = Claude("Probability: 20%")
    result = bot([RuntimeError("quota")], [RuntimeError("quota")], claude).forecast(question())
    assert result.value == pytest.approx(0.2) and [m.model for m in result.members] == ["claude-opus-5-6"]
    brief = claude.calls[0]["prompt"]
    assert "WHAT A SEARCH FOUND" in brief and "heavy rain is falling now" in brief


def test_when_nothing_works_nothing_is_forecast():
    down = [RuntimeError("quota")]
    with pytest.raises(ForecastError, match="no model gave a usable forecast"):
        bot(down, down).forecast(question())
    with pytest.raises(ForecastError, match="paused"):
        bot(down, down, Claude(ClaudeSkipped("paused until tomorrow"))).forecast(question())


def test_a_question_about_to_close_is_not_given_to_claude():
    claude = Claude("Probability: 80%")
    result = bot(claude=claude).forecast(question(close_time=NOW + timedelta(minutes=14)))
    assert claude.calls == [] and "closes too soon" in result.claude
    bot(claude=claude).forecast(question(close_time=NOW + timedelta(minutes=16)))
    assert len(claude.calls) == 1


def test_a_backtest_never_asks_claude():
    claude, past = Claude("Probability: 80%"), NOW.replace(month=8)
    b = bot(claude=claude)
    result = b.forecast(question(), as_of=past)
    assert claude.calls == [] and result.claude == ""
    assert {call[-1] for call in b.loop.research.calls} == {past}
    assert "Today is 2026-08-06" in b.loop.pool.calls[0]["prompt"]


def test_the_limits_hold_for_yes_no_and_for_options():
    sure = bot([PLAN, study_json("Probability: 99%")], ["Probability: 99%"]).forecast(question())
    assert sure.value == 0.97
    never = bot([PLAN, study_json("Probability: 1%")], ["Probability: 1%"]).forecast(question())
    assert never.value == 0.03
    shares = "Red: 100%\nGreen: 0%\nBlue: 0%"
    result = bot([PLAN, study_json(shares)], [shares]).forecast(question("multiple_choice"))
    values = result.payload["probability_yes_per_category"]
    assert min(values.values()) >= 0.01 - 1e-12 and sum(values.values()) == pytest.approx(1)


def test_shrinking_is_off_unless_the_owner_turns_it_on():
    assert bot().forecast(question()).value == pytest.approx(0.35)
    shrunk = bot(binary_shrink=0.6).forecast(question())
    assert shrunk.value == pytest.approx(0.6 * 0.35 + 0.2) and "weight 0.60" in shrunk.comment


@pytest.mark.parametrize("kind", ["numeric", "discrete", "date"])
def test_ranges_become_a_curve_that_metaculus_accepts(kind):
    values = [f"2027-0{i}-15" for i in range(1, 10)] if kind == "date" else range(1, 10)
    lines = "\n".join(f"Percentile {p:g}: {v}" for p, v in zip(PERCENTILES, values, strict=True))
    q = question(kind)
    result = bot([PLAN, study_json(lines)], [lines], Claude(f"Why.\n{lines}")).forecast(q)
    numeric.check(result.payload["continuous_cdf"], q)
    assert len(result.members) == 3 and result.comment.startswith("**Forecast:** median")


def test_the_comment_explains_the_forecast_and_holds_no_key():
    fact = {"claim": "It rained.", "quote": "heavy rain is falling now", "url": SNIPPET.url}
    leaked = "Found sk-ant-oat01-abcdefghijklmnop12."
    free = [PLAN, study_json(facts=[fact, {"claim": "Unproven."}], reasoning=leaked)]
    b = bot(free, claude=Claude("My view, plain-key.\nProbability: 50%"), gemini_api_key="plain-key")
    comment = b.forecast(question()).comment
    assert comment.startswith("**Forecast:** 40.0%") and "flash, lite, claude-opus-5-6" in comment
    assert '"heavy rain is falling now" (a.org) https://a.org/x' in comment and "(not verified) Unproven." in comment
    assert "My view, " in comment and "1 x headline" in comment and "one time in four" in comment
    assert "sk-ant" not in comment and "plain-key" not in comment and comment.count("[removed]") == 2


@real
def test_real_claude_code_judges_a_question_once_and_its_answer_counts(real_claude):  # noqa: F811
    claude, requests = real_claude("normal")
    b = bot(claude=claude)
    first = b.forecast(question())
    assert first.claude == "Claude used" and first.members[-1].value == 0.42
    assert first.value == pytest.approx((0.3 + 0.4 + 0.42) / 3)
    again = b.forecast(question())
    assert again.claude == "Claude skipped: already asked about this question" and len(requests()) == 1


def test_the_comment_keeps_the_reasoning_of_every_model_however_many_facts_there_are():
    facts = [Fact("A claim of some length. " * 8, "a quote " * 20, "2026-12-05", "https://a.org/x") for _ in range(24)]
    members = [Member(name, f"REASON-{name} " * 40, 0.4) for name in ("flash", "lite", "claude")]
    text = render_comment(question(), 0.4, members, Study(facts=facts), Settings())
    assert all(f"REASON-{member.model}" in text for member in members)
    assert "**Facts (each quote" in text and len(text) <= 9000
