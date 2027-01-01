"""Number questions for replays: what a public figure came to, asked on a day when nobody could know it.

About half of a MiniBench round asks for a number, often the next value of a public series, and Polymarket has hardly
any such question. So a round like `numbers-2026-11-24` asks for each series below what it will be about ten days later.
The question says what was known on that day, as a real one does in its background, and nothing newer.

The yardstick is plain statistics: the last value, moved the way the series moved over as many steps in the year before,
as likely up as down. A bot that reads the news should beat that, or at least not lose to it.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import math
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import requests

from forecast_bot import numeric
from forecast_bot.polymarket import moment_of
from forecast_bot.prompts import PERCENTILES
from forecast_bot.questions import NUMERIC, Question

log = logging.getLogger(__name__)

VALUES = "https://fred.stlouisfed.org/graph/fredgraph.csv"  # needs no key
PAGE = "https://fred.stlouisfed.org/series"
NAME = re.compile(r"numbers-(\d{4}-\d{2}-\d{2})")
AHEAD = timedelta(days=10)  # from the question to its answer, as in a round
OPEN_FOR = timedelta(hours=3)
HISTORY = timedelta(days=800)
PAST = {False: 260, True: 104}  # how many past values the statistics use: a year, or two years of a weekly series
FEWEST = 60  # values; fewer say little about usual moves
SHOWN = 15  # the newest values that the question tells
WIDTH = 6  # the range reaches so many usual moves to each side


@dataclass(frozen=True)
class Series:
    id: str
    name: str
    unit: str
    lag: int  # days until a value is published
    ratio: bool = False  # a price moves in percent, a rate in points
    weekly: bool = False
    when: str = "on"


WEEK = "in the week ending"
SERIES = (
    Series("SOFR", "the Secured Overnight Financing Rate (SOFR)", "percent", 1),
    Series("DTB4WK", "the 4-week US Treasury bill rate (secondary market, discount basis)", "percent", 1),
    Series("DTB3", "the 3-month US Treasury bill rate (secondary market, discount basis)", "percent", 1),
    Series("DGS2", "the 2-year US Treasury yield (constant maturity)", "percent", 1),
    Series("DGS10", "the 10-year US Treasury yield (constant maturity)", "percent", 1),
    Series("DGS30", "the 30-year US Treasury yield (constant maturity)", "percent", 1),
    Series("T10YIE", "the 10-year US breakeven inflation rate", "percent", 1),
    Series("BAMLH0A0HYM2", "the option-adjusted spread of the ICE BofA US High Yield Index", "percent", 2),
    Series("VIXCLS", "the closing value of the CBOE Volatility Index (VIX)", "index points", 1, True),
    Series("SP500", "the closing value of the S&P 500", "index points", 1, True),
    Series("NASDAQCOM", "the closing value of the NASDAQ Composite", "index points", 1, True),
    Series("DJIA", "the closing value of the Dow Jones Industrial Average", "index points", 1, True),
    Series("NIKKEI225", "the closing value of the Nikkei 225", "index points", 2, True),
    Series("DCOILWTICO", "the spot price of WTI crude oil at Cushing", "dollars per barrel", 8, True),
    Series("DCOILBRENTEU", "the spot price of Brent crude oil", "dollars per barrel", 8, True),
    Series("DHHNGSP", "the Henry Hub spot price of natural gas", "dollars per million BTU", 8, True),
    Series("DEXUSEU", "the exchange rate of the euro", "US dollars per euro", 4, True),
    Series("DEXJPUS", "the exchange rate of the Japanese yen", "yen per US dollar", 4, True),
    Series("DEXCAUS", "the exchange rate of the Canadian dollar", "Canadian dollars per US dollar", 4, True),
    Series("DEXUSUK", "the exchange rate of the British pound", "US dollars per pound", 4, True),
    Series("DEXBZUS", "the exchange rate of the Brazilian real", "reais per US dollar", 4, True),
    Series("DTWEXBGS", "the Nominal Broad US Dollar Index", "index points", 4, True),
    Series("CBBTCUSD", "the price of Bitcoin on Coinbase", "US dollars", 1, True),
    Series("CBETHUSD", "the price of Ether on Coinbase", "US dollars", 1, True),
    Series("ICSA", "initial US jobless claims (seasonally adjusted)", "claims", 10, True, True, WEEK),
    Series("CCSA", "continued US jobless claims (seasonally adjusted)", "people", 17, True, True, WEEK),
    Series("MORTGAGE30US", "Freddie Mac's average 30-year fixed US mortgage rate", "percent", 1, False, True),
    Series("GASREGW", "the average US price of regular gasoline", "dollars per gallon", 1, True, True),
    Series("GASDESW", "the average US price of diesel", "dollars per gallon", 1, True, True),
    Series("WALCL", "the total assets of the Federal Reserve", "millions of dollars", 2, True, True),
)


def day_of(name: str) -> date | None:
    """The day that a round of numbers stands for, or None if the name means something else."""
    found = NAME.fullmatch(name.strip())
    return date.fromisoformat(found.group(1)) if found else None


def round_questions(session: requests.Session, day: date) -> list[Question]:
    """One question for each series as it stood on that day, always in the same mixed order."""
    found = []
    for series in SERIES:
        try:
            found.append(one(session, series.id, day))
        except (requests.RequestException, ValueError, KeyError) as error:
            log.warning("%s: no question for %s: %s", series.id, day, type(error).__name__)
    return sorted(found, key=lambda question: question.question_id)  # the numbers are as good as drawn by lot


def one(session: requests.Session, name: str, day: date) -> Question:
    """The question about one series."""
    series = next(known for known in SERIES if known.id == name)
    return _question(series, _values(session, name, day), day)


def _values(session: requests.Session, name: str, day: date) -> list[tuple[date, float]]:
    asked = {"id": name, "cosd": f"{day - HISTORY}", "coed": f"{day + 2 * AHEAD}"}
    response = session.get(VALUES, params=asked, timeout=30)
    response.raise_for_status()
    rows = list(csv.reader(io.StringIO(response.text)))[1:]
    return [(date.fromisoformat(when), float(value)) for when, value in rows if value not in ("", ".")]


def _question(series: Series, values: list[tuple[date, float]], day: date) -> Question:
    """What the series will be about ten days after the day, from what had been published until then."""
    known = [pair for pair in values if pair[0] <= day - timedelta(days=series.lag)]
    later = [pair for pair in values if pair[0] >= day + AHEAD - timedelta(days=series.lag)]
    if len(known) < FEWEST or not later:
        raise ValueError("too few values")
    (last_day, last), (due, answer) = known[-1], later[0]
    steps = sum(last_day < when <= due for when, _ in values)
    shown = "; ".join(f"{when}: {said(value)}" for when, value in known[-SHOWN:])
    return built(
        number=lot(series.id, str(day)),
        title=f"What will {series.name} be {series.when} {due:%B} {due.day}, {due.year}?",
        url=f"{PAGE}/{series.id}",
        description=(
            f"FRED, the database of the St. Louis Fed, publishes this as series {series.id}, in {series.unit}. The "
            f"newest value known on {day:%B} {day.day}, {day.year} was {said(last)}, for {last_day}.\n\n"
            f"The last {min(SHOWN, len(known))} values: {shown}."
        ),
        rules=(
            f"This question resolves as the value that FRED's series {series.id} shows for {due}. If there is none for "
            "that day, the last value before it counts."
        ),
        unit=series.unit,
        last=last,
        usual=moves([value for _, value in known[-PAST[series.weekly] :]], steps, series.ratio),
        ratio=series.ratio,
        signed=min(value for _, value in known) < 0,
        answer=answer,
        day=day,
        due=datetime(due.year, due.month, due.day, tzinfo=UTC) + timedelta(days=series.lag),
    )


def built(
    *, number: str, title: str, url: str, description: str, rules: str, unit: str, last: float, usual: np.ndarray,
    ratio: bool, signed: bool, answer: float, day: date, due: datetime,
) -> Question:  # fmt: skip
    """A question for a number. `usual` holds the moves from the last value that were usual, for the range and the
    yardstick, and `signed` says whether the number can be below zero."""
    middle = float(np.mean(usual))
    low, high = (_moved(last, middle + side * WIDTH * float(np.std(usual)), ratio) for side in (-1, 1))
    digits = 2 - math.floor(math.log10(high - low))  # so that the range's width has three digits
    low, high = round(low, digits), round(high, digits)
    moment = moment_of(day)
    question = Question(
        post_id=0,
        question_id=int(number[:12], 16),
        type=NUMERIC,
        title=title,
        url=url,
        description=description,
        resolution_criteria=rules,
        unit=unit,
        lower=low if signed else max(low, 0.0),
        upper=high,
        open_lower=signed or low > 0,
        open_upper=True,
        open_time=moment,
        close_time=moment + OPEN_FOR,
        resolve_time=due,
        resolution=repr(answer),
        tournament=f"numbers-{day}",
    )
    levels = {level: _moved(last, float(np.percentile(usual, level)), ratio) for level in PERCENTILES}
    return replace(question, crowd=tuple(numeric.from_percentiles(levels, question)))


def lot(*words: str) -> str:
    """A number that is as good as drawn by lot, but always the same for the same words."""
    return hashlib.sha256(" ".join(words).encode()).hexdigest()


def moves(values: list[float], steps: int, ratio: bool) -> np.ndarray:
    """Every move over so many steps, and each one the other way round too."""
    row = np.log(values) if ratio else np.asarray(values)
    found = row[steps:] - row[:-steps]
    if not np.any(found):
        raise ValueError("it never moves")
    return np.concatenate([found, -found])


def _moved(value: float, move: float, ratio: bool) -> float:
    return value * math.exp(move) if ratio else value + move


def said(value: float) -> str:
    return f"{value:,.10g}"
