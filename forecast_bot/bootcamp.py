"""Bootcamps: every kind of question in rounds of ten, to see where the bot is weak and not only how good it is.

`harness/bootcamp.json` lists for each kind its questions, drawn by lot, so that round 2 of a kind is its second ten.
One night takes nine rounds, a different kind each, because the small free models manage about 100 questions a day.
`bootcamp-1` is the first night. Its first questions are one of each kind, so a short run is a fair sample too.

The questions may be read: they are there to learn from. None of them is in the exam, which decides about a change.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import requests

from forecast_bot import figures, kalshi, series
from forecast_bot.polymarket import moment_of
from forecast_bot.questions import Question

log = logging.getLogger(__name__)

PAPER = Path(__file__).resolve().parents[1] / "harness" / "bootcamp.json"
NAME = re.compile(r"bootcamp-(\d+)")
ROUND = 10  # questions
NIGHT = 9  # rounds
DAY = date(2026, 11, 24)  # the newest day of the study half; later ones would show questions of the closed half
NUMBERS = date(2026, 11, 3)  # a day whose numbers no test had asked before
STATISTICS, PRICES = "number, statistics", "number, prices"
# For each kind the rounds to draw, the never tested ones first. Yes/no has had 141 questions from Polymarket already,
# and numbers about money 90. About half of a real round asks for a number, a fifth is multiple choice.
ROUNDS = {
    STATISTICS: 3, "choice, culture": 2, "number, weather": 1, "choice, economy": 1, "number, culture": 2,
    "yes/no, sports": 2, "number, science": 1, "choice, politics": 1, "yes/no, weather": 1, "number, politics": 1,
    "choice, sports": 2, "yes/no, culture": 2, "choice, science": 1, "yes/no, economy": 2, PRICES: 2,
    "yes/no, science": 2, "yes/no, politics": 1,
}  # fmt: skip


def night_of(name: str) -> int | None:
    found = NAME.fullmatch(name.strip())
    return int(found.group(1)) if found else None


def nights(paper: dict[str, list]) -> list[list[tuple[str, int]]]:
    """For each night its rounds: first round 1 of every kind, then round 2, and so on."""
    rounds = sorted(
        (number, place, kind)
        for place, kind in enumerate(ROUNDS)
        for number in range(1, len(paper.get(kind, ())) // ROUND + 1)
    )
    return [[(kind, number) for number, _, kind in rounds[at : at + NIGHT]] for at in range(0, len(rounds), NIGHT)]


def questions(
    session: requests.Session, night: int, count: int = 1000, skip: int = 0, path: Path = PAPER
) -> list[Question]:
    """The questions of one night, as they stood on their day: one of each kind, then the next one of each."""
    paper = json.loads(path.read_text(encoding="utf-8"))
    planned = nights(paper)
    if not 1 <= night <= len(planned):
        log.error("there are %d nights", len(planned))
        return []
    places = [(kind, number, at) for at in range(ROUND) for kind, number in planned[night - 1]]
    found = []
    for kind, number, at in places[skip : skip + count]:
        entry = paper[kind][ROUND * (number - 1) + at]
        try:
            question = _question(session, kind, entry)
        except (requests.RequestException, ValueError, KeyError) as error:
            question = None
            log.warning("%s: %s", kind, type(error).__name__)
        if question:
            found.append(replace(question, tournament=f"bootcamp: {kind}, round {number}"))
        else:
            log.warning("one question of %s, round %d, could not be fetched", kind, number)
    return found


def _question(session: requests.Session, kind: str, entry: list[str]) -> Question | None:
    if kind == STATISTICS:
        return figures.figure(session, entry[0], date.fromisoformat(entry[1]))
    if kind == PRICES:
        return series.one(session, entry[0], date.fromisoformat(entry[1]))
    if kind.startswith(kalshi.CHOICE):
        return kalshi.choice(session, entry[0], moment_of(DAY))
    if kind.startswith(kalshi.NUMBER):
        return kalshi.number(session, entry[0], moment_of(DAY))
    return kalshi.yes_no(session, entry[0], entry[1], moment_of(DAY))


def draw(session: requests.Session, days: list[date]) -> dict[str, list[list[str]]]:
    """The whole paper. `days` are for the statistics, which come out too seldom for a single one."""
    sizes = {kind: ROUND * rounds for kind, rounds in ROUNDS.items()}
    of_market = {kind: size for kind, size in sizes.items() if kind not in (STATISTICS, PRICES)}
    drawn = kalshi.draw(session, moment_of(DAY), of_market)
    drawn[STATISTICS] = figures.draw(session, days)
    drawn[PRICES] = [[one.id, NUMBERS.isoformat()] for one in series.SERIES if not one.weekly]
    drawn[PRICES].sort(key=lambda pair: series.lot(*pair))
    return {kind: drawn[kind][: sizes[kind]] for kind in ROUNDS}
