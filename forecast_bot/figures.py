"""Official statistics for the bootcamps: the jobs report, inflation, housing, asked shortly before they came out.

ALFRED, the archive of the St. Louis Fed, tells every figure as it stood on any past day. So a question shows exactly
what was known then, before later corrections, and the answer is the figure as it was first published.

The yardstick is plain statistics again. A level moves from its last value as it usually does. A change, like the new
jobs of a month, jumps around, so there the yardstick is the spread of the last years.
"""

from __future__ import annotations

import csv
import io
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np
import requests

from forecast_bot import series
from forecast_bot.polymarket import LATEST, SOONEST
from forecast_bot.questions import Question

log = logging.getLogger(__name__)

VALUES = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"  # needs no key
HISTORY = timedelta(days=3700)
PAST = {False: 36, True: 104}  # how many past values the yardstick uses: three years of months, two of weeks
FEWEST = 30
AT_ONCE = 8  # requests
CHANGES = {
    "chg": "the change from the month before",
    "pch": "the change from the month before, in percent and not rounded",
    "pc1": "the change from a year before, in percent and not rounded",
}


@dataclass(frozen=True)
class Figure:
    id: str
    name: str
    unit: str
    ratio: bool = False  # it moves in percent and not in points
    change: str = ""  # what FRED makes of the series (CHANGES)
    weekly: bool = False


FIGURES = (
    Figure("UNRATE", "the US unemployment rate (seasonally adjusted)", "percent"),
    Figure("U6RATE", "the broad US unemployment rate U-6 (seasonally adjusted)", "percent"),
    Figure("CIVPART", "the US labor force participation rate (seasonally adjusted)", "percent"),
    Figure("PAYEMS", "the change in US nonfarm payroll jobs from the month before", "thousand jobs", change="chg"),
    Figure("MANEMP", "the change in US manufacturing jobs from the month before", "thousand jobs", change="chg"),
    Figure("CES9091000001", "the change in US federal jobs from the month before", "thousand jobs", change="chg"),
    Figure("CES0500000003", "average hourly earnings in the US private sector", "dollars", True),
    Figure("AWHAETP", "the average workweek in the US private sector", "hours"),
    Figure("JTSJOL", "the number of US job openings (JOLTS)", "thousand jobs", True),
    Figure("CPIAUCSL", "the change in the US consumer price index from the month before", "percent", change="pch"),
    Figure("CPILFESL", "the change in the US core consumer price index from the month before", "percent", change="pch"),
    Figure("CPIAUCNS", "US consumer price inflation over twelve months", "percent", change="pc1"),
    Figure("CPILFENS", "US core consumer price inflation over twelve months", "percent", change="pc1"),
    Figure("PPIFIS", "the change in US producer prices (final demand) from the month before", "percent", change="pch"),
    Figure("PCEPILFE", "US core PCE inflation over twelve months", "percent", change="pc1"),
    Figure("PSAVERT", "the US personal saving rate", "percent"),
    Figure("RSAFS", "the change in US retail and food services sales from the month before", "percent", change="pch"),
    Figure("INDPRO", "the change in US industrial production from the month before", "percent", change="pch"),
    Figure("TCU", "US capacity utilization", "percent"),
    Figure("DGORDER", "the change in new orders for US durable goods from the month before", "percent", change="pch"),
    Figure("HOUST", "US housing starts (annual rate)", "thousand homes", True),
    Figure("PERMIT", "US building permits (annual rate)", "thousand homes", True),
    Figure("HSN1F", "US sales of new homes (annual rate)", "thousand homes", True),
    Figure("TOTALSA", "US vehicle sales (annual rate)", "million vehicles", True),
    Figure("BOPGSTB", "the US trade balance in goods and services", "million dollars"),
    Figure("M2SL", "the US money supply M2", "billion dollars", True),
    Figure("APU0000708111", "the average US price of a dozen large eggs", "dollars", True),
    Figure("APU0000709112", "the average US price of a gallon of whole milk", "dollars", True),
    Figure("APU0000703112", "the average US price of a pound of ground beef", "dollars", True),
    Figure("APU0000717311", "the average US price of a pound of ground coffee", "dollars", True),
    Figure("ICSA", "initial US jobless claims (seasonally adjusted)", "claims", True, weekly=True),
    Figure("CCSA", "continued US jobless claims (seasonally adjusted)", "people", True, weekly=True),
    Figure("NFCI", "the Chicago Fed's National Financial Conditions Index", "index points", weekly=True),
    Figure("STLFSI4", "the St. Louis Fed's Financial Stress Index", "index points", weekly=True),
    Figure("MORTGAGE15US", "Freddie Mac's average 15-year fixed US mortgage rate", "percent", weekly=True),
)


