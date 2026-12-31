"""The exam: the same old questions for every version of the bot, in two halves.

The study half may be read, question by question, to learn from the misses. The closed half may not. A run on it keeps
nothing but points, so not even the holder of the key can see which question went wrong. A change that only learned the
study questions by heart shows up there. `harness/exam.json` holds the numbers of the questions, and no titles.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Iterable
from datetime import date
from pathlib import Path

import requests

from forecast_bot import polymarket
from forecast_bot.questions import Question

log = logging.getLogger(__name__)

STUDY, CLOSED = "study", "closed"
PAPER = Path(__file__).resolve().parents[1] / "harness" / "exam.json"
VOLUME = 2_000  # dollars; less than for a round, because the outcome gives the points and not the market
KEPT = ("points", "free_points", "claude_points", "crowd_points")


def paper(path: Path = PAPER) -> dict:
    """For each half the days, and for each day the numbers of its questions."""
    return json.loads(path.read_text(encoding="utf-8"))


def is_closed(day: date, path: Path = PAPER) -> bool:
    """Whether a day belongs to the closed half, also before its questions are drawn."""
    return day.isoformat() in paper(path)[CLOSED]


def questions(session: requests.Session, half: str, path: Path = PAPER) -> list[Question]:
    """The questions of one half, always in the same mixed order, so that the first ten are a fair sample too."""
    drawn = [(str(number), day) for day, numbers in paper(path)[half].items() for number in numbers]
    drawn.sort(key=lambda pair: hashlib.sha256(pair[0].encode()).hexdigest())
    found = [polymarket.by_number(session, number, date.fromisoformat(day)) for number, day in drawn]
    if missing := sum(question is None for question in found):
        log.warning("%d of the %d questions could not be fetched", missing, len(drawn))
    return [question for question in found if question]


def draw(session: requests.Session, days: Iterable[date], before: Iterable[Question] = ()) -> dict[str, list[int]]:
    """More questions for the exam: every fitting one of these days, and none about an event that was asked before."""
    known, drawn = list(before), {}
    for day in days:
        found = polymarket.round_questions(session, day, count=10_000, before=known, volume=VOLUME)
        known += found
        drawn[day.isoformat()] = sorted(question.question_id for question in found)
    return drawn


def blind(rows: list[dict], secret: str) -> list[dict]:
    """What a run on the closed half may keep: points under code names, in an order that says nothing.

    The same question always gets the same code, so that two versions can be compared. The code is made with a secret
    that only GitHub holds. So nobody can work out from the numbers in the exam which question it was.
    """

    def code(row: dict) -> str:
        return hmac.new(secret.encode(), str(row["question"]).encode(), hashlib.sha256).hexdigest()[:12]

    kept = [{"question": code(row), "blind": True} | {name: row.get(name) for name in KEPT} for row in rows]
    return sorted(kept, key=lambda row: row["question"])
