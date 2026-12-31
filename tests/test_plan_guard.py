"""Attempts to get the plan guard to allow a call that it should not."""

import json
import multiprocessing
import os
import threading
import time
from dataclasses import dataclass, replace
from datetime import timedelta

import pytest

from forecast_bot import plan_guard
from forecast_bot.plan_guard import CEILINGS, ClaudeSkipped, Limits, Memory, PlanGuard, Reading, StateError

from .fakes import NOW

HOUR, DAY, WEEK, SECOND = timedelta(hours=1), timedelta(days=1), timedelta(days=7), timedelta(seconds=1)


@dataclass
class Answer:
    reading: Reading | None = None


def guard(tmp_path, limits=None, has_token=True, ready=True):
    return PlanGuard(tmp_path / "claude.json", limits or Limits(), has_token, ready)


def remember(tmp_path, **memory):
    Memory(**memory).save(tmp_path / "claude.json", NOW)


# --- settings


def limits(**env):
    return Limits.from_env({f"CLAUDE_{name.upper()}": value for name, value in env.items()})


def test_the_defaults_and_the_ceilings_are_the_agreed_ones():
    assert Limits.from_env({}) == Limits(level=1, week_stop=0.50, session_stop=0.40, daily_calls=30, weekly_calls=90)
    assert CEILINGS == Limits(level=1, week_stop=0.60, session_stop=0.50, daily_calls=40, weekly_calls=120)


@pytest.mark.parametrize("raw", ["", "   ", "abc", "-0.3", "-50", "nan", "inf", "0.5.1", "1e", "None"])
def test_an_unreadable_negative_or_missing_value_means_the_default(raw):
    read = limits(week_stop=raw, session_stop=raw, daily_calls=raw, weekly_calls=raw)
    assert read == Limits()


@pytest.mark.parametrize(
    ("raw", "week"),
    [("50", 0.5), ("0.50", 0.5), ("50%", 0.5), (" 45 ", 0.45), ("0,30", 0.3), ("0.6", 0.6), ("0.61", 0.6), ("99", 0.6),
     ("5000", 0.6), ("1e9", 0.6), ("1", 0.01), ("0.5%", 0.005), ("0", 0.0)],
)  # fmt: skip
def test_shares_are_read_as_fractions_or_percentages_and_never_pass_the_ceiling(raw, week):
    assert limits(week_stop=raw).week_stop == pytest.approx(week)
    assert limits(session_stop=raw).session_stop == pytest.approx(min(week, 0.5))


@pytest.mark.parametrize(("raw", "daily"), [("40", 40), ("41", 40), ("1000000", 40), ("7", 7), ("7.9", 7), ("0", 0)])
def test_counts_never_pass_the_ceiling(raw, daily):
    assert limits(daily_calls=raw).daily_calls == daily
    assert limits(weekly_calls=raw).weekly_calls == min(int(float(raw)), 120)


@pytest.mark.parametrize(
    ("raw", "level"), [("", 1), ("1", 1), ("2", 1), ("0", 0), ("0.9", 0), ("off", 0), ("O", 0), ("-1", 0)]
)
def test_the_exam_switch_is_off_for_anything_that_is_not_plainly_on(raw, level):
    assert limits(level=raw).level == level


def test_no_setting_whatever_it_says_is_looser_than_the_ceilings():
    odd = [
        "",
        "x",
        "-1",
        "0",
        "0.1",
        "1",
        "1.5",
        "2",
        "33",
        "60",
        "61",
        "100",
        "101%",
        "1e300",
        "٣",
        "½",
        "0x50",
        "+99",
    ]
    for raw in odd:
        read = limits(level=raw, week_stop=raw, session_stop=raw, daily_calls=raw, weekly_calls=raw)
        for name in ("level", "week_stop", "session_stop", "daily_calls", "weekly_calls"):
            assert 0 <= getattr(read, name) <= getattr(CEILINGS, name), (raw, name)


# --- allow


