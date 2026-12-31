import json
import math
from datetime import UTC, datetime, timedelta

import pytest

from forecast_bot import cli, exam, notes, numeric, replay
from forecast_bot.config import Settings
from forecast_bot.loop import FreeLoop
from forecast_bot.pipeline import Forecaster
from forecast_bot.platform import Platform
from forecast_bot.questions import parse_post
from forecast_bot.research import PAGE, Source

from .fakes import NOW, PLAN, FakeResearch, Response, ScriptedModel, Session, binary_raw, post, question, study_json
from .test_notes import keys  # noqa: F401  (fixture)
from .test_pipeline import Claude

OLD = Source(PAGE, "Radar", "https://a.org/x", "2026-12-01", "heavy rain is falling now")


def bot(claude=None, free=("Probability: 80%",), second=("Probability: 60%",)):
    settings = Settings(workers=1)
    answers = [answer for forecast in free for answer in (PLAN, study_json(forecast))]
    loop = FreeLoop(ScriptedModel("flash", answers), FakeResearch([OLD]), settings, lambda: NOW)
    return Forecaster(loop, ScriptedModel("lite", second), settings, claude, lambda: NOW, claude is not None), settings


def test_points_are_zero_for_a_uniform_guess_and_differences_match_the_tournament():
    yes, no = question(resolution="yes"), question(resolution="no")
    assert replay.points(yes, 0.5) == replay.points(no, 0.5) == pytest.approx(0)
    assert replay.points(yes, 0.9) - replay.points(yes, 0.6) == pytest.approx(100 * math.log(0.9 / 0.6))
    choice = question("multiple_choice", resolution="Green")
    assert replay.points(choice, dict.fromkeys(choice.options, 1 / 3)) == pytest.approx(0)
    closed = question("numeric", resolution="40", open_lower=False, open_upper=False)
    assert replay.points(closed, [i / 200 for i in range(201)]) == pytest.approx(0)
    q = question("numeric", resolution="40")
    flat = [0.05 + 0.9 * i / 200 for i in range(201)]  # Metaculus's own uniform guess on an open range
    assert replay.points(q, flat) == pytest.approx(0)
    for place in ("below_lower_bound", "above_upper_bound", "-3", "170"):
        assert replay.points(question("numeric", resolution=place), flat) == pytest.approx(0)
    sharp = numeric.from_percentiles({2.5: 35, 50: 40, 97.5: 45}, q)
    assert replay.points(q, sharp) > 50 > 0 > replay.points(question("numeric", resolution="90"), sharp)


def test_the_same_questions_come_in_the_same_mixed_order():
    many = [question(question_id=i, resolution="yes") for i in range(50)]
    many += [question(question_id=99, resolution="annulled"), question(question_id=98)]
    first, again = replay.pick(many, 10), replay.pick(list(reversed(many)), 10)
    assert first == again and [q.question_id for q in first] != sorted(q.question_id for q in first)
    rest = replay.pick(many, 100, skip=10)
    assert len(rest) == 40 and not {q.question_id for q in rest} & {q.question_id for q in first}


def test_a_replayed_question_is_scored_for_the_bot_for_its_free_part_and_for_every_model():
    claude = Claude("Reasoned.\nProbability: 90%")
    forecaster, settings = bot(claude)
    q = question(resolution="yes", crowd=(0.3, 0.7), title="Will it rain?")
    (row,) = replay.replay([q], forecaster, settings, lambda: NOW, 40)
    assert row["answer"] == pytest.approx((0.8 + 0.6 + 0.9) / 3, abs=1e-4)
    assert row["free_points"] == pytest.approx(100 * math.log(0.7 / 0.5))
    assert row["claude_points"] == pytest.approx(100 * math.log(0.9 / 0.5))
    assert row["crowd"] == 0.7 and row["crowd_points"] == pytest.approx(100 * math.log(0.7 / 0.5))
    assert [round(m["points"]) for m in row["members"]] == [47, 18, 59]
    assert row["sources"][0]["url"] == OLD.url and row["result"] == "yes" and row["claude"] == "Claude used"
    assert claude.calls[0]["question"] is None  # a closed question may be replayed by a later version of the bot
    assert q.open_time in forecaster.loop.research.calls[0]


def test_without_the_flag_a_replay_never_asks_claude():
    claude = Claude("Probability: 90%")
    forecaster, settings = bot(claude)
    forecaster.claude_in_replays = False
    (row,) = replay.replay([question(resolution="no")], forecaster, settings, lambda: NOW, 40)
    assert claude.calls == [] and row["claude_points"] is None and row["points"] == row["free_points"]


def test_a_replay_stops_in_time_and_one_failure_does_not_stop_the_rest(caplog):
    forecaster, settings = bot()
    ticks = iter([NOW, NOW, NOW, NOW + timedelta(minutes=41)])
    good = forecaster.forecast
    forecaster.forecast = lambda q, as_of: 1 / 0 if q.question_id == 1 else good(q, as_of)
    questions = [question(question_id=i, resolution="yes") for i in (1, 2, 3)]
    rows = replay.replay(questions, forecaster, settings, lambda: next(ticks), 40)
    assert [row["question"] for row in rows] == [2]


