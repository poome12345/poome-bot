"""The free part: a model plans its own searches, reads what they find, and forecasts.

It never trusts its first impression: it checks how old its facts are, who else reports them and how much must still
change, and searches a second time. Free models have small daily quotas, so all of it fits in three requests.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from forecast_bot import extract, numeric, prompts
from forecast_bot.config import Settings
from forecast_bot.facts import Fact, added, check_facts, read_json, strings
from forecast_bot.logs import describe
from forecast_bot.moves import worked_out
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question
from forecast_bot.research import Source, gather, keywords, render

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
    yes_means: str = ""  # what has to be true for a Yes, in the model's own words
    checks: dict[str, str] = field(default_factory=dict)  # the model's answers to the questions in prompts.CHECKS
    sums: str = ""  # what code worked out about a price that has to reach a level
    looked_up: list[str] = field(default_factory=list)  # the searches of the second look
    draft: Member | None = None  # the forecast before the second look
    today: datetime | None = None  # the moment for which all of this was read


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
        """Plan, search, read, and search a second time unless `last_round_by` has passed."""
        today = as_of or self.clock()
        study = Study(today=today)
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
            study.yes_means = " ".join(strings(plan.get("yes_means"), 1)) if question.type == BINARY else ""
            pages = [url for url in strings(plan.get("pages"), prompts.MAX_PAGES) if url.startswith("http")]
            self._look_up(study, strings(plan.get("searches"), prompts.MAX_SEARCHES), pages, as_of, today)
        outside_view = study.outside_view or "(not available)"
        if study.yes_means:
            outside_view = f"Yes means: {study.yes_means}\n{outside_view}"
        research = render(study.sources, question, today=today)
        self.tell("reading", study)
        self._read(study, prompts.read(question, outside_view, research, today), question)
        if not study.members:  # its answer could not be read: ask once more, in plain words
            member = ask(self.pool, prompts.forecast(question, research, outside_view, today), question, self.settings)
            study.members = [member] if member else []
            return study
        in_time = last_round_by is None or self.clock() < last_round_by
        searches, pages = _second_look(study)
        if (searches or pages) and in_time and self.pool.usable():
            study.looked_up, study.draft = [*searches, *pages], study.members[0]
            new = self._look_up(study, searches, pages, as_of, today)
            if new:
                facts = "\n".join(f"{n}. {fact.line(today)[2:]}" for n, fact in enumerate(study.facts, start=1))
                found = render(new, question, today=today)
                draft = study.members[0].text
                prompt = prompts.finish(question, outside_view, facts, draft, found, today, study.sums)
                self._read(study, prompt, question, last=True)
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

    def _read(self, study: Study, prompt: str, question: Question, last: bool = False) -> None:
        """One reading request. If its forecast can't be read, an earlier one stays. The last one adds to the facts."""
        model = self.pool.name
        try:
            answer, model = self._json(prompt)
            facts = check_facts(answer.get("facts"), study.sources)
            study.facts = added(facts, study.facts, answer.get("doubtful")) if last else facts or study.facts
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
        checks = answer.get("checks") if isinstance(answer.get("checks"), dict) else {}
        study.checks = {name: said for name in prompts.CHECKS if (said := " ".join(strings(checks.get(name), 1)))}
        if question.type == BINARY:
            study.sums = worked_out(answer.get("move"), study.facts, study.today) or study.sums
        self.tell("read", study)


def _second_look(study: Study) -> tuple[list[str], list[str]]:
    """What to search for and what to open next. A model that misses nothing still has to find a second source."""
    wishes = study.missing or [keywords(fact.claim, 8) for fact in study.facts if fact.quote][:2]
    searches, pages = [], []
    for wish in wishes:
        if not wish.startswith("http"):
            searches.append(wish)
        elif asked := parse_qs(urlsplit(wish).query).get("q"):  # the address of a search is still a search
            searches.append(asked[0])
        else:
            pages.append(wish)
    return searches, pages


def _outside_view(plan: dict) -> str:
    rate, days = plan.get("base_rate"), plan.get("days_left")
    within = f" for the {days} days left" if isinstance(days, int) and not isinstance(days, bool) and days > 0 else ""
    rate = f"Base rate{within}: {rate}" if isinstance(rate, str | int | float) and str(rate).strip() else None
    period = plan.get("period")
    period = f"The period: {period}." if isinstance(period, str) and period.strip() else None
    return " ".join(strings([period, plan.get("reference_class"), rate], 3))
