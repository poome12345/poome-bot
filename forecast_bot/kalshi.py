"""Questions from Kalshi for the bootcamps: yes/no and multiple choice, on anything from jobless claims to film awards.

Kalshi is a public market, and its data needs no key. It lists the kind of thing that a real round asks about: figures
that come out on a set day, weather, awards, matches. As with Polymarket, a question is shown as it stood at one moment
in the past, and the prices of that moment are the yardstick.

Which questions fit is decided by the day on which a market was expected to end, never by the day on which it did. One
that ended early did so because something had happened, and that would give the answer away.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timedelta

import requests

from forecast_bot.polymarket import LATEST, MOST_ALIKE, OPEN_BEFORE, SHARED_WORDS, SOONEST, UNSURE, words_of
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question, parse_time

log = logging.getLogger(__name__)

API = "https://external-api.kalshi.com/trade-api/v2"
PAGE = "https://kalshi.com/events"
TOPICS = {
    "Economics": "economy", "Companies": "economy", "Politics": "politics", "Elections": "politics",
    "World": "politics", "Science and Technology": "science", "Health": "science", "Entertainment": "culture",
    "Social": "culture", "Climate and Weather": "weather", "Sports": "sports",
}  # fmt: skip
YES_NO, CHOICE = "yes/no", "choice"
BUSY = (429, 500, 502, 503, 504)
WAITS = (1, 2, 4, 8, 16, 30, 60)  # seconds before another try, because only a few requests a second are allowed
AT_ONCE = 40  # events or markets in one request
PRICE_AGE = timedelta(days=3)  # an older price says that nobody traded
WIDEST = 0.10  # dollars between the best offers; further apart they say little
SMALLEST_VOLUME = 1_000  # contracts, for all markets of an event together
FEWEST_OPTIONS, MOST_OPTIONS = 3, 8  # a real question has few, so the least likely ones of a long list become one
ADDS_UP = (0.8, 1.3)  # the prices of all options together; further from 1 they can't all be meant
TRIES = 5  # markets of one event whose price is looked at
FROM_ONE_EVENT = {"weather": 3}  # questions; weather has few events, but each of them asks about many cities


def yes_no(session: requests.Session, ticker: str, market: str, moment: datetime) -> Question | None:
    """One market of an event, as it stood at that moment. None if the service no longer has it like that."""
    event, markets = _event(session, ticker)
    able = [one for one in _open_then(markets, moment) if one["ticker"] == market]
    price = _prices(session, able, moment).get(market)
    return _asked(event, able[0], price, moment) if price is not None else None


def choice(session: requests.Session, ticker: str, moment: datetime) -> Question | None:
    """A whole event whose markets rule each other out, as one question with several options."""
    event, markets = _event(session, ticker)
    able = _open_then(markets, moment)
    return _options(event, able, _prices(session, able, moment), moment)


def draw(session: requests.Session, moment: datetime, sizes: dict[str, int]) -> dict[str, list[list[str]]]:
    """For each kind the tickers of fitting questions, in a mixed order that nobody chose.

    `sizes` says how many of each kind are wanted, for example {"yes/no, weather": 20}.
    """
    topics = {one["ticker"]: topic for name, topic in TOPICS.items() for one in _series(session, name)}
    listed: dict[str, list[str]] = {}
    for event in _events(session, moment):
        if topic := topics.get(event.get("series_ticker")):
            listed.setdefault(topic, []).append(event["event_ticker"])
    drawn: dict[str, list[list[str]]] = {kind: [] for kind in sizes}
    for topic, tickers in listed.items():
        why: Counter = Counter()
        wanted = {form: sizes.get(f"{form}, {topic}", 0) for form in (YES_NO, CHOICE)}
        found: dict[str, list[list[str]]] = {form: [] for form in wanted}
        seen: list[set[str]] = []
        for event, markets in _with_markets(session, sorted(set(tickers), key=_lot)):
            if all(len(found[form]) >= size for form, size in wanted.items()):
                break
            able = _open_then(markets, moment)
            if not able or sum(_volume(one) for one in able) < SMALLEST_VOLUME:
                why["hardly traded" if able else "not open then, or due at another time"] += 1
                continue
            words = words_of(f"{event.get('title')} {able[0].get('title')}")
            if sum(len(words & other) >= SHARED_WORDS for other in seen) >= MOST_ALIKE:
                why["too much like two others"] += 1
                continue
            form = CHOICE if event.get("mutually_exclusive") and len(markets) >= FEWEST_OPTIONS else YES_NO
            if len(found[form]) >= wanted[form]:
                why[f"enough of {form}"] += 1
                continue
            new = _fitting(session, event, able, moment, form, FROM_ONE_EVENT.get(topic, 1))
            if not new:
                why["without a fair price, or as good as settled"] += 1
                continue
            found[form] += new
            seen.append(words)
        for form, tickers_of in found.items():
            if wanted[form]:
                drawn[f"{form}, {topic}"] = tickers_of[: wanted[form]]
        log.info(
            "%s: %d events listed, %s found; left out: %s", topic, len(tickers),
            {form: len(entries) for form, entries in found.items()}, dict(why),
        )  # fmt: skip
    return drawn


def _fitting(session, event: dict, able: list[dict], moment: datetime, form: str, most: int) -> list[list[str]]:
    """What an event gives: itself as a choice, or some of its markets, by lot and not by eye."""
    ticker = event["event_ticker"]
    if form == CHOICE:
        return [[ticker]] if _options(event, able, _prices(session, able, moment), moment) else []
    tried = sorted(able, key=lambda one: _lot(one["ticker"]))[: TRIES * most]
    prices = _prices(session, tried, moment)
    unsure = [one["ticker"] for one in tried if UNSURE[0] <= prices.get(one["ticker"], 0.0) <= UNSURE[1]]
    return [[ticker, market] for market in unsure[:most]]


def _lot(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _get(session: requests.Session, path: str, **params) -> dict:
    for wait in (*WAITS, None):
        response = session.get(f"{API}{path}", params=params, timeout=60)
        if response.status_code not in BUSY or wait is None:
            break
        time.sleep(wait)
    response.raise_for_status()
    return response.json()


def _series(session: requests.Session, category: str) -> list[dict]:
    return _get(session, "/series", category=category).get("series") or []


def _events(session: requests.Session, moment: datetime) -> Iterator[dict]:
    """Every event that still had an open market then, without its markets. Also the ones that are open today:
    a market of theirs may have ended, and leaving them out would favour the events in which something happened."""
    cursor = ""
    while True:
        page = _get(session, "/events", min_close_ts=int(moment.timestamp()), limit=200, cursor=cursor)
        yield from page.get("events") or []
        cursor = page.get("cursor") or ""
        if not cursor:
            return


def _with_markets(session: requests.Session, tickers: list[str]) -> Iterator[tuple[dict, list[dict]]]:
    """These events in this order, each with its markets."""
    for start in range(0, len(tickers), AT_ONCE):
        part = tickers[start : start + AT_ONCE]
        page = _get(session, "/events", tickers=",".join(part), with_nested_markets="true", limit=200)
        found = {event["event_ticker"]: event for event in page.get("events") or []}
        for ticker in part:
            if event := found.get(ticker):
                yield event, event.get("markets") or _archived(session, ticker)


def _event(session: requests.Session, ticker: str) -> tuple[dict, list[dict]]:
    """An event with all its markets, also those that have moved to the archive since."""
    event = _get(session, f"/events/{ticker}", with_nested_markets="true")["event"]
    live = event.get("markets") or []
    known = {market["ticker"] for market in live}
    return event, [*live, *(old for old in _archived(session, ticker) if old["ticker"] not in known)]


def _archived(session: requests.Session, ticker: str) -> list[dict]:
    """The markets of an event that were decided more than about five weeks ago."""
    found = _get(session, "/historical/markets", event_ticker=ticker, limit=1000).get("markets") or []
    return [{**market, "archived": True} for market in found]


def _open_then(markets: list[dict], moment: datetime) -> list[dict]:
    """The markets that were open then and expected to end in the two weeks after it, if their outcome is known."""
    found = []
    for market in markets:
        start, end, due = (
            parse_time(market.get(name)) for name in ("open_time", "close_time", "expected_expiration_time")
        )
        if not start or not end or not due or market.get("result") not in ("yes", "no"):
            continue
        if start <= moment - OPEN_BEFORE and end > moment and moment + SOONEST <= due <= moment + LATEST:
            found.append(market)
    return found


def _volume(market: dict) -> float:
    return float(market.get("volume_fp") or market.get("volume") or 0)


def _prices(session: requests.Session, markets: list[dict], moment: datetime) -> dict[str, float]:
    """For each market the chance that its price gave at that moment, where the offers were close to each other."""
    window = {
        "start_ts": int((moment - PRICE_AGE).timestamp()), "end_ts": int(moment.timestamp()), "period_interval": 60,
    }  # fmt: skip
    candles: dict[str, list[dict]] = {}
    live = [market["ticker"] for market in markets if not market.get("archived")]
    for start in range(0, len(live), AT_ONCE):
        part = ",".join(live[start : start + AT_ONCE])
        for one in _get(session, "/markets/candlesticks", market_tickers=part, **window).get("markets") or []:
            candles[one["market_ticker"]] = one.get("candlesticks") or []
    for market in markets:
        if market.get("archived"):
            path = f"/historical/markets/{market['ticker']}/candlesticks"
            candles[market["ticker"]] = _get(session, path, **window).get("candlesticks") or []
    found = {ticker: _middle(hours) for ticker, hours in candles.items()}
    return {ticker: price for ticker, price in found.items() if price is not None}


def _middle(hours: list[dict]) -> float | None:
    """The middle between the best offers at the end of the newest hour."""
    if not hours:
        return None
    newest = max(hours, key=lambda hour: hour["end_period_ts"])
    try:
        bid, ask = (float(newest[side]["close_dollars"]) for side in ("yes_bid", "yes_ask"))
    except (KeyError, TypeError, ValueError):
        return None
    return (bid + ask) / 2 if 0 <= bid <= ask and ask - bid <= WIDEST else None


def _asked(event: dict, market: dict, price: float, moment: datetime) -> Question:
    title = _plain(market.get("title"))
    if not title.endswith("?"):  # "Celta Vigo wins"
        title = f"{_title(event)}: {_plain(market.get('yes_sub_title')) or title}?"
    return Question(
        post_id=0,
        question_id=_number(market["ticker"]),
        type=BINARY,
        title=title,
        url=f"{PAGE}/{event['event_ticker']}",
        resolution_criteria=_rules(market),
        open_time=moment,
        close_time=parse_time(market["expected_expiration_time"]),
        resolution=market["result"],
        crowd=(1.0 - price, price),
    )


def _options(event: dict, able: list[dict], prices: dict[str, float], moment: datetime) -> Question | None:
    """The event as one question, or None if its options or prices don't make a fair one."""
    names = [_plain(market.get("yes_sub_title")) for market in able]
    won = [name for name, market in zip(names, able, strict=True) if market["result"] == "yes"]
    if len(names) < FEWEST_OPTIONS or len(set(names)) < len(names) or "" in names or len(won) != 1:
        return None
    price = {name: prices.get(market["ticker"]) for name, market in zip(names, able, strict=True)}
    kept = names
    if len(names) > MOST_OPTIONS:  # by the prices of that day, which everybody could see
        likely = sorted(names, key=lambda name: -(price[name] or 0.0))[: MOST_OPTIONS - 1]
        kept = [name for name in names if name in likely]
    if any(price[name] is None for name in kept):
        return None
    shares = [price[name] for name in kept]
    if len(kept) < len(names):
        rest = "Other" if "other" not in {name.casefold() for name in kept} else "Any other"
        others = sum(price[name] or 0.0 for name in names if name not in kept)
        shares, kept = [*shares, max(others, 1.0 - sum(shares), 0.01)], [*kept, rest]
        won = won if won[0] in kept else [rest]
    whole = sum(shares)
    if not ADDS_UP[0] <= whole <= ADDS_UP[1] or max(shares) / whole > UNSURE[1]:
        return None
    first = able[names.index(kept[0])]
    return Question(
        post_id=0,
        question_id=_number(event["event_ticker"]),
        type=MULTIPLE_CHOICE,
        title=_title(event),
        url=f"{PAGE}/{event['event_ticker']}",
        resolution_criteria=f'Exactly one option comes true. The rule for "{kept[0]}", as an example: {_rules(first)}',
        options=tuple(kept),
        open_time=moment,
        close_time=max(parse_time(market["expected_expiration_time"]) for market in able),
        resolution=won[0],
        crowd=tuple(share / whole for share in shares),
    )


def _title(event: dict) -> str:
    """The event's title, with the day or month it is about if that stands in the line below it."""
    title, below = _plain(event.get("title")), _plain(event.get("sub_title"))
    dated = any(sign.isdigit() for sign in below) and below.casefold() not in title.casefold()
    return f"{title} ({below})" if dated else title


def _rules(market: dict) -> str:
    return "\n\n".join(part.strip() for part in (market.get("rules_primary"), market.get("rules_secondary")) if part)


def _plain(text) -> str:
    return " ".join(str(text or "").split())


def _number(ticker: str) -> int:
    return int(_lot(ticker)[:12], 16)