def figure(session: requests.Session, name: str, day: date) -> Question | None:
    """The next value of a statistic, asked on a day shortly before it came out."""
    one = next(known for known in FIGURES if known.id == name)
    known = _vintage(session, one, day)
    new = _news(known, _vintage(session, one, day + LATEST))
    return _question(one, known, *new, day) if new and len(known) >= FEWEST else None


def draw(session: requests.Session, days: list[date]) -> list[list[str]]:
    """Every statistic that came out two to eighteen days after one of these days, each value once, in a mixed order."""
    with ThreadPoolExecutor(AT_ONCE) as pool:  # the archive takes its time for each answer
        found = [entry for entries in pool.map(lambda one: _due(session, one, days), FIGURES) for entry in entries]
    return sorted(found, key=lambda entry: series.lot(*entry))


def _due(session: requests.Session, one: Figure, days: list[date]) -> list[list[str]]:
    """The days on which a statistic can be asked: for each of its values the one nearest to it."""
    asked = {}
    for day in sorted(days, reverse=True):
        try:
            known = _vintage(session, one, day)
            soon = _news(known, _vintage(session, one, day + SOONEST))
            new = _news(known, _vintage(session, one, day + LATEST))
        except (requests.RequestException, ValueError) as error:
            log.warning("%s on %s: %s", one.id, day, type(error).__name__)
            continue
        if new and not soon and len(known) >= FEWEST:
            asked.setdefault(new[0], day)
    return [[day.isoformat(), one.id] for day in asked.values()]


def _news(known: list[tuple[date, float]], later: list[tuple[date, float]]) -> tuple[date, float] | None:
    """The first value that had come out by the later day and not before."""
    return next((pair for pair in later if not known or pair[0] > known[-1][0]), None)


def _vintage(session: requests.Session, one: Figure, day: date) -> list[tuple[date, float]]:
    """The values of a statistic as the archive showed them on that day."""
    asked = {"id": one.id, "cosd": f"{day - HISTORY}", "vintage_date": f"{day}"}
    if one.change:
        asked["transformation"] = one.change
    response = session.get(VALUES, params=asked, timeout=60)
    response.raise_for_status()
    rows = list(csv.reader(io.StringIO(response.text)))[1:]
    return [(date.fromisoformat(when), float(value)) for when, value in rows if value not in ("", ".")]


def _question(one: Figure, known: list[tuple[date, float]], due: date, answer: float, day: date) -> Question:
    """`due` is the week or month that the answer is about."""
    values = [value for _, value in known[-PAST[one.weekly] :]]
    last = values[-1]
    usual = np.asarray(values) - last if one.change else series.moves(values, 1, one.ratio)
    made = f", as {CHANGES[one.change]}" if one.change else ""
    when = f"in the week ending {due:%B} {due.day}, {due.year}" if one.weekly else f"for {due:%B %Y}"
    shown = "; ".join(f"{_when(moment, one)}: {series.said(value)}" for moment, value in known[-series.SHOWN :])
    return series.built(
        number=series.lot(one.id, day.isoformat()),
        title=f"What will {one.name} be {when}?",
        url=f"{series.PAGE}/{one.id}",
        description=(
            f"FRED, the database of the St. Louis Fed, publishes this as series {one.id}{made}. Unit: {one.unit}. The "
            f"newest value known on {day:%B} {day.day}, {day.year} was {series.said(last)}, {_when(known[-1][0], one)}."
            f"\n\nThe last {min(series.SHOWN, len(known))} values: {shown}."
        ),
        rules=(
            f"This question resolves as the first value that FRED's series {one.id} shows {when}{made}. It was due to "
            f"come out before {day + LATEST:%B} {(day + LATEST).day}, {(day + LATEST).year}."
        ),
        unit=one.unit,
        last=last,
        usual=usual,
        ratio=one.ratio,
        signed=min(value for _, value in known) < 0,
        answer=answer,
        day=day,
        due=datetime.combine(day + LATEST, datetime.min.time(), UTC),
    )


def _when(moment: date, one: Figure) -> str:
    return f"{moment}" if one.weekly else f"{moment:%B %Y}"