def test_a_fresh_guard_says_yes(tmp_path):
    assert guard(tmp_path).allow(NOW) == (True, "")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"limits": Limits(level=0)}, "CLAUDE_LEVEL"),
        ({"limits": Limits(week_stop=0.0)}, "stop is set to 0"),
        ({"limits": Limits(session_stop=0.0)}, "stop is set to 0"),
        ({"limits": Limits(daily_calls=0)}, "24 hours"),
        ({"limits": Limits(weekly_calls=0)}, "7 days"),
        ({"has_token": False}, "no Claude token"),
        ({"ready": False}, "not restored"),
    ],
)
def test_each_reason_to_say_no(tmp_path, change, reason):
    verdict = guard(tmp_path, **change).allow(NOW)
    assert not verdict.ok and reason in verdict.reason


@pytest.mark.parametrize(
    "content",
    ["", "{", "null", "[]", "{}", '{"calls": []}', '{"calls": 5, "paused_until": null, "off": "", "open_since": null}',
     '{"calls": [{"at": "yesterday", "question": 1}], "paused_until": null, "off": "", "open_since": null}',
     '{"calls": [{"at": "2026-12-06T12:00:00", "question": 1}], "paused_until": null, "off": "", "open_since": null}',
     '{"calls": [], "paused_until": 5, "off": "", "open_since": null}',
     '{"calls": [], "paused_until": null, "off": "something else", "open_since": null}',
     '{"calls": [], "paused_until": null, "off": null, "open_since": null}'],
)  # fmt: skip
def test_a_damaged_record_means_no(tmp_path, content):
    (tmp_path / "claude.json").write_text(content)
    g = guard(tmp_path)
    assert "can't be read" in g.allow(NOW).reason
    with pytest.raises(StateError):
        g.reserve(NOW)
    with pytest.raises(StateError):
        g.begin_run(NOW)
    assert (tmp_path / "claude.json").read_text() == content  # it is left for the owner to look at


def test_a_record_that_is_a_folder_or_can_not_be_written_means_no(tmp_path, monkeypatch):
    (tmp_path / "claude.json").mkdir()
    assert not guard(tmp_path).allow(NOW).ok
    asked = []
    other = PlanGuard(tmp_path / "other.json", Limits(), True, True)

    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(plan_guard, "write_atomically", full_disk)
    with pytest.raises(StateError):
        other.call(lambda: NOW, 1, lambda: asked.append(1))
    assert asked == []  # what can't be written down is not asked


# --- counting


@pytest.mark.parametrize(("span", "field"), [(DAY, "daily_calls"), (WEEK, "weekly_calls")])
def test_the_windows_roll_and_a_call_exactly_as_old_as_the_window_still_counts(tmp_path, span, field):
    remember(tmp_path, calls=[(NOW - span, 1), (NOW - HOUR, 2)])
    g = guard(tmp_path, replace(Limits(), **{field: 2}))
    assert g.allow(NOW - SECOND).ok is False
    assert g.allow(NOW).ok is False
    assert g.allow(NOW + SECOND).ok is True


def test_the_counts_stop_exactly_at_the_limit(tmp_path):
    g = guard(tmp_path)
    for i in range(30):
        moment = NOW + i * timedelta(minutes=10)
        assert g.allow(moment).ok, i
        g.reserve(moment, i)
    assert "24 hours" in g.allow(NOW + 5 * HOUR).reason


def test_no_week_can_hold_more_than_the_weekly_count_even_at_a_steady_daily_pace(tmp_path):
    g = guard(tmp_path)
    made = []
    moment = NOW
    while moment < NOW + 3 * WEEK:
        if g.allow(moment).ok:
            g.reserve(moment)
            made.append(moment)
        moment += timedelta(minutes=30)
    for at in made:
        assert sum(1 for other in made if at <= other <= at + DAY) <= 30
        assert sum(1 for other in made if at <= other <= at + WEEK) <= 90
    assert len(made) > 200


def test_calls_dated_in_the_future_count_too(tmp_path):
    remember(tmp_path, calls=[(NOW + 5 * HOUR, 1)])
    assert not guard(tmp_path, Limits(daily_calls=1)).allow(NOW).ok


