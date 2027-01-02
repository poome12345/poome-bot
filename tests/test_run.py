from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from forecast_bot import cli, harness, notes, run
from forecast_bot.config import Settings
from forecast_bot.due import Posted
from forecast_bot.pipeline import Forecast, ForecastError, Member
from forecast_bot.research import MARKET, PAGE, Source

from .fakes import NOW, question


class FakePlatform:
    def __init__(self, refuse_forecast=(), refuse_comment=(), hide_rules=()):
        self.posted = []
        self.refuse_forecast, self.refuse_comment = set(refuse_forecast), set(refuse_comment)
        self.hide_rules = set(hide_rules)

    def with_rules(self, q):
        if q.question_id in self.hide_rules:
            raise RuntimeError("the answer repeats 0.3123")
        return replace(q, resolution_criteria="It rains.")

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


def test_a_closed_question_is_asked_as_the_live_bot_would_have_met_it():
    old = question(
        close_time=NOW - timedelta(days=2),
        resolve_time=NOW + timedelta(days=9),
        crowd=(0.2, 0.8),
        already_forecast=True,
    )
    new = run.as_new(old, NOW)
    assert (new.open_time, new.close_time) == (NOW, NOW + timedelta(hours=3)) and new.resolve_time == old.resolve_time
    assert new.crowd is None and not new.already_forecast  # what the others said must not get near a forecast


def test_one_failure_does_not_stop_the_rest_and_nothing_shows_the_forecast(play, caplog):
    questions = [closing(i, i) for i in (1, 2, 3, 4, 5)]
    outcomes, platform, _, posted, summary = play(
        questions, FakePlatform(refuse_forecast={3}, refuse_comment={4}), FakeForecaster(fail_on={1}, nothing_on={2})
    )
    assert [o.ok for o in outcomes] == [False, False, False, False, True]
    assert [p[:2] for p in platform.posted] == [("forecast", 4), ("forecast", 5), ("comment", 5)]
    assert posted.ids == {4, 5}  # a forecast whose comment failed is still made and is never repeated
    assert "0.31" not in summary + caplog.text and "31.2" not in summary + caplog.text


def test_a_question_waits_for_its_rules_as_long_as_there_is_time(play, caplog):
    """A forecast from the title alone is a guess, and a posted forecast is never repeated."""
    outcomes, platform, forecaster, posted, _ = play([closing(1, 0.8), closing(2, 3)], FakePlatform(hide_rules={1, 2}))
    assert forecaster.seen == [1] and posted.ids == {1}  # the first one closes before the next run
    assert [o.ok for o in outcomes] == [True, False] and "waits for the next run: its rules" in outcomes[1].status
    assert "without its rules" in caplog.text and "0.31" not in caplog.text


def test_the_model_gets_the_rules_and_the_report_counts_them(play):
    class Reads(FakeForecaster):
        def forecast(self, q, as_of=None):
            assert q.resolution_criteria == "It rains."
            return super().forecast(q, as_of)

    outcomes, *_ = play([closing(1, 5)], forecaster=Reads())
    assert outcomes[0].ok and run.rules_read(outcomes) == "Questions with their rules: 1 of 1."


def test_a_forecast_that_can_not_be_noted_is_still_posted_with_its_comment(play, monkeypatch):
    monkeypatch.setattr(Posted, "add", lambda self, number: 1 / 0)
    outcomes, platform, _, _, _ = play([closing(1, 5), closing(2, 6)])
    assert all(o.ok for o in outcomes) and len(platform.posted) == 4


def test_the_round_stops_starting_questions_when_its_time_is_up(play):
    times = iter([NOW, NOW, NOW + timedelta(minutes=40), NOW + timedelta(minutes=41)])
    outcomes, _, forecaster, _, _ = play([closing(1, 5), closing(2, 6), closing(3, 7)], clock=lambda: next(times))
    assert forecaster.seen == [1]
    assert [o.ok for o in outcomes] == [True, True, True] and "next run" in outcomes[2].status


def test_a_fresh_round_searches_like_the_live_bot_but_never_sees_a_price_or_uses_up_credits(monkeypatch, tmp_path):
    due = NOW + timedelta(days=6)
    today = [question(question_id=n, close_time=due, resolve_time=due, crowd=(0.2, 0.8)) for n in (1, 2)]
    price, page = Source(MARKET, "Manifold: Rain?", "", "", "Yes 80%"), Source(PAGE, "Radar", "https://a.org/", "", "x")
    quoted = Source(PAGE, "News", "https://b.org/", "", "Traders on Kalshi say 80%.")
    sealed, used = [], []

    class Bot(FakeForecaster):
        def __init__(self):
            super().__init__()
            research = SimpleNamespace(first=lambda *asked: [price, page, quoted], report=lambda: ["Sources: 3."])
            self.loop = SimpleNamespace(research=research, pool=None)

        def forecast(self, q, as_of=None):
            assert as_of is None and q.crowd is None and q.close_time == NOW + timedelta(hours=3) < q.resolve_time
            assert self.loop.research.first(q, None, NOW) == [page]
            return super().forecast(q, as_of)

    def build(settings, claude):
        used.append(settings.asknews_client_id)
        return Bot()

    monkeypatch.setattr("forecast_bot.kalshi.fresh", lambda session, moment, count: today[:count])
    monkeypatch.setattr("forecast_bot.platform.Platform", lambda token: FakePlatform())
    monkeypatch.setattr(cli, "build_forecaster", build)
    monkeypatch.setattr(cli, "now", lambda: NOW)
    monkeypatch.setattr("forecast_bot.notes.seal", lambda rows, path: sealed.extend(rows))
    keys = {"METACULUS_TOKEN": "t", "GEMINI_API_KEY": "k", "ASKNEWS_CLIENT_ID": "a", "ASKNEWS_SECRET": "b"}
    for name, value in (*keys.items(), ("STATE_DIR", str(tmp_path)), ("TOURNAMENTS", "fresh")):
        monkeypatch.setenv(name, value)
    assert cli.main(["run", "--dry-run", "--sample", "2", "--notes", "x.sealed"]) == 0 and used == [""]
    assert [row["exact"]["crowd"] for row in sealed[1:]] == [[0.2, 0.8]] * 2


