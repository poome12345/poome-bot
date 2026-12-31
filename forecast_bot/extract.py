"""Reading forecast values out of model text."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from forecast_bot.prompts import PERCENTILES
from forecast_bot.questions import DATE, Question

_NUMBER = r"-?\d+(?:\.\d+)?"
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9, "t": 1e12, "trillion": 1e12}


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
    found = {}
    for level in PERCENTILES:
        pattern = rf"percentile\s*{re.escape(f'{level:g}')}\s*:\s*([^\n]+)"
        matches = re.findall(pattern, text, flags=re.IGNORECASE)
        if not matches:
            raise ExtractionError("a percentile has no value")
        found[level] = _value(matches[-1], question)
    return found


def _value(raw: str, question: Question) -> float:
    raw = raw.strip().strip("*").strip()
    if question.type == DATE:
        match = re.search(r"\d{4}-\d{2}-\d{2}", raw)
        if not match:
            raise ExtractionError("a percentile is not a date")
        return datetime.strptime(match.group(0), "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
    cleaned = raw.replace(",", "").replace("$", "")
    # A one-letter scale must touch the number ("12k"), so "12 m" stays twelve metres.
    match = re.search(rf"({_NUMBER})(?:\s*(trillion|billion|million|thousand)|([kmbt]))?\b", cleaned, re.IGNORECASE)
    if not match:
        raise ExtractionError("a percentile is not a number")
    suffix = (match.group(2) or match.group(3) or "").lower()
    return float(match.group(1)) * _SCALE.get(suffix, 1.0)
