"""Replaying closed questions: what the bot would have said on the day, and how far off that was.

It only sees pages dated before the day on which each question opened, and nothing is posted. It sees less than the live
bot does: not the page that a question names, no market prices and no data series. Next to its points stand those of a
yardstick: the price on Polymarket at that moment, what the other bots of a tournament said together, or, for the next
value of a public series, plain statistics.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import operator
import statistics
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from forecast_bot import numeric
from forecast_bot.config import Settings
from forecast_bot.llm import Reply
from forecast_bot.logs import describe
from forecast_bot.notes import compact, crowd_value, note
from forecast_bot.pipeline import Forecast, Forecaster, combine
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question
from forecast_bot.research import _MARKET_PAGE, MARKET, Source

log = logging.getLogger(__name__)

OUTSIDE = 0.05  # what Metaculus's own uniform guess puts beyond each open end of a range
TEAM = "team:"  # before the name of a judge that answers for a planned upgrade (bench.py)


def pick(questions: list[Question], count: int, skip: int = 0) -> list[Question]:
    """The same questions in the same mixed order every time, so that two versions of the bot can be compared."""
    usable = [q for q in questions if q.resolution not in (None, "annulled", "ambiguous") and q.open_time]
    usable.sort(key=lambda q: hashlib.sha256(str(q.question_id).encode()).hexdigest())
    return usable[skip : skip + count]


def points(question: Question, value) -> float:
    """Tournament points against a uniform guess, which is 50% on a yes/no question.

    In a tournament the points depend on what the other bots say. The difference between two forecasts for the same
    question is the same there as here, and that is what a comparison needs.
    """
    worth = _worth(question, value)
    if question.type == BINARY:
        return worth[0 if question.resolution == "yes" else 1]
    if question.type == MULTIPLE_CHOICE:
        return worth[question.options.index(question.resolution)]
    return worth[numeric.outcome_bin(question.resolution, question)]


def expected(question: Question, value, market) -> float:
    """The points to expect for a forecast if the market's prices are the true chances. Luck hardly moves this."""
    if question.type == BINARY:
        chances = [market, 1.0 - market]
    elif question.type == MULTIPLE_CHOICE:
        chances = [market[option] for option in question.options]
    else:
        chances = list(numeric.pmf(market))
    return sum(map(operator.mul, chances, _worth(question, value))) / sum(chances)


def _worth(question: Question, value) -> list[float]:
    """The points that a forecast gets for each thing that can happen, in order."""
    if question.type == BINARY:
        return [100.0 * math.log(share / 0.5) for share in (value, 1.0 - value)]
    if question.type == MULTIPLE_CHOICE:
        return [100.0 * math.log(value[option] * len(question.options)) for option in question.options]
    masses = numeric.pmf(value)
    inside = (1.0 - OUTSIDE * (question.open_lower + question.open_upper)) / (question.cdf_size - 1)
    guess = [OUTSIDE, *[inside] * (len(masses) - 2), OUTSIDE]
    return [50.0 * math.log(max(mass, 1e-9) / even) for mass, even in zip(masses, guess, strict=True)]


def scored(question: Question, forecast: Forecast, settings: Settings) -> dict:
    """The note about one replayed question, with the points of the bot, of its free part, and of every model."""

    def worth(members) -> float | None:
        return points(question, combine(question, [m.value for m in members], settings)) if members else None

    row = note(question, forecast, settings.secrets)
    for shown, member in zip(row["members"], forecast.members, strict=True):
        shown["points"] = worth([member])
    claude = [m for m in forecast.members if m.model.startswith("claude")]
    crowd = crowd_value(question)
    return row | {
        "result": question.resolution,
        "points": points(question, forecast.value),
        "free_points": worth([m for m in forecast.members if m not in claude]),
        "claude_points": worth(claude),
        "crowd": compact(question, crowd),
        "crowd_points": points(question, crowd) if crowd else None,
        "expected": expected(question, forecast.value, crowd) if crowd else None,
    }


def tried(question: Question, forecast: Forecast, members: list, settings: Settings) -> dict:
    """What the judges on the bench said, and for a planned upgrade what the bot would have said with it."""
    known, crowd = question.resolution not in (None, "annulled", "ambiguous"), crowd_value(question)

    def worth(value) -> dict:
        return {
            "points": points(question, value) if known else None,
            "expected": expected(question, value, crowd) if crowd else None,
        }

    def mean(heard: list):
        return combine(question, [member.value for member in heard], settings)

    values = [(member.model, mean([member])) for member in members]
    notes = {"bench": [{"model": name, "exact": value, **worth(value)} for name, value in values]}
    team = [member for member in members if member.model.startswith(TEAM)]
    if team:
        heard = [*team, *(member for member in forecast.members if member.model.startswith("claude"))]
        if len(heard) < 2:  # the forecast of the model that read counts only then
            heard = [*forecast.study.members, *heard]
        sides = {"old": worth(forecast.value), "new": worth(mean(heard))}
        notes["trial"] = {"question": question.question_id, **sides}
    return notes


