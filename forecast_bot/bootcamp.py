"""Bootcamps: every kind of question in rounds of ten, to see where the bot is weak and not only how good it is.

`harness/bootcamp.json` lists for each kind its questions, drawn by lot, so that round 2 of a kind is its second ten.
One night takes nine rounds, a different kind each, because the small free models manage about 100 questions a day.
`bootcamp-1` is the first night. Its first questions are one of each kind, so a short run is a fair sample too.

The questions may be read: they are there to learn from. None of them is in the exam, which decides about a change.
"""

from __future__ import annotations

import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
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
ROUND = 10  # questions; the last round of a kind may have fewer
NIGHT = 9  # rounds
AT_ONCE = 6  # questions that are fetched at the same time
NUMBERS = date(2026, 11, 3)  # a day whose numbers no test had asked before
STATISTICS, PRICES = "number, statistics", "number, prices"
# For each kind the rounds to draw, the never tested ones first. Yes/no has had 141 questions from Polymarket already,
# and numbers about money 90. About half of a real round asks for a number, a fifth is multiple choice.
ROUNDS = {
    STATISTICS: 2, "choice, culture": 2, "number, weather": 1, "yes/no, sports": 2, "choice, economy": 1,
    "number, culture": 1, "yes/no, science": 2, "choice, sports": 2, "number, politics": 1, "yes/no, weather": 2,
    "choice, politics": 1, "number, science": 1, "yes/no, culture": 2, "number, economy": 1, "choice, science": 1,
    "yes/no, economy": 2, PRICES: 2, "yes/no, politics": 1,
}  # fmt: skip


def night_of(name: str) -> int | None:
    found = NAME.fullmatch(name.strip())
    return int(found.group(1)) if found else None


def nights(paper: dict[str, list]) -> list[list[tuple[str, int]]]:
    """For each night its rounds: first round 1 of every kind, then round 2, and so on."""
    rounds = sorted(
        (number, place, kind)
        for place, kind in enumerate(ROUNDS)
        for number in range(1, math.ceil(len(paper.get(kind, ())) / ROUND) + 1)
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
    places = [
        (kind, number, at)
        for at in range(ROUND)
        for kind, number in planned[night - 1]
        if ROUND * (number - 1) + at < len(paper[kind])
    ]

    def ask(place: tuple[str, int, int]) -> Question | None:
        kind, number, at = place
        try:
            question = _question(session, kind, paper[kind][ROUND * (number - 1) + at])
        except (requests.RequestException, ValueError, KeyError) as error:
            log.warning("%s, round %d: %s", kind, number, type(error).__name__)
            return None
        if question is None:
            log.warning("one question of %s, round %d, is not there any more", kind, number)
            return None
        return replace(question, tournament=f"bootcamp: {kind}, round {number}")

    with ThreadPoolExecutor(AT_ONCE) as pool:  # some archives take ten seconds for an answer
        return [question for question in pool.map(ask, places[skip : skip + count]) if question]


def _question(session: requests.Session, kind: str, entry: list[str]) -> Question | None:
    day, name, *market = entry
    asked = date.fromisoformat(day)
    if kind == STATISTICS:
        return figures.figure(session, name, asked)
    if kind == PRICES:
        return series.one(session, name, asked)
    if market:
        return kalshi.yes_no(session, name, market[0], moment_of(asked))
    return (kalshi.choice if kind.startswith(kalshi.CHOICE) else kalshi.number)(session, name, moment_of(asked))


def draw(session: requests.Session, days: list[date]) -> dict[str, list[list[str]]]:
    """The whole paper, from these days."""
    sizes = {kind: ROUND * rounds for kind, rounds in ROUNDS.items()}
    of_market = {kind: size for kind, size in sizes.items() if kind not in (STATISTICS, PRICES)}
    drawn = kalshi.draw(session, [moment_of(day) for day in days], of_market)
    drawn[STATISTICS] = figures.draw(session, days)
    prices = [[NUMBERS.isoformat(), one.id] for one in series.SERIES if not one.weekly]
    drawn[PRICES] = sorted(prices, key=lambda pair: series.lot(*pair))
    return {kind: drawn[kind][: sizes[kind]] for kind in ROUNDS}
