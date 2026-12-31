"""Reading forecast values out of model text."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from forecast_bot import numeric
from forecast_bot.prompts import PERCENTILES
from forecast_bot.questions import DATE, Question

_NUMBER = r"-?\d+(?:\.\d+)?"
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−﹣－", "-"))  # what a minus sign can look like
_SCALE = {
    "one": 1.0, "k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9,
    "t": 1e12, "tn": 1e12, "trillion": 1e12,
}  # fmt: skip
_WORDS = "thousand|million|billion|trillion"
# A single letter must touch the number ("12k"), so "12 m" stays twelve metres.
_AMOUNT = re.compile(
    rf"(-?(?:\d+(?:\.\d+)?|\.\d+)(?:e[-+]?\d+)?)(?:\s*({_WORDS})s?\b|\s*(mn|bn|tn)\b|([kmbt])(?![a-z]))?", re.IGNORECASE
)
# What one unit stands for: "thousand jobs", "k claims", "NT$bn", "$M". A lone "m" is metres, and a lone "t" tonnes.
_UNIT_SCALE = re.compile(
    rf"(?<![a-z])({_WORDS}|k|mn|bn|tn)s?(?![a-z])|(?:[$€£¥₹]|\b(?:usd|eur|gbp|cad))\s?([mbt])(?![a-z])", re.IGNORECASE
)
PICK, REFUSE = 10.0, 30.0  # times off the size of a range: from there on another reading, or none at all, is right
PAST = 0.25  # of the range past a closed end, where no outcome can be


class ExtractionError(ValueError):
    """The answer lacks a value. The message never quotes the answer, because the logs are public."""


def base_rate(text: str) -> float | None:
    """The 'Base rate: NN%' line of an outside view, as a probability, or None."""
    matches = re.findall(rf"base rate\W*?({_NUMBER})\s*%", text, flags=re.IGNORECASE)
    return float(matches[-1]) / 100.0 if matches else None


def probability(text: str) -> float:
    matches = re.findall(rf"probability\W*?({_NUMBER})\s*%", text, flags=re.IGNORECASE)
    if not matches:
        raise ExtractionError("no 'Probability: ZZ%' line")
    return min(max(float(matches[-1]) / 100.0, 0.0), 1.0)


def option_probabilities(text: str, options: tuple[str, ...]) -> dict[str, float]:
    found = {}
    for option in options:
        pattern = rf"^[\s*\-]*\**{re.escape(option)}\**\s*:\s*({_NUMBER})\s*%"
        matches = re.findall(pattern, text, flags=re.IGNORECASE | re.MULTILINE)
        if not matches:
            raise ExtractionError("an option has no percentage")
        found[option] = float(matches[-1])
    total = sum(found.values())
    if total <= 0:
        raise ExtractionError("option percentages sum to zero")
    return {option: value / total for option, value in found.items()}


def percentiles(text: str, question: Question) -> dict[float, float]:
    """The value at each level, in the question's own units.

    An answer whose middle can't be meant for the question's range counts as unreadable. Losing it costs little, and a
    number a thousand times too big costs hundreds of points.
    """
    written = {}
    for level in PERCENTILES:
        pattern = rf"percentile\s*{re.escape(f'{level:g}')}\s*:\s*([^\n]+)"
        matches = re.findall(pattern, text, flags=re.IGNORECASE)
        if not matches:
            raise ExtractionError("a percentile has no value")
        written[level] = matches[-1]
    if question.type == DATE:
        return _fitting([{level: _date(raw) for level, raw in written.items()}], question)
    return _fitting(_meanings({level: _amount(raw) for level, raw in written.items()}, question.unit), question)


def _date(raw: str) -> float:
    match = re.search(r"\d{4}-\d{2}-\d{2}", raw)
    if not match:
        raise ExtractionError("a percentile is not a date")
    return datetime.strptime(match.group(0), "%Y-%m-%d").replace(tzinfo=UTC).timestamp()


def _amount(raw: str) -> tuple[float, float]:
    """The number and the scale written behind it: 72 and 1,000 for "72 thousand"."""
    match = _AMOUNT.search(re.sub(r"[,$€£¥₹]", "", raw.translate(_DASHES)))
    if not match:
        raise ExtractionError("a percentile is not a number")
    return float(match[1]), _SCALE[(match[2] or match[3] or match[4] or "one").lower()]


def _meanings(written: dict[float, tuple[float, float]], unit: str) -> list[dict[float, float]]:
    """What the numbers can mean in the question's units, the plain reading first. All are read in the same way."""
    match = _UNIT_SCALE.search(unit)
    one = _SCALE[(match[1] or match[2]).lower()] if match else 1.0  # 1,000 if the unit is "thousand jobs"
    ways = (
        lambda number, scale: number * scale / one if scale > 1 else number,  # "72 thousand" is 72 thousand jobs
        lambda number, scale: number,  # the word repeats a unit that this code does not know, such as "mb/d"
        lambda number, scale: number * scale / one,  # written out in full: "72,000"
    )
    return [{level: way(*amount) for level, amount in written.items()} for way in ways]


def _fitting(meanings: list[dict[float, float]], question: Question) -> dict[float, float]:
    """The first meaning that has about the size of the question's range, because a wrong one is a thousand times off.

    A forecast may lie past an open end, and a date as far as it likes. It counts as unreadable only if no meaning is
    near the range in size, or if its middle is far past a closed end.
    """
    if question.lower is None or question.upper is None:
        return meanings[0]
    values = next((values for values in meanings if not _off(values[50], question, PICK)), meanings[0])
    place = float(numeric.to_grid([values[50]], question)[0])
    below, above = not question.open_lower and place < -PAST, not question.open_upper and place > 1 + PAST
    if below or above or _off(values[50], question, REFUSE):
        raise ExtractionError("the percentiles do not fit the question's range")
    return values


def _off(middle: float, question: Question, times: float) -> bool:
    """Whether a number is that many times bigger than the ends of the range, or smaller if zero is not in it."""
    if question.type == DATE or middle == 0:
        return False
    small, big = sorted((abs(question.lower), abs(question.upper)))
    return abs(middle) > times * big or (question.lower * question.upper > 0 and abs(middle) * times < small)
