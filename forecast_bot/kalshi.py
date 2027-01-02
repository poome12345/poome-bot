"""Questions from Kalshi for the bootcamps, of every type and on anything from jobless claims to film awards.

Kalshi is a public market, and its data needs no key. It lists the kind of thing that a real round asks about: figures
that come out on a set day, weather, awards, matches. As with Polymarket, a question is shown as it stood at one moment
in the past, and the prices of that moment are the yardstick.

Kalshi only has yes/no markets, but it groups them. Where they rule each other out, the group is a multiple-choice
question. Where they ask "above 3 inches?", "above 4 inches?", it is a question for a number, and the prices say how
likely the market found each size.

Which questions fit is decided by the day on which a market was expected to end, never by the day on which it did. One
that ended early did so because something had happened, and that would give the answer away.

`fresh` asks about what is open today. Nobody knows these answers yet, so the bot can search as it does in a round. How
far its forecast is from the price tells at once how good it is, and two versions can be compared without any outcome.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import re
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta

import numpy as np
import requests

from forecast_bot import numeric
from forecast_bot.polymarket import LATEST, OPEN_BEFORE, SHARED_WORDS, SOONEST, UNSURE, words_of
from forecast_bot.prompts import PERCENTILES
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, NUMERIC, Question, parse_time

log = logging.getLogger(__name__)

API = "https://external-api.kalshi.com/trade-api/v2"
PAGE = "https://kalshi.com/events"
TOPICS = {
    "Economics": "economy", "Companies": "economy", "Politics": "politics", "World": "politics",
    "Science and Technology": "science", "Health": "science", "Entertainment": "culture", "Social": "culture",
    "Climate and Weather": "weather", "Sports": "sports",
}  # fmt: skip
YES_NO, CHOICE, NUMBER = "yes/no", "choice", "number"
BUSY = (429, 500, 502, 503, 504)
WAITS = (1, 2, 4, 8, 16, 30, 60)  # seconds before another try, because only a few requests a second are allowed
AT_ONCE = 40  # events or markets in one request
AHEAD = timedelta(days=10)  # from the question to its answer in a real round
PRICE_AGE = timedelta(days=3)  # an older price says that nobody traded
WIDEST = 0.10  # dollars between the best offers; further apart they say little
SMALLEST_VOLUME = 1_000  # contracts, for all markets of an event together
FEWEST_OPTIONS, MOST_OPTIONS = 3, 8  # a real question has few, so the least likely ones of a long list become one
ADDS_UP = (0.8, 1.3)  # the prices of all options together; further from 1 they can't all be meant
FEWEST_STEPS = 4  # prices at different sizes, before they say something about a number
MIDDLE = (0.35, 0.65)  # the steps must reach from below the first to above the second chance, or the middle is unknown
MARGIN = 0.5  # the range of a number goes so much of the steps' width beyond them, on each side
TRIES = 5  # markets of one event whose price is looked at
MOST_ALIKE = 4  # questions about one thing, such as the prizes of one evening
FROM_ONE_EVENT = {"weather": 3}  # questions; weather has few events, but each of them asks about many cities
MIX = {NUMBER: 3, YES_NO: 2, CHOICE: 1}  # of each topic, because about half of a real round asks for a number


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


def number(session: requests.Session, ticker: str, moment: datetime) -> Question | None:
    """An event that asks the same about different sizes, as one question for the number itself."""
    event, markets = _event(session, ticker)
    able = _open_then(markets, moment)
    return _steps(event, able, _prices(session, able, moment), moment)


def fresh(session: requests.Session, moment: datetime, count: int) -> list[Question]:
    """Questions that are open at this moment: the first of each kind, then the second of each, and so on."""
    sizes = {f"{form}, {topic}": size for form, size in MIX.items() for topic in sorted(set(TOPICS.values()))}
    drawn = draw(session, [moment], sizes, decided=False)
    places = sorted((at, place, kind) for place, kind in enumerate(drawn) for at in range(len(drawn[kind])))
    found = []
    for at, _, kind in places:
        _, ticker, *market = drawn[kind][at]
        event, markets = _event(session, ticker)
        able = [one for one in _open_then(markets, moment, decided=False) if not market or one["ticker"] in market]
        prices = _prices(session, able, moment)
        if market:
            question = _asked(event, able[0], prices[market[0]], moment) if prices else None
        else:
            question = (_options if kind.startswith(CHOICE) else _steps)(event, able, prices, moment, decided=False)
        if question:
            named = f"fresh: {kind}, round {moment:%Y-%m-%d}"
            found.append(replace(question, resolve_time=question.close_time, tournament=named))
        if len(found) == count:
            break
    log.info("fresh: %d questions of %d kinds", len(found), len({question.tournament for question in found}))
    return found


def draw(
    session: requests.Session, moments: list[datetime], sizes: dict[str, int], decided: bool = True
) -> dict[str, list[list[str]]]:
    """For each kind the day and the tickers of fitting questions, in a mixed order that nobody chose.

    `sizes` says how many of each kind are wanted, for example {"yes/no, weather": 20}. An event is asked as it stood
    at one of the moments, as near to ten days before its end as it was open. With `decided` its outcome is known.
    """
    topics = {one["ticker"]: topic for name, topic in TOPICS.items() for one in _series(session, name)}
    listed: dict[str, list[str]] = {}
    for event in _events(session, min(moments)):
        if topic := topics.get(event.get("series_ticker")):
            listed.setdefault(topic, []).append(event["event_ticker"])
    drawn: dict[str, list[list[str]]] = {kind: [] for kind in sizes}
    for topic, tickers in listed.items():
        why: Counter = Counter()
        wanted = {form: sizes.get(f"{form}, {topic}", 0) for form in (NUMBER, CHOICE, YES_NO)}
        found: dict[str, list[list[str]]] = {form: [] for form in wanted}
        seen: list[set[str]] = []
        for event, markets in _with_markets(session, sorted(set(tickers), key=_lot)):
            if all(len(found[form]) >= size for form, size in wanted.items()):
                break
            fits = [(moment, able) for moment in moments if (able := _open_then(markets, moment, decided))]
            moment, able = min(fits, key=lambda pair: abs(_end(pair[1]) - pair[0] - AHEAD), default=(moments[0], []))
            if not able or sum(_volume(one) for one in able) < SMALLEST_VOLUME:
                why["hardly traded" if able else "not open then, or due at another time"] += 1
                continue
            words = words_of(f"{event.get('title')} {able[0].get('title')}")
            if sum(len(words & other) >= SHARED_WORDS for other in seen) >= MOST_ALIKE:
                why["too much like two others"] += 1
                continue
            form, new = _fitting(session, event, able, moment, wanted, found, FROM_ONE_EVENT.get(topic, 1), decided)
            if new:
                found[form] += [[f"{moment:%Y-%m-%d}", *tickers_of] for tickers_of in new]
                seen.append(words)
            else:
                why[form] += 1
        for form, entries in found.items():
            if wanted[form]:
                drawn[f"{form}, {topic}"] = entries[: wanted[form]]
        log.info(
            "%s: %d events listed, %s found; left out: %s", topic, len(tickers),
            {form: len(entries) for form, entries in found.items()}, dict(why),
        )  # fmt: skip
    return drawn


def _fitting(session, event, able, moment, wanted, found, most: int, decided: bool) -> tuple[str, list[list[str]]]:
    """What an event gives, by lot and not by eye: itself as a number or a choice, or some of its markets.

    Without anything it says why.
    """
    open_to = [form for form, size in wanted.items() if len(found[form]) < size]
    ticker, prices = event["event_ticker"], {}
    if event.get("mutually_exclusive") and len(able) >= FEWEST_OPTIONS:
        if CHOICE not in open_to:
            return "enough choices", []
        prices = _prices(session, able, moment)
        return (CHOICE, [[ticker]]) if _options(event, able, prices, moment, decided) else ("no fair choice", [])
    if NUMBER in open_to and len(_sizes(able)) >= FEWEST_STEPS:
        prices = _prices(session, able, moment)
        if _steps(event, able, prices, moment, decided):
            return NUMBER, [[ticker]]
    if YES_NO not in open_to:
        return "enough yes/no", []
    tried = sorted(able, key=lambda one: _lot(one["ticker"]))[: TRIES * most]
    prices = prices or _prices(session, tried, moment)
    unsure = [one["ticker"] for one in tried if UNSURE[0] <= prices.get(one["ticker"], 0.0) <= UNSURE[1]]
    return (YES_NO, [[ticker, one] for one in unsure[:most]]) if unsure else ("as good as settled, or no price", [])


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


def _open_then(markets: list[dict], moment: datetime, decided: bool = True) -> list[dict]:
    """The markets that were open then and expected to end in the two weeks after it, if their outcome is known, or
    without `decided` those that are still open."""
    found = []
    for market in markets:
        start, end, due = (
            parse_time(market.get(name)) for name in ("open_time", "close_time", "expected_expiration_time")
        )
        if not start or not end or not due or (market.get("result") or "") not in (("yes", "no") if decided else ("",)):
            continue
        if start <= moment - OPEN_BEFORE and end > moment and moment + SOONEST <= due <= moment + LATEST:
            found.append(market)
    return found


def _end(markets: list[dict]) -> datetime:
    return max(parse_time(market["expected_expiration_time"]) for market in markets)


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
    try:  # the archive has another name for the same thing
        bid, ask = (
            float(newest[side]["close" if "close" in newest[side] else "close_dollars"])
            for side in ("yes_bid", "yes_ask")
        )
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
        resolution=market.get("result") or None,
        crowd=(1.0 - price, price),
    )


def _options(
    event: dict, able: list[dict], prices: dict[str, float], moment: datetime, decided: bool = True
) -> Question | None:
    """The event as one question, or None if its options or prices don't make a fair one."""
    names = [_plain(market.get("yes_sub_title")) for market in able]
    won = [name for name, market in zip(names, able, strict=True) if market.get("result") == "yes"]
    if len(names) < FEWEST_OPTIONS or len(set(names)) < len(names) or "" in names or len(won) != int(decided):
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
        won = [name if name in kept else rest for name in won]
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
        close_time=_end(able),
        resolution=won[0] if won else None,
        crowd=tuple(share / whole for share in shares),
    )