def replay(
    questions: list[Question],
    forecaster: Forecaster,
    settings: Settings,
    clock: Callable[[], datetime],
    minutes: float,
    bench=None,
) -> list[dict]:
    """Forecast each question as of the moment it opened. The log says what happened, and never a number."""
    stop_at = clock() + timedelta(minutes=minutes)

    def one(question: Question) -> dict | None:
        if clock() > stop_at:
            log.info("question %d: left for another time", question.question_id)
            return None
        try:
            forecast = forecaster.forecast(question, as_of=question.open_time)
            row = scored(question, forecast, settings)
            if bench:
                row |= tried(question, forecast, bench.answers(forecaster, question, forecast), settings)
        except Exception as error:  # one question failing must not stop the others
            log.warning("question %d could not be replayed: %s", question.question_id, describe(error))
            return None
        models = ", ".join(member["model"] for member in row["members"])
        log.info(
            "question %d replayed; models: %s; %s", question.question_id, models, row["claude"] or "without Claude"
        )
        return row

    with ThreadPoolExecutor(max_workers=settings.workers) as pool:
        return [row for row in pool.map(one, questions) if row]


def summary(rows: list[dict]) -> list[str]:
    """How well the bot did, in points for each question. 0 is a uniform guess."""
    lines = [f"{len(rows)} questions replayed."]
    for name, words in (
        ("points", "The bot"),
        ("free_points", "Its free models alone"),
        ("claude_points", "Claude alone"),
        ("crowd_points", "The yardstick"),
    ):
        values = [row[name] for row in rows if row.get(name) is not None]
        if values:
            better = sum(value > 0 for value in values)
            lines.append(f"{words}: {_mean(values)} a question over {len(values)}; better than chance on {better}.")
    for first, second, words in (
        ("points", "free_points", "What Claude adds"),
        ("points", "crowd_points", "The bot against the yardstick"),
    ):
        pairs = [r for r in rows if r.get(first) is not None and r.get(second) is not None]
        if first == "points" and second == "free_points":
            pairs = [r for r in pairs if r.get("claude_points") is not None]
        if pairs:
            lines.append(f"{words}: {_mean([r[first] - r[second] for r in pairs])} a question over {len(pairs)}.")
    return lines


def _mean(values: list[float]) -> str:
    error = f" (give or take {statistics.stdev(values) / math.sqrt(len(values)):.1f})" if len(values) > 1 else ""
    return f"{statistics.fmean(values):+.1f} points{error}"


def worst(rows: list[dict], count: int) -> list[dict]:
    """The biggest misses: where the bot lost most against the crowd, or against chance if there is none."""

    def loss(row: dict) -> float:
        return row["points"] - (row["crowd_points"] if row.get("crowd_points") is not None else 0.0)

    return sorted(rows, key=loss)[:count]


class Blindfold:
    """The live search without anything that quotes a betting market, for a test that is measured against its price."""

    def __init__(self, research) -> None:
        self._research = research

    def __getattr__(self, name: str):
        return getattr(self._research, name)

    def first(self, *asked) -> list[Source]:
        return self._without_prices(self._research.first(*asked))

    def follow(self, *asked) -> list[Source]:
        return self._without_prices(self._research.follow(*asked))

    @staticmethod
    def _without_prices(sources: list[Source]) -> list[Source]:
        quoted = (_MARKET_PAGE.search(f"{source.title} {source.url} {source.text}") for source in sources)
        return [s for s, told in zip(sources, quoted, strict=True) if not told and s.kind != MARKET]


class KeptClaude:
    """Claude for replays: the answer to a brief is kept in a file, so that a rerun costs the plan nothing."""

    def __init__(self, claude, path: Path) -> None:
        self.claude = claude
        self.path = path
        self._lock = threading.Lock()
        self._kept: dict[str, dict] = {}
        if path.exists():
            rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
            self._kept = {row["key"]: row for row in rows}

    @property
    def guard(self):
        return self.claude.guard

    def complete(self, prompt: str, question: int | None = None) -> Reply:
        key = hashlib.sha256(f"{self.claude.name}|{self.claude.effort}|{prompt}".encode()).hexdigest()
        with self._lock:
            kept = self._kept.get(key)
        if kept:
            return Reply(kept["text"], kept["model"])
        reply = self.claude.complete(prompt, question=question)
        with self._lock:
            self._kept[key] = {"key": key, "model": reply.model, "text": reply.text}
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(self._kept[key]) + "\n")
        return reply
