"""Whether a price can get there in time. That is a sum, and language models are bad at sums."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from statistics import NormalDist

from forecast_bot.facts import Fact

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
CLOSE_ENOUGH = 0.005  # a value counts as quoted if a checked quote has a number this near to it


def chance(now: float, needed: float, daily: float, days: int, up: bool, any_time: bool) -> float:
    """The chance to touch a level within some days, or to end beyond it, for something that moves as it usually does.

    `daily` is the size of a usual day's move as a share. The moves are taken as independent and as likely up as down.
    """
    distance = math.log(needed / now) * (1 if up else -1) / (daily * math.sqrt(days))
    beyond = 1 - NormalDist().cdf(distance)
    return min(1.0, 2 * beyond) if any_time else beyond


def worked_out(raw: object, facts: list[Fact], today: datetime) -> str:
    """The needed move and its chance in words, from the numbers a model filled in. Nothing if they make no sense.

    The newest value must stand in a checked quote. The days are counted from the day of that quote, because an old
    price has had more time to move.
    """
    if not isinstance(raw, dict):
        return ""
    try:
        now, needed, percent = (_number(raw.get(key)) for key in ("now", "needed", "usual_daily_percent"))
        last = date.fromisoformat(str(raw.get("last_day")))
    except ValueError:
        return ""
    direction = str(raw.get("direction")).strip().lower()
    if not (now > 0 and 1 / 3 < needed / now < 3 and 0.05 <= percent <= 30 and direction in ("up", "down")):
        return ""
    quoted = next((fact for fact in facts if _has(fact.quote, now)), None)
    if quoted is None or last < today.date():
        return ""
    up, any_time = direction == "up", raw.get("any_time") is not False
    if any_time and (needed <= now if up else needed >= now):
        return ""  # it is there already, so there is nothing to work out
    start = _day(quoted.date, today.date())
    days = _days(start, last, weekends=raw.get("weekends") is True)
    share = chance(now, needed, percent / 100, days, up, any_time)
    aim = "gets there at any time" if any_time else f"ends at or {'above' if up else 'below'} {needed:,g}"
    return (
        f"From {now:,g} (on {start}) to {needed:,g} is a move of {needed / now - 1:+.1%}, with {days} trading "
        f"day{'' if days == 1 else 's'} for it. If a usual day moves it by {percent:g}%, the chance that it {aim} is "
        f"{'under 1%' if share < 0.01 else 'over 99%' if share > 0.99 else f'about {share:.0%}'}. Everyone who trades "
        "it has read the news too, so only move far from this for a reason that the price can't know yet."
    )


def _number(value: object) -> float:
    number = float(str(value).replace(",", "").strip(" $€£%"))
    if not math.isfinite(number):
        raise ValueError("not a number")
    return number


def _has(quote: str, value: float) -> bool:
    return any(abs(_number(text) / value - 1) <= CLOSE_ENOUGH for text in _NUMBER.findall(quote))


def _day(text: str, today: date) -> date:
    try:
        return min(date.fromisoformat(text), today)
    except ValueError:
        return today


def _days(start: date, last: date, weekends: bool) -> int:
    """The days after `start` up to `last` on which it trades, at least one."""
    days = (start + timedelta(days=n) for n in range(1, (last - start).days + 1))
    return max(1, sum(weekends or day.weekday() < 5 for day in days))