def _sizes(able: list[dict]) -> list[tuple[float, dict]]:
    """The markets that ask whether a number is above some size, by that size."""
    rising = [one for one in able if str(one.get("strike_type")).startswith("greater")]
    return sorted(
        ((float(one["floor_strike"]), one) for one in rising if one.get("floor_strike") is not None),
        key=lambda pair: pair[0],
    )


def _steps(
    event: dict, able: list[dict], prices: dict[str, float], moment: datetime, decided: bool = True
) -> Question | None:
    """The event as a question for a number, or None if its sizes, prices or outcome don't make a fair one."""
    sizes = _sizes(able)
    answer = _reached(event, sizes) if decided else None
    if decided and answer is None:
        return None
    known = [(size, 1.0 - prices[one["ticker"]]) for size, one in sizes if one["ticker"] in prices]
    if len(known) < FEWEST_STEPS or len({size for size, _ in known}) < len(known):
        return None
    below = np.maximum.accumulate([chance for _, chance in known])  # the chance that the number is not above each size
    if below[0] > MIDDLE[0] or below[-1] < MIDDLE[1]:
        return None
    first, last = known[0][0], known[-1][0]
    low, high = first - MARGIN * (last - first), last + MARGIN * (last - first)
    if first >= 0:
        low = max(low, 0.0)
    question = Question(
        post_id=0,
        question_id=_number(f"{event['event_ticker']} number"),
        type=NUMERIC,
        title=f"{_title(event)} What will the number be?",
        url=f"{PAGE}/{event['event_ticker']}",
        resolution_criteria=(
            "This question resolves as the number itself. What counts is the same as in this rule about one size: "
            f"{_rules(sizes[0][1])}"
        ),
        unit=_unit(*sizes[0]),
        lower=low,
        upper=high,
        open_lower=low > 0 or first < 0,
        open_upper=True,
        open_time=moment,
        close_time=_end([one for _, one in sizes]),
        resolution=repr(answer) if decided else None,
    )
    chances = [0.0, *np.clip(below, 0.001, 0.999), 1.0]
    spots = [low, *(size for size, _ in known), high]
    rising = np.asarray(chances) + 1e-9 * np.arange(len(chances))  # where no size in between had any chance
    levels = {level: float(np.interp(level / 100.0, rising, spots)) for level in PERCENTILES}
    return replace(question, crowd=tuple(numeric.from_percentiles(levels, question)))