def test_the_summary_and_the_worst_misses():
    def row(points, crowd, claude=None, free=None):
        return {"points": points, "crowd_points": crowd, "claude_points": claude, "free_points": free}

    rows = [row(10, 30, 20, 0), row(-50, -60, -40, -60), row(-20, 60, None, -20), row(40, None, 40, 40)]
    lines = "\n".join(replay.summary(rows))
    assert "The bot: -5.0 points" in lines and "What Claude adds: +6.7 points" in lines and "over 3" in lines
    assert "against the crowd: -30.0 points" in lines
    assert replay.worst(rows, 2) == [rows[2], rows[0]]  # everybody missed the second one


def test_what_the_other_bots_said_is_read_for_closed_questions_only():
    said = {"recency_weighted": {"latest": {"forecast_values": [0.2, 0.8]}}, "unweighted": None}
    raw = binary_raw(aggregations=said, default_aggregation_method="recency_weighted")
    (plain,) = parse_post(post(question={**raw, "resolution": "yes"}), "https://m.org")
    still = {**raw, "scheduled_close_time": "2099-12-06T15:00:00Z"}
    (still_open,) = parse_post(post(question=still), "https://m.org", crowd=True)
    (closed,) = parse_post(post(question=raw), "https://m.org", crowd=True)
    (resolved,) = parse_post(post(question={**raw, "resolution": "yes"}), "https://m.org", crowd=True)
    assert plain.crowd is None and still_open.crowd is None and closed.crowd == resolved.crowd == (0.2, 0.8)
    session = Session(lambda m, u, kw: Response(body={"results": [post(question={**raw, "resolution": "yes"})]}))
    platform = Platform("t", session)
    assert platform.open_questions("cup")[0].crowd is None
    assert platform.resolved_questions("cup")[0].crowd == (0.2, 0.8)
    history = {"recency_weighted": {"history": [{"forecast_values": [0.5, 0.5]}, {"forecast_values": [0.1, 0.9]}]}}
    (old,) = parse_post(post(question=binary_raw(aggregations=history, resolution="no")), "https://m.org", crowd=True)
    assert old.crowd == (0.1, 0.9)


def test_the_crowd_as_a_forecast():
    assert replay.crowd_value(question(crowd=(0.0, 1.0))) == 0.999
    choice = question("multiple_choice", crowd=(0.5, 0.5, 0.0))
    assert replay.crowd_value(choice) == {"Red": 0.5, "Green": 0.5, "Blue": 0.001}
    assert replay.crowd_value(question("multiple_choice", crowd=(0.5, 0.5))) is None
    assert replay.crowd_value(question("numeric", crowd=(0.5, 0.5))) is None
    assert replay.crowd_value(question()) is None


def test_claudes_answers_are_kept_so_a_rerun_costs_nothing(tmp_path):
    inner = Claude("Probability: 70%")
    inner.effort, inner.guard = "medium", object()
    for _ in range(2):
        kept = replay.KeptClaude(inner, tmp_path / "claude.jsonl")
        assert kept.complete("the brief").text == "Probability: 70%" and kept.guard is inner.guard
    assert len(inner.calls) == 1
    inner.effort = "high"
    replay.KeptClaude(inner, tmp_path / "claude.jsonl").complete("the brief")
    assert len(inner.calls) == 2


def test_the_command_writes_only_sealed_scores(tmp_path, monkeypatch, capfd, keys):  # noqa: F811
    key, certificate = keys
    monkeypatch.setattr(notes, "CERTIFICATE", certificate)
    monkeypatch.setattr(notes.seal, "__defaults__", (certificate,))
    monkeypatch.setattr(notes.unseal, "__defaults__", (certificate,))
    asked = [question(question_id=i, resolution="yes", title=f"SECRET-TITLE-{i}") for i in range(4)]
    asked.append(question(question_id=9, resolution="yes", close_time=datetime(2026, 9, 1, tzinfo=UTC)))
    monkeypatch.setattr(Platform, "resolved_questions", lambda self, name: asked)
    forecaster, _ = bot()
    monkeypatch.setattr(cli, "build_forecaster", lambda settings, claude=None, cache_dir=None, steady=False: forecaster)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("WORKERS", "1")
    command = ["replay", "--rounds", "minibench-old", "--count", "2"]
    assert cli.main([*command, "--list"]) == 0
    assert cli.main(command) == 2  # without a place for the sealed notes nothing starts
    out = tmp_path / "scores.sealed"
    monkeypatch.setattr(exam, "has_news", lambda session: False)  # without headlines the scores would mean little
    assert cli.main([*command, "--notes", str(out)]) == 3 and not out.exists()
    monkeypatch.setattr(exam, "has_news", lambda session: True)
    assert cli.main([*command, "--notes", str(out)]) == 0
    said = "".join(capfd.readouterr())
    assert (
        "minibench-old: 2 questions, 0 with what others said" in said
        and "the scores are in the encrypted notes" in said
    )
    assert "SECRET" not in said and "points" not in said and "0.7" not in said
    assert b"SECRET" not in out.read_bytes()
    assert cli.main(["notes", str(out), "--key", str(key), "--worst", "1"]) == 0
    shown = capfd.readouterr().out
    assert "Claude's meter: not read" in shown
    assert "The bot: +33.6 points" in shown and shown.count("WHAT HAPPENED: yes") == 1 and "Radar" in shown
    assert json.dumps(0.7) in shown