def test_a_question_is_asked_about_once_even_after_a_restart(tmp_path):
    guard(tmp_path).call(lambda: NOW, 7, Answer)
    later = guard(tmp_path)
    assert "already asked" in later.allow(NOW + 8 * DAY, 7).reason
    assert later.allow(NOW + 8 * DAY, 8).ok


# --- the meter


@pytest.mark.parametrize(("share", "paused"), [(0.4999, False), (0.5, True), (0.5001, True), (1.0, True), (1.4, True)])
def test_the_weekly_stop_pauses_until_the_weekly_reset(tmp_path, share, paused):
    g = guard(tmp_path)
    reset = NOW + 3 * DAY
    g.settle(Reading(week=share, week_reset=reset, session=0.1), NOW)
    assert g.allow(NOW + SECOND).ok is not paused
    if paused:
        assert "paused until 2026-12-09" in g.allow(reset - SECOND).reason
        assert g.allow(reset).ok


@pytest.mark.parametrize(("share", "paused"), [(0.3999, False), (0.4, True), (0.4001, True), (1.0, True)])
def test_the_five_hour_stop_pauses_until_that_reset(tmp_path, share, paused):
    g = guard(tmp_path)
    reset = NOW + 2 * HOUR
    g.settle(Reading(week=0.1, session=share, session_reset=reset), NOW)
    assert g.allow(reset - SECOND).ok is not paused
    assert g.allow(reset).ok


@pytest.mark.parametrize("reset", [None, NOW - SECOND, NOW, NOW - 40 * DAY, NOW + 9 * DAY, NOW + 5000 * DAY])
def test_a_missing_past_or_absurd_reset_time_means_a_fixed_pause(tmp_path, reset):
    g = guard(tmp_path)
    g.settle(Reading(week=0.7, week_reset=reset), NOW)
    assert not g.allow(NOW + DAY - SECOND).ok and g.allow(NOW + DAY).ok


def test_an_unknown_five_hour_reset_means_five_hours(tmp_path):
    g = guard(tmp_path)
    g.settle(Reading(week=0.1, session=0.9, session_reset=NOW - HOUR), NOW)
    assert not g.allow(NOW + 5 * HOUR - SECOND).ok and g.allow(NOW + 5 * HOUR).ok


@pytest.mark.parametrize(("limit", "pause"), [("week", 3 * DAY), ("session", 2 * HOUR), ("unknown", DAY)])
def test_a_refusal_pauses_even_when_the_meter_looks_low(tmp_path, limit, pause):
    g = guard(tmp_path)
    g.settle(Reading(0.1, NOW + 3 * DAY, 0.1, NOW + 2 * HOUR, refused=limit), NOW)
    assert not g.allow(NOW + pause - SECOND).ok and g.allow(NOW + pause).ok


def test_a_later_low_reading_never_shortens_a_pause(tmp_path):
    g = guard(tmp_path)
    g.settle(Reading(week=0.55, week_reset=NOW + 3 * DAY), NOW)
    g.settle(Reading(week=0.1, session=0.45, session_reset=NOW + HOUR), NOW)
    g.settle(Reading(week=0.1, session=0.1), NOW)
    assert not g.allow(NOW + 3 * DAY - SECOND).ok


def test_paid_credits_switch_claude_off_until_the_owner_deletes_the_file(tmp_path):
    g = guard(tmp_path)
    g.settle(Reading(week=0.1, credits=True), NOW)
    assert "for good" in g.allow(NOW + 400 * DAY).reason
    g.settle(Reading(week=0.0, session=0.0), NOW + WEEK)
    assert not guard(tmp_path).allow(NOW + 400 * DAY).ok
    (tmp_path / "claude.json").unlink()
    assert g.allow(NOW).ok


