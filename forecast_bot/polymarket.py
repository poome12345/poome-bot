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
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta

import requests

from forecast_bot.questions import BINARY, Question, parse_time

log = logging.getLogger(__name__)

EVENTS = "https://gamma-api.polymarket.com/events"
MARKETS = "https://gamma-api.polymarket.com/markets"
PRICES = "https://data-api.polymarket.com/v2/prices-history"
NAME = re.compile(r"polymarket-(\d{4}-\d{2}-\d{2})")
PAGE = 100
MOST_EVENTS = 2000  # for each subject; the service stops a little later by itself
SUBJECTS = (
    "politics", "geopolitics", "world", "elections", "economy", "finance", "business", "tech", "ai", "science",
    "culture", "crypto",
)  # fmt: skip
OPEN_BEFORE = timedelta(days=1)  # so long before the moment a question must have been open
SOONEST, LATEST = timedelta(days=2), timedelta(days=18)  # when it was due to end, counted from the moment
SMALLEST_VOLUME = 10_000  # dollars; a thin market says little
SETTLED = 0.99  # the final price of the answer that turned out right
UNSURE = (0.04, 0.96)  # prices outside this leave nothing to forecast
TRIES_PER_EVENT = 3
MOST_ALIKE = 2  # questions about the same thing; more of them would all be right or wrong together
SHARED_WORDS = 3  # so many words in common make two questions alike
_PLAIN = set(
    "will the next most least more than before after between with from into over under above below there exactly "
    "january february march april june july august september october november december".split()
)
OLDEST_PRICE = 3 * 86_400  # seconds; an older price says that nobody traded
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


def moment_of(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 15, tzinfo=UTC)


def round_questions(
    session: requests.Session,
    day: date,
    count: int,
    skip: int = 0,
    before: Iterable[Question] = (),
    volume: float = SMALLEST_VOLUME,
) -> list[Question]:
    """Up to `count` questions of one round, one from each event, always in the same mixed order.

    `before` holds questions of other rounds. Their events are left out, and they count as alike. `volume` is the least
    that must have been traded.
    """
    moment, before = moment_of(day), list(before)
    why: Counter = Counter()  # why events and questions were left out, for the log
    events = [event for event in _events(session, moment) if _wanted(event, why)]
    events.sort(key=lambda event: hashlib.sha256(str(event.get("id")).encode()).hexdigest())
    found: list[Question] = []
    asked = {str(question.question_id) for question in before}
    topics = [_words_of(question.title) for question in before]
    for event in events:
        if len(found) >= skip + count:
            break
        if any(str(market.get("id")) in asked for market in event.get("markets") or []):
            why["events asked on another day"] += 1
            continue
        if sum(len(_topic(event) & other) >= SHARED_WORDS for other in topics) >= MOST_ALIKE:
            why["events too much like two others"] += 1
            continue
        question = _question(session, event, moment, why, volume)
        if question:
            found.append(question)
            topics.append(_topic(event) | _words_of(question.title))
    log.info("%s: %d events of a kind the bot is asked about; left out: %s", day, len(events), _words(why))
    return found[skip:]


def _topic(event: dict) -> set[str]:
    """The words that say what an event is about: those of its title and of its first question."""
    markets = event.get("markets") or [{}]
    return _words_of(f"{event.get('title') or ''} {markets[0].get('question') or ''}")


def _words_of(text: str) -> set[str]:
    return {word for word in re.findall(r"[^\W\d_]{4,}", text.lower()) if word not in _PLAIN}


def _words(why: Counter) -> str:
    return ", ".join(f"{count} {reason}" for reason, count in why.most_common()) or "nothing"


def _events(session: requests.Session, moment: datetime) -> Iterator[dict]:
    """Every event of the chosen subjects that was due to end in the weeks after the moment, once."""
    window = {
        "closed": "true", "order": "volume", "ascending": "false", "limit": PAGE,
        "end_date_min": f"{moment + SOONEST:%Y-%m-%dT%H:%M:%SZ}",
        "end_date_max": f"{moment + LATEST:%Y-%m-%dT%H:%M:%SZ}",
    }  # fmt: skip
    known = set()
    for subject in SUBJECTS:
        for offset in range(0, MOST_EVENTS, PAGE):
            response = session.get(EVENTS, params={**window, "tag_slug": subject, "offset": offset}, timeout=30)
            if response.status_code >= 400 and offset:  # past the last page that the service allows
                break
            response.raise_for_status()
            page = response.json()
            yield from (event for event in page if event.get("id") not in known)
            known |= {event.get("id") for event in page}
            if len(page) < PAGE:
                break


