"""One question in, one forecast and its comment out."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from forecast_bot import aggregate, brief, numeric, prompts
from forecast_bot.claude_plan import ClaudePlan
from forecast_bot.comment import render_comment
from forecast_bot.config import Settings
from forecast_bot.logs import SafeError, describe
from forecast_bot.loop import FreeLoop, Member, Study, ask, read_value
from forecast_bot.plan_guard import ClaudeSkipped
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question

log = logging.getLogger(__name__)

LAST_ROUND_NEEDS = timedelta(minutes=25)  # a second search is only worth it with this much time left
CLAUDE_NEEDS = timedelta(minutes=15)  # Claude takes up to 4 minutes, and may have to finish two other questions first
SECOND_BRIEF_TOKENS = 12_000  # the second free model has room for a longer brief than Claude


class ForecastError(SafeError):
    """No model gave a usable forecast, so nothing is posted. A skipped question scores 0, a blind guess scores less."""


@dataclass
class Forecast:
    question: Question
    value: float | dict | list
    payload: dict
    comment: str
    members: list[Member] = field(default_factory=list)
    outside_view: str = ""
    claude: str = ""  # "Claude used", or why not
    study: Study | None = None


class Forecaster:
    def __init__(
        self,
        loop: FreeLoop,
        second,
        settings: Settings,
        claude: ClaudePlan | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        claude_in_replays: bool = False,
    ) -> None:
        self.claude_in_replays = claude_in_replays
        self.loop = loop
        self.second = second  # the free models again, starting with the ones that have the most quota
        self.settings = settings
        self.claude = claude
        self.clock = clock

    def forecast(self, question: Question, as_of: datetime | None = None) -> Forecast:
        """A free study, a second free forecast from the same facts, one judgment by Claude, then the plain mean.

        With `as_of` a past moment is replayed: only news dated before it is read, and Claude is left out unless
        `claude_in_replays` is set.
        """
        today = as_of or self.clock()
        close = None if as_of else question.close_time
        study = self.loop.study(question, as_of, close - LAST_ROUND_NEEDS if close else None)
        self.loop.tell("studied", study)
        members = [*study.members, *self._second_forecast(question, study, today)]
        self.loop.tell("forecasts", members)
        note = ""
        if self.claude and (as_of is None or self.claude_in_replays):
            judgment, note = self._judge(question, study, today, replay=as_of is not None)
            members += judgment
        if not members:
            raise ForecastError("no model gave a usable forecast" + (f" ({note})" if note else ""))
        value = combine(question, [member.value for member in members], self.settings)
        comment = render_comment(question, value, members, study, self.settings)
        return Forecast(question, value, payload(question, value), comment, members, study.outside_view, note, study)

    def _second_forecast(self, question: Question, study: Study, today: datetime) -> list[Member]:
        """The same facts, read by a different free model."""
        args = question, study.facts, study.sources, study.outside_view, today
        try:
            prompt = f"{prompts.RULES}\n\n{brief.build(*args, limit=SECOND_BRIEF_TOKENS, **_extras(study))}"
        except brief.BriefTooLong:
            return []
        used = {member.model for member in study.members}
        member = ask(self.second, prompt, question, self.settings, skip=used)
        return [member] if member else []

    def _judge(
        self, question: Question, study: Study, today: datetime, replay: bool = False
    ) -> tuple[list[Member], str]:
        """Claude's judgment if the guard allows it, and a note for the log either way.

        It is never asked twice about a live question. A new version of the bot may replay a closed one again.
        """
        if not replay and question.close_time and question.close_time - self.clock() < CLAUDE_NEEDS:
            return [], "Claude skipped: the question closes too soon"
        try:
            text = brief.build(question, study.facts, study.sources, study.outside_view, today, **_extras(study))
            reply = self.claude.complete(text, question=None if replay else question.question_id)
        except (ClaudeSkipped, brief.BriefTooLong) as reason:
            return [], f"Claude skipped: {reason}"
        except Exception as error:
            return [], f"Claude failed: {describe(error)}"
        try:
            value = read_value(reply.text, question, self.settings.tail_widening)
        except Exception as error:
            return [], f"Claude used, but its forecast could not be read: {describe(error)}"
        return [Member(reply.model, reply.text, value)], "Claude used"


def _extras(study: Study) -> dict[str, str]:
    return {"sums": study.sums, "yes_means": study.yes_means}


def combine(question: Question, values: list, settings: Settings) -> float | dict | list:
    if question.type == BINARY:
        return aggregate.binary(values, settings.binary_clamp, settings.binary_shrink)
    if question.type == MULTIPLE_CHOICE:
        return aggregate.multiple_choice(values, settings.mc_floor)
    return numeric.legal(aggregate.continuous(values), question)


def payload(question: Question, value: float | dict | list) -> dict:
    if question.type == BINARY:
        return {"probability_yes": value}
    if question.type == MULTIPLE_CHOICE:
        return {"probability_yes_per_category": value}
    return {"continuous_cdf": value}