@pytest.mark.parametrize("reading", [None, Reading(session=0.1)])
def test_a_missing_meter_changes_nothing_but_leaves_a_note(tmp_path, reading):
    g = guard(tmp_path)
    g.reserve(NOW, 1)
    before = (tmp_path / "claude.json").read_text()
    g.settle(reading, NOW)
    assert (tmp_path / "claude.json").read_text() == before
    assert g.allow(NOW).ok and any("not readable" in note for note in g.notes)


def test_the_public_file_holds_times_and_ids_and_nothing_from_the_meter(tmp_path):
    g = guard(tmp_path)
    g.call(lambda: NOW, 41, lambda: Answer(Reading(0.5123, NOW + DAY, 0.4321, NOW + HOUR, "week")))
    text = (tmp_path / "claude.json").read_text()
    assert set(json.loads(text)) == {"calls", "paused_until", "off", "open_since"}
    assert "5123" not in text and "4321" not in text and "51" not in text


# --- crashes, threads and lost runs


def test_a_call_that_blows_up_is_still_counted(tmp_path):
    g = guard(tmp_path, Limits(daily_calls=1))

    def crash():
        raise RuntimeError("no network")

    with pytest.raises(RuntimeError):
        g.call(lambda: NOW, 1, crash)
    assert "24 hours" in guard(tmp_path, Limits(daily_calls=1)).allow(NOW + HOUR).reason


def _die_during_the_call(path):
    PlanGuard(path, Limits(), True, True).call(lambda: NOW, 5, lambda: os._exit(9))


def test_a_process_that_dies_between_reserve_and_settle_leaves_the_call_on_disk(tmp_path):
    process = multiprocessing.get_context("fork").Process(target=_die_during_the_call, args=(tmp_path / "claude.json",))
    process.start()
    process.join()
    assert process.exitcode == 9
    assert Memory.load(tmp_path / "claude.json").calls == [(NOW, 5)]


def test_threads_take_turns_and_can_not_pass_the_limit_together(tmp_path):
    g = guard(tmp_path, Limits(daily_calls=3))
    running, most, asked, skipped = [0], [0], [], []

    def ask():
        running[0] += 1
        most[0] = max(most[0], running[0])
        time.sleep(0.01)
        running[0] -= 1
        return Answer(Reading(week=0.1, session=0.1))

    def one(number):
        try:
            g.call(lambda: NOW, number, ask)
            asked.append(number)
        except ClaudeSkipped:
            skipped.append(number)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most[0] == 1 and len(asked) == 3 and len(skipped) == 9


def test_the_most_it_can_overshoot_a_stop_is_one_call(tmp_path):
    g = guard(tmp_path)
    asked = []

    def ask():
        asked.append(1)
        return Answer(Reading(week=0.75, week_reset=NOW + 2 * DAY))

    def one(number):
        try:
            g.call(lambda: NOW, number, ask)
        except ClaudeSkipped:
            pass

    threads = [threading.Thread(target=one, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(asked) == 1


def test_a_run_that_never_saved_its_calls_is_assumed_to_have_used_the_whole_day(tmp_path):
    remember(tmp_path, calls=[(NOW - 2 * HOUR, 1)], open_since=NOW - HOUR)
    g = guard(tmp_path)
    g.begin_run(NOW)
    assert "24 hours" in g.allow(NOW + DAY).reason
    assert g.allow(NOW + DAY + SECOND).ok
    memory = Memory.load(tmp_path / "claude.json")
    assert memory.count(NOW, WEEK) == 31 and memory.open_since == NOW


def test_a_run_that_saved_properly_costs_nothing_extra(tmp_path):
    g = guard(tmp_path)
    g.begin_run(NOW)
    g.reserve(NOW, 1)
    g.end_run(NOW + HOUR)
    g.begin_run(NOW + 2 * HOUR)
    assert Memory.load(tmp_path / "claude.json").count(NOW + 2 * HOUR, DAY) == 1


def test_old_calls_are_forgotten_only_after_a_month(tmp_path):
    remember(tmp_path, calls=[(NOW - 31 * DAY, 1), (NOW - 20 * DAY, 2)])
    assert [number for _, number in Memory.load(tmp_path / "claude.json").calls] == [2]