def _wanted(event: dict, why: Counter) -> bool:
    tags = [str(tag.get("slug") or "").lower() for tag in event.get("tags") or [] if isinstance(tag, dict)]
    other = next((tag for tag in tags if tag in LEFT_OUT), None)
    if other:
        why[f"events tagged {other}"] += 1
    return not other


def _question(session: requests.Session, event: dict, moment: datetime, why: Counter, volume: float) -> Question | None:
    """One question of the event whose outcome was in doubt at the moment, chosen by a fixed order and not by eye."""
    able = []
    for market in event.get("markets") or []:
        try:
            able.append((market, _result(market, moment, volume)))
        except Unfit as reason:
            why[str(reason)] += 1
    able.sort(key=lambda pair: hashlib.sha256(str(pair[0].get("id")).encode()).hexdigest())
    for market, result in able[:TRIES_PER_EVENT]:
        price = _price(session, _list(market.get("clobTokenIds"))[0], moment)
        if price is None or not UNSURE[0] <= price <= UNSURE[1]:
            why["without a price" if price is None else "as good as settled"] += 1
            continue
        return _built(market, event, moment, result, price)
    return None


def _built(market: dict, event: dict, moment: datetime, result: str, price: float) -> Question:
    rules = str(market.get("description") or event.get("description") or "").strip()
    born = parse_time(market["startDate"])  # many rules only count what happens after the "market creation"
    return Question(
        post_id=0,
        question_id=int(market["id"]),
        type=BINARY,
        title=" ".join(str(market["question"]).split()),
        url=_address(event),
        resolution_criteria=f"{rules}\n\nThis question was created on {born:%B} {born.day}, {born.year}.".strip(),
        open_time=moment,
        close_time=parse_time(market["endDate"]),
        resolution=result,
        tournament=f"polymarket-{moment:%Y-%m-%d}",
        crowd=(1.0 - price, price) if _traded(market) >= SMALLEST_VOLUME else None,  # a thin market is no yardstick
    )


def _traded(market: dict) -> float:
    return float(market.get("volumeNum") or market.get("volume") or 0)


def _address(event: dict) -> str:
    return f"https://polymarket.com/event/{event.get('slug', '')}"


def by_number(session: requests.Session, number: str, day: date) -> Question | None:
    """One question of an earlier draw, as it stood on that day. None if the service no longer has it like that."""
    response = session.get(f"{MARKETS}/{number}", timeout=30)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    market, moment = response.json(), moment_of(day)
    try:
        result = _result(market, moment)
    except Unfit:
        return None
    price = _price(session, _list(market.get("clobTokenIds"))[0], moment)
    if price is None:
        return None
    return _built(market, (market.get("events") or [market])[0], moment, result, price)


class Unfit(ValueError):
    """Why a question can't be used."""


def _result(market: dict, moment: datetime, least: float = 0.0) -> str:
    """ "yes" or "no" for a question that was open at the moment, has a clear outcome and was traded enough."""
    try:
        start, due = parse_time(market.get("startDate")), parse_time(market.get("endDate"))
        ended = parse_time(re.sub(r"([+-]\d{2})$", r"\1:00", str(market.get("closedTime") or "")))
        prices = [float(price) for price in _list(market.get("outcomePrices"))]
        volume = _traded(market)
    except (TypeError, ValueError):
        raise Unfit("unreadable") from None
    if _list(market.get("outcomes")) != ["Yes", "No"] or len(prices) != 2:
        raise Unfit("not yes or no")
    if max(prices) < SETTLED or min(prices) > 1 - SETTLED:
        raise Unfit("without a clear answer")
    if not _list(market.get("clobTokenIds")) or not str(market.get("id", "")).isdigit():
        raise Unfit("without an id")
    if not start or start > moment - OPEN_BEFORE:
        raise Unfit("opened too late")
    if not due or not moment + SOONEST <= due <= moment + LATEST:
        raise Unfit("due outside the two weeks")
    if not ended or ended <= moment:
        raise Unfit("decided before that day")
    if volume < least:
        raise Unfit("hardly traded")
    return "yes" if prices[0] >= SETTLED else "no"


def _price(session: requests.Session, token: str, moment: datetime) -> float | None:
    """The last price of Yes at the moment."""
    asked = int(moment.timestamp())
    for wait in (0, 5):  # the service asks a busy client to come back
        time.sleep(wait)
        response = session.get(PRICES, params={"token_id": token, "as_of": asked}, timeout=30)
        if response.status_code not in (429, 503):
            break
    points = (response.json() or {}).get("data") if response.status_code < 400 else None
    if not points or not asked - OLDEST_PRICE <= points[-1]["timestamp"] <= asked:
        return None
    return float(points[-1]["price"])


def _list(value: object) -> list:
    """The service sends its lists as text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []
