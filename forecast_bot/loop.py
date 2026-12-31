"""The free part: a model plans its own searches, reads what they find, and forecasts.

Free models have small daily quotas, so everything is batched into two or three requests for each question.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from forecast_bot import extract, numeric, prompts
from forecast_bot.config import Settings
from forecast_bot.facts import Fact, check_facts, read_json, strings
from forecast_bot.logs import describe
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question
from forecast_bot.research import Source, gather, render

log = logging.getLogger(__name__)

STEP_SECONDS = 900.0  # the longest one step may take, with every retry


@dataclass
class Member:
    """One forecast and the reasoning behind it."""

    model: str
    text: str
    value: float | dict | list


@dataclass
class Study:
    """What the free models learned about a question."""

    outside_view: str = ""
    sources: list[Source] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    members: list[Member] = field(default_factory=list)


def read_value(text: str, question: Question, widening: float) -> float | dict | list:
    """The forecast in a model's answer: a probability, a share for each option, or a CDF."""
    if question.type == BINARY:
        return extract.probability(text)
    if question.type == MULTIPLE_CHOICE:
        return extract.option_probabilities(text, question.options)
    return numeric.from_percentiles(extract.percentiles(text, question), question, widening)


def ask(model, prompt: str, question: Question, settings: Settings, **options) -> Member | None:
    """One forecast in plain words, or None if the model fails or its answer can't be read."""
    name = model.name
    try:
        reply = model.complete(prompt, **options)
        name = reply.model
        return Member(name, reply.text, read_value(reply.text, question, settings.tail_widening))
    except Exception as error:
        log.warning("question %d: %s gave no forecast: %s", question.question_id, name, describe(error))
        return None


class FreeLoop:
    observer: Callable[..., None] | None = None  # hears about every step; only the live view (watch.py) sets one

    def __init__(self, pool, research, settings: Settings, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.pool = pool
        self.research = research
        self.settings = settings
        self.clock = clock

    def tell(self, step: str, *news) -> None:
        """Tell the observer, if there is one, what just happened. A mistake in it must never cost a forecast."""
        if self.observer is not None:
            try:
                self.observer(step, *news)
            except Exception as error:
                log.debug("the observer failed at the step %s: %s", step, describe(error))

    def study(self, question: Question, as_of: datetime | None = None, last_round_by: datetime | None = None) -> Study:
        """Plan, search, read, and search once more if something is missing and `last_round_by` has not passed."""
        today = as_of or self.clock()
        study = Study()
        # The plan is written blind: it runs next to the first search and never sees what that finds.
        plan, first = gather(
            [
                ("The plan", lambda: self._json(prompts.plan(question, today))[0]),
                ("The first search", lambda: self.research.first(question, as_of, today)),
            ],
            STEP_SECONDS,
        )
        study.sources = first or []
        self.tell("planned", plan, study)
        if plan:
            study.outside_view = _outside_view(plan)
            pages = [url for url in strings(plan.get("pages"), prompts.MAX_PAGES) if url.startswith("http")]
            self._look_up(study, strings(plan.get("searches"), prompts.MAX_SEARCHES), pages, as_of, today)
        outside_view = study.outside_view or "(not available)"
        research = render(study.sources, question)
        self.tell("reading", study)
        self._read(study, prompts.read(question, outside_view, research, today), question)
        if not study.members:  # its answer could not be read: ask once more, in plain words
            member = ask(self.pool, prompts.forecast(question, research, outside_view, today), question, self.settings)
            study.members = [member] if member else []
            return study
        in_time = last_round_by is None or self.clock() < last_round_by
        if study.missing and in_time and self.pool.usable():
            new = self._look_up(study, study.missing, [], as_of, today)
            if new:
                facts, draft = "\n".join(fact.line() for fact in study.facts), study.members[0].text
                prompt = prompts.finish(question, outside_view, facts, draft, render(new, question), today)
                self._read(study, prompt, question)
        return study

    def _look_up(self, study: Study, searches: list, pages: list, as_of, today) -> list[Source]:
        """Search, and return only what is new."""
        if not searches and not pages:
            return []
        self.tell("searching", study, searches)
        job = ("The planned search", lambda: self.research.follow(searches, pages, as_of, today))
        found = gather([job], STEP_SECONDS)[0] or []
        known = {source.url or source.title for source in study.sources}
        new = [source for source in found if (source.url or source.title) not in known]
        study.sources += new
        self.tell("found", study, new)
        return new

    def _json(self, prompt: str) -> tuple[dict, str]:
        reply = self.pool.complete(prompt, 0.4, as_json=True)
        return read_json(reply.text), reply.model

    def _read(self, study: Study, prompt: str, question: Question) -> None:
        """One reading request. If its forecast can't be read, an earlier one stays."""
        model = self.pool.name
        try:
            answer, model = self._json(prompt)
            study.facts = check_facts(answer.get("facts"), study.sources) or study.facts
            study.missing = strings(answer.get("missing"), prompts.MAX_MISSING)
            lines = answer.get("forecast")
            lines = "\n".join(map(str, lines)) if isinstance(lines, list) else str(lines or "")
            value = read_value(lines, question, self.settings.tail_widening)
        except Exception as error:
            log.warning("question %d: the reading by %s failed: %s", question.question_id, model, describe(error))
            self.tell("unread", study)
            return
        reasoning = " ".join(str(answer.get("reasoning") or "").split())
        study.members = [Member(model, f"{reasoning}\n{lines}", value)]
        self.tell("read", study)


def _outside_view(plan: dict) -> str:
    rate = plan.get("base_rate")
    rate = f"Base rate: {rate}" if isinstance(rate, str | int | float) and str(rate).strip() else None
    return " ".join(strings([plan.get("reference_class"), rate], 2))
