"""Closed Polymarket questions for replays: what was open on a past day, and what the market said then.

Metaculus shows the answer to an old question only to a bot that forecast it, so a new bot has to practise on questions
from elsewhere. A round is a day in the past, for example `polymarket-2026-12-08`. It holds questions that were open on
that day and due to end within about two weeks, like a MiniBench round, whatever happened to them later. So neither the
choice of the questions nor the moment gives an outcome away.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import requests

from forecast_bot.questions import BINARY, Question, parse_time

log = logging.getLogger(__name__)

EVENTS = "https://gamma-api.polymarket.com/events"
PRICES = "https://clob.polymarket.com/prices-history"
NAME = re.compile(r"polymarket-(\d{4}-\d{2}-\d{2})")
PAGE = 100
MOST_EVENTS = 3000
OPEN_BEFORE = timedelta(days=1)  # so long before the moment a question must have been open
SOONEST, LATEST = timedelta(days=2), timedelta(days=18)  # when it was due to end, counted from the moment
SMALLEST_VOLUME = 20_000  # dollars; a thin market says little
UNSURE = (0.04, 0.96)  # prices outside this leave nothing to forecast
TRIES_PER_EVENT = 3
# Kinds of question that the bot tournaments don't ask, or that repeat every hour or day.
LEFT_OUT = {
    "sports", "games", "esports", "soccer", "nba", "nfl", "mlb", "nhl", "tennis", "cricket", "mma", "golf", "chess",
    "up-or-down", "crypto-prices", "recurring", "5m", "15m", "1h", "4h", "hourly", "daily", "daily-close",
    "mention-markets", "mentions", "tweets-markets", "tweet-markets", "weather", "daily-temperature",
}  # fmt: skip


def day_of(name: str) -> date | None:
    """The day that a round's name stands for, or None if it is no Polymarket round."""
    found = NAME.fullmatch(name.strip())
    return date.fromisoformat(found.group(1)) if found else None


def round_questions(session: requests.Session, day: date, count: int, skip: int = 0) -> list[Question]:
    """Up to `count` questions of one round, one from each event, always in the same mixed order."""
    moment = datetime(day.year, day.month, day.day, 15, tzinfo=UTC)
    seen: Counter = Counter()
    events = [event for event in _events(session, moment) if _wanted(event, seen)]
    events.sort(key=lambda event: hashlib.sha256(str(event.get("id")).encode()).hexdigest())
    found: list[Question] = []
    for event in events:
        if len(found) >= skip + count:
            break
        question = _question(session, event, moment)
        if question:
            found.append(question)
    log.info("%d events were open on %s, %d of a kind the bot is asked about", sum(seen.values()), day, len(events))
    return found[skip:]


def _events(session: requests.Session, moment: datetime) -> Iterator[dict]:
    window = {
        "closed": "true", "order": "volume", "ascending": "false", "limit": PAGE,
        "end_date_min": f"{moment + SOONEST:%Y-%m-%dT%H:%M:%SZ}",
        "end_date_max": f"{moment + LATEST:%Y-%m-%dT%H:%M:%SZ}",
    }  # fmt: skip
    for offset in range(0, MOST_EVENTS, PAGE):
        response = session.get(EVENTS, params={**window, "offset": offset}, timeout=30)
        if response.status_code >= 400 and offset:  # past the last page that the service allows
            return
        response.raise_for_status()
        page = response.json()
        yield from page
        if len(page) < PAGE:
            return


def _wanted(event: dict, seen: Counter) -> bool:
    tags = {str(tag.get("slug") or "").lower() for tag in event.get("tags") or [] if isinstance(tag, dict)}
    wanted = not tags & LEFT_OUT
    seen[wanted] += 1
    return wanted


def _question(session: requests.Session, event: dict, moment: datetime) -> Question | None:
    """One question of the event whose outcome was in doubt at the moment, chosen by a fixed order and not by eye."""
    able = [(market, result) for market in event.get("markets") or [] if (result := _result(market, moment))]
    able.sort(key=lambda pair: hashlib.sha256(str(pair[0].get("id")).encode()).hexdigest())
    for market, result in able[:TRIES_PER_EVENT]:
        price = _price(session, _list(market.get("clobTokenIds"))[0], moment)
        if price is None or not UNSURE[0] <= price <= UNSURE[1]:
            continue
        return Question(
            post_id=0,
            question_id=int(market["id"]),
            type=BINARY,
            title=" ".join(str(market["question"]).split()),
            url=f"https://polymarket.com/event/{event.get('slug', '')}",
            resolution_criteria=str(market.get("description") or event.get("description") or "").strip(),
            open_time=moment,
            close_time=parse_time(market["endDate"]),
            resolution=result,
            tournament=f"polymarket-{moment:%Y-%m-%d}",
            crowd=(1.0 - price, price),
        )
    return None


def _result(market: dict, moment: datetime) -> str | None:
    """ "yes" or "no" for a question that was open at the moment, has a clear outcome and was traded enough."""
    try:
        start, due = parse_time(market.get("startDate")), parse_time(market.get("endDate"))
        ended = parse_time(re.sub(r"([+-]\d{2})$", r"\1:00", str(market.get("closedTime") or "")))
        prices = [float(price) for price in _list(market.get("outcomePrices"))]
        volume = float(market.get("volumeNum") or market.get("volume") or 0)
    except (TypeError, ValueError):
        return None
    if _list(market.get("outcomes")) != ["Yes", "No"] or sorted(prices) != [0.0, 1.0]:
        return None
    if not start or not due or not _list(market.get("clobTokenIds")) or not str(market.get("id", "")).isdigit():
        return None
    if start > moment - OPEN_BEFORE or not moment + SOONEST <= due <= moment + LATEST or volume < SMALLEST_VOLUME:
        return None
    if ended is None or ended <= moment:  # decided already, or nobody knows when
        return None
    return "yes" if prices[0] == 1.0 else "no"


def _price(session: requests.Session, token: str, moment: datetime) -> float | None:
    """The last price of Yes before the moment."""
    end = int(moment.timestamp())
    params = {"market": token, "startTs": end - 86_400, "endTs": end, "fidelity": 60}
    response = session.get(PRICES, params=params, timeout=30)
    if response.status_code >= 400:
        return None
    history = (response.json() or {}).get("history") or []
    before = [point for point in history if point.get("t", end + 1) <= end]
    return float(before[-1]["p"]) if before else None


def _list(value: object) -> list:
    """The service sends its lists as text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []
