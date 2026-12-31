"""The plan test: ten real calls to Claude, to measure what the bot's questions cost on the owner's plan.

This is the only place that prints the meter. It is run by hand, never by the bot itself.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from forecast_bot import brief
from forecast_bot.claude_plan import ClaudePlan
from forecast_bot.facts import Fact
from forecast_bot.logs import describe
from forecast_bot.plan_guard import ClaudeSkipped
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, NUMERIC, Question
from forecast_bot.research import HEADLINE, MARKET, NAMED, Source

HALF_COUNT_ENDS = datetime(2027, 1, 4, tzinfo=UTC)  # January 3, 4 p.m. Pacific; until then usage counts half
MOST_POINTS = 2.5  # of the week, for ten calls


def run(claude: ClaudePlan, clock: Callable[[], datetime], calls: int, say: Callable[[str], None] = print) -> int:
    """Ask, print the meter after each call, then the verdict. Returns 0 only if the test passed."""
    started, week = clock(), []
    say(f"Plan test: {calls} calls with sample questions. Please don't use Claude until it ends.")
    for number in range(1, calls + 1):
        claude.guard.last_reading = None
        try:
            claude.complete(sample(number, clock()))
            result = "answered"
        except ClaudeSkipped as reason:
            say(f"Call {number}: the guard said no ({reason}). The test stops here.")
            break
        except Exception as error:
            result = f"failed ({describe(error)})"
        reading = claude.guard.last_reading
        shown = "the meter could not be read"
        if reading and reading.week is not None:
            week.append(round(100 * reading.week, 4))
            session = "unknown" if reading.session is None else f"{100 * reading.session:g}%"
            shown = f"week {week[-1]:g}%, five hours {session}"
        say(f"Call {number}: {result}; {shown}")
    passed, lines = verdict(week, started)
    for line in lines:
        say(line)
    return 0 if passed else 1


def verdict(week: list[float], started: datetime) -> tuple[bool, list[str]]:
    """What ten calls cost, from the weekly meter (in points) after each call. The first reading is the baseline."""
    if len(week) < 2:
        return False, ["Not enough readings, so the test says nothing about the cost."]
    if week[-1] < week[0]:
        return False, ["The weekly meter went down, so the week started again during the test. Please run it again."]
    step = next((s for s in (1.0, 0.1) if all(math.isclose(p / s, round(p / s), abs_tol=1e-6) for p in week)), 0.0)
    change, counted = week[-1] - week[0], len(week) - 1
    double = 2 if started < HALF_COUNT_ENDS else 1
    low, high = (max(0.0, points) * 10 / counted * double for points in (change - step, change + step))
    lines = [f"The weekly meter rose {change:g} points over {counted} calls after the first."]
    if double == 2:
        lines.append("Usage counts half until January 3, 2027, 4 p.m. Pacific, so the result below is doubled.")
    if step:
        steps = "whole points" if step == 1 else f"steps of {step:g} points"
        lines.append(f"The meter only moves in {steps}, so the answer is a range and not one number.")
        lines.append(
            f"Ten calls cost between {low:.2g} and {high:.2g} points of the week. The limit is {MOST_POINTS:g}."
        )
    else:
        lines.append(f"Ten calls cost about {high:.2g} points of the week. The limit is {MOST_POINTS:g}.")
    if high <= MOST_POINTS:
        return True, [*lines, "PASSED: the whole range is within the limit."]
    if low > MOST_POINTS:
        return False, [*lines, "FAILED: too expensive. Set CLAUDE_LEVEL to 0, or lower CLAUDE_WEEKLY_CALLS."]
    return False, [*lines, "NOT CLEAR: the limit lies inside the range. Run it again with more calls (--calls 20)."]


# --- sample questions, as long as a real brief can get ------------------------------------------------------------

_THINGS = ("crude oil exports", "container traffic", "passenger numbers", "electricity demand", "housing starts")
_PLACES = ("Rotterdam", "Santos", "Busan", "Vancouver", "Durban", "Chennai", "Gdansk")


def sample(number: int, now: datetime) -> str:
    """A made-up question with made-up facts. Each number gives a different one, as in real life."""
    pick = random.Random(number)
    thing, place = _THINGS[number % len(_THINGS)], _PLACES[number % len(_PLACES)]
    level = pick.randrange(200, 900)
    kind = (BINARY, NUMERIC, MULTIPLE_CHOICE)[number % 3]
    title = f"What will the port authority of {place} report for {thing} in the next monthly release?"
    if kind == BINARY:
        title = f"Will {thing} reported by the port authority of {place} be higher than {level} in the next release?"
    question = Question(
        post_id=0,
        question_id=0,
        type=kind,
        title=title,
        url="",
        description=f"The authority of {place} has published {thing} every month since 2009. " * 6,
        resolution_criteria="\n".join(
            f"{i}. The figure is the one in table {pick.randrange(1, 40)} of the first release, before any revision, "
            f"rounded to the nearest whole unit; a release later than day {pick.randrange(10, 28)} still counts."
            for i in range(1, 24)
        ),
        fine_print="If the release is delayed beyond the close, the last published figure is used instead. " * 24,
        unit="thousand units",
        options=("Lower than last month", "About the same", "Higher than last month")
        if kind == MULTIPLE_CHOICE
        else (),
        lower=0.0 if kind == NUMERIC else None,
        upper=1000.0 if kind == NUMERIC else None,
        open_upper=True,
        close_time=now + timedelta(hours=3),
    )

    def day() -> str:
        return f"{now - timedelta(days=pick.randrange(1, 60)):%Y-%m-%d}"

    def sentence() -> str:
        return (
            f"{thing.capitalize()} in {place} came to {level + pick.randrange(-90, 90)} thousand units, against "
            f"{level + pick.randrange(-90, 90)} a year earlier, and officials named weather and maintenance as reasons."
        )

    facts = [Fact(sentence(), sentence(), day(), "https://news.example.com/story") for _ in range(12)]
    page = " ".join(f"{day()}: {level + pick.randrange(-90, 90)} thousand units." for _ in range(80))
    sources = [Source(NAMED, "Monthly release", "https://port.example.org/release", "", page)]
    sources += [Source(MARKET, f"Will {thing} in {place} rise this month? ({i})", "", "", "Yes 40%") for i in range(3)]
    sources += [Source(HEADLINE, f"{sentence()} - Example News", "", day()) for _ in range(12)]
    view = f"Monthly {thing} in one port usually stay within a tenth of the year-earlier figure. Base rate: 45%"
    return brief.build(question, facts, sources, view, now)
