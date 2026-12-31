import json
import subprocess
import sys
from datetime import timedelta

import pytest

from forecast_bot.config import Settings
from forecast_bot.due import Posted, due_questions, tournaments, write_atomically

from .fakes import NOW, question


class FakePlatform:
    def __init__(self, by_tournament=None, seasons=()):
        self.by_tournament = by_tournament or {}
        self.seasons = seasons

    def open_questions(self, tournament):
        value = self.by_tournament[tournament]
        if isinstance(value, Exception):
            raise value
        return value

    def active_bot_tournaments(self, now):
        if isinstance(self.seasons, Exception):
            raise self.seasons
        return list(self.seasons)


def closing(qid, hours, **kw):
    return question(question_id=qid, post_id=qid, close_time=NOW + timedelta(hours=hours), **kw)


SETTINGS = Settings(tournaments=("season", "minibench"))


def test_due_questions_skip_done_and_closing_ones_and_sort_by_close():
    platform = FakePlatform(
        {
            "season": [closing(1, 5), closing(2, 1), closing(3, 2, already_forecast=True)],
            "minibench": [closing(4, 0.05)],
        }
    )
    due, failures = due_questions(platform, SETTINGS, NOW)
    assert [q.question_id for q in due] == [2, 1] and failures == 0


def test_a_question_is_due_once_even_if_metaculus_forgets_our_forecast(tmp_path):
    posted = Posted(tmp_path / "state" / "posted.json")
    posted.add(1)
    again = Posted(tmp_path / "state" / "posted.json")
    due, _ = due_questions(
        FakePlatform({"season": [closing(1, 5), closing(2, 6)], "minibench": []}), SETTINGS, NOW, again
    )
    assert [q.question_id for q in due] == [2]


def test_a_damaged_list_of_posted_forecasts_does_not_stop_the_bot(tmp_path):
    path = tmp_path / "posted.json"
    path.write_text("{broken")
    assert Posted(path).ids == set()


def test_unopened_and_resolved_members_of_a_group_are_left_out():
    listed = [closing(1, 5, open_time=NOW + timedelta(hours=1)), closing(2, 5, resolution="yes"), closing(3, 5)]
    due, _ = due_questions(FakePlatform({"season": listed, "minibench": []}), SETTINGS, NOW)
    assert [q.question_id for q in due] == [3]


def test_every_run_says_how_many_questions_are_open_and_whether_their_rules_came(caplog):
    """A green run with nothing to do looks the same as a bot that reads the wrong list, or lists without rules."""
    caplog.set_level("INFO", logger="forecast_bot")
    listed = [closing(1, 5, resolution_criteria="It rains."), closing(2, 6, already_forecast=True)]
    due_questions(FakePlatform({"season": listed, "minibench": []}), SETTINGS, NOW)
    assert "season: 2 open, 1 with their rules" in caplog.text and "minibench: 0 open" in caplog.text


def test_one_unreadable_tournament_is_counted_and_the_others_still_work():
    due, failures = due_questions(
        FakePlatform({"season": RuntimeError("503"), "minibench": [closing(1, 2)]}), SETTINGS, NOW
    )
    assert [q.question_id for q in due] == [1] and failures == 1


def test_live_means_minibench_and_the_open_seasons():
    live = Settings(tournaments=("live",))
    assert tournaments(FakePlatform(seasons=["spring-2027"]), live, NOW) == ["minibench", "spring-2027"]
    assert tournaments(FakePlatform(seasons=RuntimeError("503")), live, NOW) == ["minibench"]
    assert tournaments(FakePlatform(seasons=["spring-2027"]), Settings(), NOW) == ["bot-testing-area"]


def test_a_failed_write_leaves_the_old_file(tmp_path):
    path = tmp_path / "x.json"
    write_atomically(path, {"a": 1})
    with pytest.raises(TypeError):
        write_atomically(path, {"a": object()})
    assert json.loads(path.read_text()) == {"a": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_the_due_check_needs_nothing_heavy():
    code = (
        "import sys\n"
        "for name in ('numpy', 'scipy', 'asknews_sdk'): sys.modules[name] = None\n"
        "import forecast_bot.due, forecast_bot.platform\n"
        "from forecast_bot.cli import main\n"
        "raise SystemExit(main(['due']))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert done.returncode == 1 and "METACULUS_TOKEN is not set" in done.stderr and done.stdout == ""