def _reached(event: dict, sizes: list[tuple[float, dict]]) -> float | None:
    """The number that it came to, or None if the markets don't say it clearly."""
    said = {_figure(one.get("expiration_value")) for _, one in sizes}
    answer = said.pop() if said != {None} and len(said) == 1 else _count(event, sizes)
    if answer is None or any(
        (answer >= size if one["strike_type"] == "greater_or_equal" else answer > size) != (one["result"] == "yes")
        for size, one in sizes
    ):  # some values are words, or in another unit than the sizes
        return None
    return answer


def _count(event: dict, sizes: list[tuple[float, dict]]) -> float | None:
    """How many it were, where only the steps say so: at least 6 came true, and at least 7 did not."""
    if not re.search(r"(?i)how many|number of|category", str(event.get("title"))):
        return None
    for (size, one), (above, other) in itertools.pairwise(sizes):
        if one["result"] == "yes" and other["result"] == "no":
            whole = above - size == 1 and size == int(size)
            return (size if one["strike_type"] == "greater_or_equal" else above) if whole else None
    return None


def _figure(text) -> float | None:
    """The number in "$3.47", "1,234" or "87%", or None if there is more to it."""
    bare = re.sub(r"[\s$,%]|inches|degrees|°", "", str(text or ""))
    try:
        return float(bare)
    except ValueError:
        return None


def _unit(size: float, market: dict) -> str:
    """What the sizes are counted in, from a label such as "Above 3 inches", "At least $64" or "Above 20K"."""
    label = _plain(market.get("yes_sub_title"))
    shown = _figure((re.findall(r"-?\d[\d,]*\.?\d*", label) or [""])[0])
    if shown is not None and abs(size) >= 900 * abs(shown):  # the size is written out: 20000 and not 20
        label = re.sub(r"(?i)(?<=\d)\s*(k|m|b|t|thousand|million|billion|trillion)\b", "", label)
    rest = re.sub(r"(?i)\b(above|over|at least|more than|or more|or above)\b|[-+\d.,$%]", " ", label)
    return " ".join(filter(None, ("dollars" if "$" in label else "", "percent" if "%" in label else "", _plain(rest))))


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