def test_a_rehearsal_keeps_the_real_dates_and_what_the_others_said(monkeypatch, tmp_path):
    """Its notes must open at once, because the questions are closed, and hold all that points need later."""
    closed = [question(question_id=n, close_time=NOW - timedelta(days=2), crowd=(0.2, 0.8)) for n in (1, 2)]
    asked, sealed = [], []

    class Closed(FakePlatform):
        def recent_questions(self, name, count, skip=0):
            asked.append((name, count, skip))
            return closed

    class Bot(FakeForecaster):
        loop = type("Loop", (), {"research": None, "pool": None})()

        def forecast(self, q, as_of=None):
            assert q.close_time == NOW + timedelta(hours=3) and q.crowd is None
            return super().forecast(q, as_of)

    monkeypatch.setattr("forecast_bot.platform.Platform", lambda token: Closed())
    monkeypatch.setattr(cli, "build_forecaster", lambda settings, claude: Bot())
    monkeypatch.setattr(cli, "now", lambda: NOW)
    monkeypatch.setattr("forecast_bot.notes.seal", lambda rows, path: sealed.extend(rows))
    for name, value in (("METACULUS_TOKEN", "t"), ("GEMINI_API_KEY", "k"), ("STATE_DIR", str(tmp_path))):
        monkeypatch.setenv(name, value)
    command = ["--tournament", "minibench", "run", "--dry-run", "--sample", "2", "--skip", "20", "--notes", "x.sealed"]
    assert cli.main(command) == 0 and asked == [("minibench", 2, 20)]
    rows = sealed[1:]
    assert len(notes.closed_only(rows, NOW)) == 2 and [row["crowd"] for row in rows] == [0.8, 0.8]
    assert rows[0]["exact"]["answer"] == 0.3123 and rows[0]["exact"]["crowd"] == [0.2, 0.8]


@pytest.mark.parametrize(("status", "signed"), [(harness.PLANNED, "trial-2-2-unclear"), (harness.UPGRADE, None)])
def test_a_run_signs_what_the_planned_upgrade_did_in_all_its_trials(tmp_path, monkeypatch, caplog, status, signed):
    pair = {"old": {"points": 1.0, "expected": 2.0}, "new": {"points": 3.0, "expected": 4.0}}
    rows = [{"question": n, "trial": pair | {"question": n}} for n in (1, 2)] + [{"question": 3}]
    monkeypatch.setattr(
        harness, "versions", lambda: [{"version": 1, "status": "kept"}, {"version": 2, "status": status}]
    )
    args = SimpleNamespace(trials=tmp_path / "trials.jsonl", notes=tmp_path / "x.sealed")
    with caplog.at_level("INFO"):
        said = cli._tried(args, rows)
    receipt = tmp_path / "x.receipt"
    assert (receipt.read_text().strip() if receipt.exists() else None) == signed
    assert bool(said) == bool(signed) == args.trials.exists()
    assert ("the trial of version 2: unclear on 2 questions so far" in caplog.text) == bool(signed)
    assert cli._tried(SimpleNamespace(trials=None, notes=args.notes), rows) == []


def test_a_rehearsal_with_a_planned_team_ends_in_a_receipt(tmp_path, monkeypatch):
    """From the command to the name of the notes: nothing is posted, and the trial counts only the planned team."""
    asked = [question(question_id=n, post_id=n, crowd=(0.2, 0.8), resolution=None) for n in (1, 2, 3)]
    team = [Member("team:a", "x", 0.8), Member("team:b", "x", 0.7)]
    bench = SimpleNamespace(answers=lambda forecaster, q, forecast: team if q.question_id < 3 else [])

    class Bot(FakeForecaster):
        loop = type("Loop", (), {"research": None, "pool": None})()

    monkeypatch.setattr("forecast_bot.platform.Platform", lambda token: FakePlatform())
    monkeypatch.setattr(cli, "_open_today", lambda args: asked)
    monkeypatch.setattr(cli, "build_forecaster", lambda settings, claude: Bot())
    monkeypatch.setattr("forecast_bot.replay.Blindfold", lambda research: research)
    monkeypatch.setattr("forecast_bot.bench.Bench.build", lambda *parts: bench)
    monkeypatch.setattr(harness, "versions", lambda: [{"version": 9, "status": harness.PLANNED}])
    sealed = []
    monkeypatch.setattr("forecast_bot.notes.seal", lambda rows, path: sealed.extend(rows))
    for name, value in (("METACULUS_TOKEN", "t"), ("GEMINI_API_KEY", "k"), ("STATE_DIR", str(tmp_path))):
        monkeypatch.setenv(name, value)
    options = ["--bench", "team:a+b", "--trials", str(tmp_path / "t.jsonl"), "--notes", str(tmp_path / "x.sealed")]
    assert cli.main(["--tournament", "fresh", "run", "--dry-run", "--sample", "3", *options]) == 0
    assert (tmp_path / "x.receipt").read_text() == "trial-9-2-unclear\n"
    rows = sorted(sealed[1:], key=lambda row: row["question"])
    assert [("trial" in row, len(row.get("bench", []))) for row in rows] == [(True, 2), (True, 2), (False, 0)]
    assert rows[0]["trial"]["new"]["expected"] > rows[0]["trial"]["old"]["expected"]  # 75% is nearer to 80%
