"""Replaying closed questions: what the bot would have said on the day, and how far off that was.

It only sees pages dated before the day on which each question opened, and nothing is posted. It sees less than the live
bot does: not the page that a question names, no market prices and no data series. Next to its points stand those of the
crowd: the price on Polymarket at that moment, or what the other bots of a tournament said together.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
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
from forecast_bot.notes import compact, note
from forecast_bot.pipeline import Forecast, Forecaster, combine
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question

log = logging.getLogger(__name__)

OUTSIDE = 0.05  # what Metaculus's own uniform guess puts beyond each open end of a range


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
    if question.type == BINARY:
        return 100.0 * math.log((value if question.resolution == "yes" else 1.0 - value) / 0.5)
    if question.type == MULTIPLE_CHOICE:
        return 100.0 * math.log(value[question.resolution] * len(question.options))
    masses, place = numeric.pmf(value), numeric.outcome_bin(question.resolution, question)
    if place in (0, len(masses) - 1):
        return 50.0 * math.log(max(masses[place], 1e-9) / OUTSIDE)
    inside = 1.0 - OUTSIDE * (question.open_lower + question.open_upper)
    return 50.0 * math.log(masses[place] * (question.cdf_size - 1) / inside)


def crowd_value(question: Question):
    """What the crowd said, in the form of a forecast of this bot, or None."""
    said = question.crowd
    if not said:
        return None
    if question.type == BINARY:
        return min(max(said[-1], 0.001), 0.999)
    if question.type == MULTIPLE_CHOICE:
        shares = dict(zip(question.options, said, strict=False)) if len(said) == len(question.options) else None
        return shares and {option: max(share, 0.001) for option, share in shares.items()}
    return list(said) if len(said) == question.cdf_size else None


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
    }


def replay(
    questions: list[Question],
    forecaster: Forecaster,
    settings: Settings,
    clock: Callable[[], datetime],
    minutes: float,
) -> list[dict]:
    """Forecast each question as of the moment it opened. The log says what happened, and never a number."""
    stop_at = clock() + timedelta(minutes=minutes)

    def one(question: Question) -> dict | None:
        if clock() > stop_at:
            log.info("question %d: left for another time", question.question_id)
            return None
        try:
            row = scored(question, forecaster.forecast(question, as_of=question.open_time), settings)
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
        ("crowd_points", "The crowd"),
    ):
        values = [row[name] for row in rows if row.get(name) is not None]
        if values:
            better = sum(value > 0 for value in values)
            lines.append(f"{words}: {_mean(values)} a question over {len(values)}; better than chance on {better}.")
    for first, second, words in (
        ("points", "free_points", "What Claude adds"),
        ("points", "crowd_points", "The bot against the crowd"),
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


LUCK = 2.0  # a difference counts if it is more than so many times its own give or take


def compare(old: list[dict], new: list[dict], name: str = "points") -> dict:
    """Two versions on the questions that both of them answered, with a verdict by rule and not by feeling."""
    before = {row["question"]: row[name] for row in old if row.get(name) is not None}
    pairs = [
        (before[row["question"]], row[name]) for row in new if row.get(name) is not None and row["question"] in before
    ]
    if len(pairs) < 2:
        return {"questions": len(pairs), "verdict": "unclear"}
    gains = [after - was for was, after in pairs]
    gain, error = statistics.fmean(gains), statistics.stdev(gains) / math.sqrt(len(gains))
    verdict = "better" if gain > LUCK * error else "worse" if gain < -LUCK * error else "unclear"
    return {
        "questions": len(pairs),
        "old": statistics.fmean(was for was, _ in pairs),
        "new": statistics.fmean(after for _, after in pairs),
        "gain": gain,
        "error": error,
        "verdict": verdict,
    }


def worst(rows: list[dict], count: int) -> list[dict]:
    """The biggest misses: where the bot lost most against the crowd, or against chance if there is none."""

    def loss(row: dict) -> float:
        return row["points"] - (row["crowd_points"] if row.get("crowd_points") is not None else 0.0)

    return sorted(rows, key=loss)[:count]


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
