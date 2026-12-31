"""One round: forecast the questions that are due, post each forecast, then say what happened without any numbers."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from forecast_bot.config import Settings
from forecast_bot.due import Posted
from forecast_bot.logs import describe
from forecast_bot.pipeline import Forecast, Forecaster, ForecastError
from forecast_bot.platform import Platform
from forecast_bot.questions import Question

log = logging.getLogger(__name__)

OPEN_FOR = timedelta(hours=3)  # in a round
LAST_CHANCE = timedelta(minutes=90)  # with less time left there may be no next run


@dataclass
class Outcome:
    """What happened to one question. Everything here is safe to publish; the forecast itself is kept out of it."""

    question: Question
    status: str
    ok: bool = True
    models: tuple[str, ...] = ()
    claude: str = ""

    def line(self) -> str:
        parts = [self.status]
        if self.models:
            parts.append("models: " + ", ".join(self.models))
        if self.claude:
            parts.append(self.claude)
        return "; ".join(parts)


def as_new(question: Question, now: datetime) -> Question:
    """A question as the live bot would have met it in a round: just opened, and without what the others said."""
    return replace(question, open_time=now, close_time=now + OPEN_FOR, crowd=None, already_forecast=False)


def forecast_all(
    settings: Settings,
    platform: Platform,
    forecaster: Forecaster,
    questions: list[Question],
    posted: Posted,
    clock: Callable[[], datetime],
    out: Path | None = None,
    dry_run: bool = False,
    keep: Callable[[Forecast], object] = lambda forecast: None,
) -> list[Outcome]:
    """Forecast the questions, soonest to close first, a few at a time.

    The round stops starting questions after `run_budget_minutes`, so what it leaves has the most time left.
    """
    stop_at = clock() + timedelta(minutes=settings.run_budget_minutes)
    records: list[dict] = []

    def one(question: Question) -> Outcome:
        if clock() > stop_at:
            return Outcome(question, "waits for the next run: this one is out of time")
        try:
            question = platform.with_rules(question)
        except Exception as error:
            if question.close_time and question.close_time - clock() > LAST_CHANCE:
                status = f"waits for the next run: its rules can't be read ({describe(error)})"
                return Outcome(question, status, ok=False)
            log.warning("question %d: forecast without its rules: %s", question.question_id, describe(error))
        try:
            forecast = forecaster.forecast(question)
        except ForecastError as error:
            return Outcome(question, f"nothing posted: {error}", ok=False)
        except Exception as error:  # one question failing must not stop the others
            return Outcome(question, f"failed: {describe(error)}", ok=False)
        keep(forecast)
        if out:
            records.append({"url": question.url, "payload": forecast.payload, "comment": forecast.comment})
        if dry_run:
            return _outcome(forecast, "forecast made, not posted")
        return _post(platform, posted, forecast)

    with ThreadPoolExecutor(max_workers=settings.workers) as pool:
        outcomes = []
        for outcome in pool.map(one, questions):
            log.info("question %d %s: %s", outcome.question.question_id, outcome.question.url, outcome.line())
            outcomes.append(outcome)
    if out:
        out.write_text(json.dumps(records, indent=2), encoding="utf-8")
    return outcomes


def _post(platform: Platform, posted: Posted, forecast: Forecast) -> Outcome:
    question = forecast.question
    try:
        platform.post_forecast(question, forecast.payload)
    except Exception as error:
        return _outcome(forecast, f"the forecast could not be posted: {describe(error)}", ok=False)
    try:
        posted.add(question.question_id)
    except Exception as error:  # Metaculus knows about the forecast too
        log.warning("question %d: its forecast could not be noted: %s", question.question_id, describe(error))
    try:
        platform.post_comment(question.post_id, forecast.comment)
    except Exception as error:
        return _outcome(forecast, f"forecast posted, but its comment failed: {describe(error)}", ok=False)
    return _outcome(forecast, "forecast posted")


def _outcome(forecast: Forecast, status: str, ok: bool = True) -> Outcome:
    models = tuple(member.model for member in forecast.members)
    return Outcome(forecast.question, status, ok, models, forecast.claude)


def rules_read(outcomes: list[Outcome]) -> str:
    """How many forecasts were made with the question's rules at hand. It has to be all of them."""
    made = [outcome for outcome in outcomes if outcome.models]
    known = sum(bool(outcome.question.resolution_criteria.strip()) for outcome in made)
    return f"Questions with their rules: {known} of {len(made)}."


def write_summary(outcomes: list[Outcome], notes: list[str]) -> None:
    """The same facts as a table on the run's page, when GitHub offers one."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = [f"Questions due: {len(outcomes)}. Forecast: {sum(1 for o in outcomes if o.ok and o.models)}.", ""]
    if outcomes:
        lines += ["| Question | Result | Models | Claude |", "|---|---|---|---|"]
        for outcome in outcomes:
            link = f"[{outcome.question.question_id}]({outcome.question.url})"
            lines.append(f"| {link} | {outcome.status} | {', '.join(outcome.models)} | {outcome.claude} |")
    lines += ["", *notes, ""]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
