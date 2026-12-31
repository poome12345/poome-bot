"""Free research. Every source is optional: one that fails or is late is left out and never stops a forecast."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests

from forecast_bot.llm import RateLimiter
from forecast_bot.logs import describe
from forecast_bot.questions import CONTINUOUS, Question
from forecast_bot.websearch import (
    COPY_SECONDS,
    SKIP_HOSTS,
    SNIPPET_CHARS,
    USER_AGENT,
    Hit,
    PageFetcher,
    SearchUnavailable,
)

log = logging.getLogger(__name__)

# What a source is. The order is the order of the reading prompt, so the last ones go first when it is too long.
NAMED = "Page the question names"
PAGE = "Web page"
NEWS = "News article"
HEADLINE = "Headline"
MARKET = "Market price"
SERIES = "Economic series"
ENCYCLOPEDIA = "Encyclopedia"
RESULT = "Search result"
SHOWN_CHARS = {
    NAMED: 4000, PAGE: 3000, NEWS: 1200, HEADLINE: 0, MARKET: 200, SERIES: 900, ENCYCLOPEDIA: 1200, RESULT: 300,
}  # fmt: skip

HELD_CHARS = 60_000  # how much of a page is kept, so that quotes can be checked against more than the model saw
PROMPT_CHARS = 70_000
FIRST_SECONDS = 120.0  # the longest the first search may take, whatever a source does
SEARCH_SECONDS = 40.0
PAGE_SECONDS = 40.0
NAMED_PAGES = 3
FIRST_PAGES = 3
FOLLOW_PAGES = 5
NEWS_ITEMS = 10
NEWS_LOOKBACK_DAYS = 30
GOOGLE_NEWS = "https://news.google.com/rss/search"
WIKIPEDIA = "https://en.wikipedia.org/w/api.php"
_URL = re.compile(r"https?://[^\s)\]>\"']+")
# A replay is measured against the price on a prediction market, so a page that quotes one would tell the bot the answer
# to the comparison. Many sites do nothing else than copy these prices.
_MARKET_PAGE = re.compile(
    r"polymarket|kalshi|manifold\.markets|metaculus|//(?:www\.)?poly(?:forecast|insider|says)|traders currently imply",
    re.IGNORECASE,
)
_STOPWORDS = set(
    "a an the of in on at by for to from will be is are was were and or than more less before after "
    "any with this that what which who how many much does do did between".split()
)


@dataclass(frozen=True)
class Source:
    kind: str
    title: str
    url: str = ""
    date: str = ""
    text: str = ""


def gather(jobs: Iterable[tuple[str, Callable]], seconds: float) -> list:
    """Run every job in a thread of its own and return the results in order, with None for one that failed or is late.

    The threads are daemons, so a source that never answers can't keep the program alive.
    """
    jobs = list(jobs)
    results: list = [None] * len(jobs)

    def work(index: int, name: str, job: Callable) -> None:
        try:
            results[index] = job()
        except SearchUnavailable:
            pass  # its failed start is in the log already
        except Exception as error:
            log.info("%s gave nothing: %s", name, describe(error))

    threads = [threading.Thread(target=work, args=(i, *job), daemon=True) for i, job in enumerate(jobs)]
    deadline = time.monotonic() + seconds
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return list(results)


class Tally:
    """What worked in a run, in numbers that are safe to publish. A source that is dead for weeks shows up here."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._asked: Counter = Counter()
        self._gave: Counter = Counter()
        self._pages: Counter = Counter()

    def source(self, name: str, found: object) -> None:
        with self._lock:
            self._asked[name] += 1
            self._gave[name] += bool(found)

    def page(self, how: str) -> None:
        with self._lock:
            self._pages[how] += 1

    def pages(self, how: str) -> int:
        with self._lock:
            return self._pages[how]

    def lines(self) -> list[str]:
        with self._lock:
            sources = ", ".join(f"{name} {self._gave[name]} of {asked}" for name, asked in self._asked.items())
            pages = ", ".join(f"{self._pages[how]} {how}" for how in (DIRECT, COPY, UNREAD))
            lines = [f"Searches that found something: {sources}."] if sources else []
            return lines + ([f"Web pages: {pages}."] if self._pages else [])


DIRECT, COPY, UNREAD = "read directly", "read through Keenable", "not readable"


class AskNews:
    """AskNews, when its keys exist. Its free plan takes one call every ten seconds."""

    def __init__(self, client_id: str, secret: str) -> None:
        from asknews_sdk import AskNewsSDK

        self.sdk = AskNewsSDK(client_id=client_id, client_secret=secret, scopes={"news"})
        self.limiter = RateLimiter(rpm=5)

    def latest(self, query: str) -> list[Source]:
        return self._search(query=query, n_articles=8, strategy="latest news")

    def archive(self, query: str, until: datetime | None = None) -> list[Source]:
        end = int(until.timestamp()) if until else None
        return self._search(query=query, n_articles=10, historical=True, method="nl", end_timestamp=end)

    def _search(self, **request) -> list[Source]:
        self.limiter.wait()
        found = self.sdk.news.search_news(return_type="dicts", **request).as_dicts or []
        return [Source(NEWS, a.eng_title, str(a.article_url), f"{a.pub_date:%Y-%m-%d}", a.summary) for a in found]


class Researcher:
    """`first` looks everywhere at once for one question; `follow` runs the searches that a model asked for.

    With `as_of` set (replays) only pages and news dated before that day are read, so no source can show the outcome.
    A replay sees less than the live bot: not the page a question names, no market prices and no data series.
    """

    def __init__(
        self,
        session: requests.Session,
        engines: Iterable = (),
        asknews: AskNews | None = None,
        fred_api_key: str = "",
        fetcher: PageFetcher | None = None,
        reader=None,
    ) -> None:
        self.session = session
        self.engines = list(engines)
        self.asknews = asknews
        self.fred_api_key = fred_api_key
        self.fetcher = fetcher or PageFetcher(session)
        self.reader = reader  # reads the pages that the fetcher could not
        self.tally = Tally()

    def report(self) -> list[str]:
        return self.tally.lines()

    def has_news(self, today: datetime) -> bool:
        """Whether Google News answers this machine. It refuses some of GitHub's, for as long as they run."""
        try:
            return bool(self._headlines("economy", None, today))
        except Exception as error:
            log.info("Google News: %s", describe(error))
            return False

    def _all(self, jobs: list[tuple[str, Callable]], seconds: float) -> list:
        """`gather`, with a note of which source found something."""
        results = gather(jobs, seconds)
        for (name, _), result in zip(jobs, results, strict=True):
            self.tally.source(name, result)
        return results

    def first(self, question: Question, as_of: datetime | None, today: datetime) -> list[Source]:
        jobs = [("Google News", lambda: self._headlines(question.title, as_of, today))]
        if self.asknews:
            jobs.append(("AskNews archive", lambda: self.asknews.archive(question.title, as_of)))
        if as_of is not None:
            jobs.append(("Web archive", lambda: self._archive(web_queries(question.title, today), FIRST_PAGES, as_of)))
        else:
            jobs += [
                ("The pages the question names", lambda: self._named_pages(question)),
                ("Web search", lambda: self._search(web_queries(question.title, today), FIRST_PAGES)),
                ("Wikipedia", lambda: self._wikipedia(question)),
                ("Manifold", lambda: self._manifold(question)),
                ("Polymarket", lambda: self._polymarket(question)),
            ]
            if self.asknews:
                jobs.append(("AskNews", lambda: self.asknews.latest(question.title)))
            if self.fred_api_key and question.type in CONTINUOUS:
                jobs.append(("FRED", lambda: self._fred(question)))
        return _joined(self._all(jobs, FIRST_SECONDS))

    def follow(
        self, searches: Iterable[str], pages: Iterable[str], as_of: datetime | None, today: datetime
    ) -> list[Source]:
        searches = list(searches)
        pages = [url for url in pages if not any(name in host(url) for name in SKIP_HOSTS)]  # it shows what others say
        if as_of is not None:
            jobs = [("Web archive", lambda: self._archive(searches, FOLLOW_PAGES, as_of))] if searches else []
            jobs += [("Google News", lambda q=query: self._headlines(q, as_of, today)) for query in searches]
            return _joined(self._all(jobs, SEARCH_SECONDS + 5))
        jobs = [("Web search", lambda: self._search(searches, FOLLOW_PAGES))] if searches else []
        if pages:
            jobs.append(("Planned pages", lambda: self._read([Hit(url, url, "", "") for url in pages])))
        return _joined(self._all(jobs, SEARCH_SECONDS + PAGE_SECONDS + COPY_SECONDS))

    def _search(self, queries: list[str], page_count: int) -> list[Source]:
        """Every query on every engine, merged, with the best pages read in full."""
        jobs = [(engine.name, lambda e=engine, q=query: e.search(q)) for query in queries for engine in self.engines]
        hits = _merged(self._all(jobs, SEARCH_SECONDS))
        pages = self._read(hits[: page_count + 2])[:page_count]  # two spare ones for pages that refuse
        read = {page.url for page in pages}
        return pages + [Source(RESULT, h.title, h.url, h.published, h.snippet) for h in hits if h.url not in read][:30]

    def _archive(self, queries: list[str], page_count: int, as_of: datetime) -> list[Source]:
        """The same for a replay: extracts of pages from before `as_of`, because the pages themselves show today."""
        able = [engine for engine in self.engines if hasattr(engine, "archive")]
        jobs = [(engine.name, lambda e=engine, q=query: e.archive(q, as_of)) for query in queries for engine in able]
        found = _merged(self._all(jobs, SEARCH_SECONDS))
        hits = [hit for hit in found if not _MARKET_PAGE.search(f"{hit.title} {hit.url} {hit.snippet}")]
        return [
            Source(PAGE, hit.title, hit.url, hit.published, hit.snippet)
            if rank < page_count
            else Source(RESULT, hit.title, hit.url, hit.published, hit.snippet[:SNIPPET_CHARS])
            for rank, hit in enumerate(hits[: page_count + 30])
        ]

    def _read(self, hits: list[Hit], kind: str = PAGE) -> list[Source]:
        """The pages as text. What a site refuses to this bot is asked from Keenable, which reads pages as a service."""
        texts = gather([("A page", lambda url=hit.url: self.fetcher.text(url)) for hit in hits], PAGE_SECONDS)
        copies = self._copies([hit.url for hit, text in zip(hits, texts, strict=True) if not text])
        pages = []
        for hit, text in zip(hits, texts, strict=True):
            copy = copies.get(hit.url, "")
            self.tally.page(DIRECT if text else COPY if copy else UNREAD)
            if text or copy:
                pages.append(Source(kind, hit.title, hit.url, hit.published, (text or copy)[:HELD_CHARS]))
        return pages

    def _copies(self, urls: list[str]) -> dict[str, str]:
        if not self.reader or not urls:
            return {}
        public = [url for url in urls if self._is_public(url)]  # a private address is nobody else's business
        return gather([(self.reader.name, lambda: self.reader.texts(public))], COPY_SECONDS + 5)[0] or {}

    def _is_public(self, url: str) -> bool:
        try:
            self.fetcher.check_public(url)
        except (OSError, ValueError):
            return False
        return True

    def _named_pages(self, question: Question) -> list[Source]:
        text = " ".join((question.resolution_criteria, question.fine_print, question.description))
        urls = [url.rstrip(".,;") for url in _URL.findall(text) if not any(h in url for h in SKIP_HOSTS)]
        return self._read([Hit(url, url, "", "") for url in list(dict.fromkeys(urls))[:NAMED_PAGES]], NAMED)

    def _headlines(self, query: str, as_of: datetime | None, today: datetime) -> list[Source]:
        """Recent headlines from Google News RSS (no key). With `as_of` it only sees what came before that day."""
        words = f"{keywords(query, 8)} after:{today - timedelta(days=NEWS_LOOKBACK_DAYS):%Y-%m-%d}"
        if as_of is not None:
            words += f" before:{as_of:%Y-%m-%d}"
        for attempt in (1, 2):  # a shared runner address is sometimes rate limited for a moment
            response = self.session.get(
                GOOGLE_NEWS,
                params={"q": words, "hl": "en-US", "gl": "US", "ceid": "US:en"},
                timeout=20,
                headers={"User-Agent": USER_AGENT},
            )
            if response.status_code not in (429, 503) or attempt == 2:
                break
            time.sleep(4)
        response.raise_for_status()
        found = headlines_from_rss(response.text, NEWS_ITEMS)
        if as_of is None:
            return found
        # The feed's own date filter works by the day, so the last day before `as_of` is checked again here.
        return [h for h in found if h.date and h.date < f"{as_of:%Y-%m-%d}" and not _MARKET_PAGE.search(h.title)]

    def _wikipedia(self, question: Question) -> list[Source]:
        response = self.session.get(
            WIKIPEDIA,
            params={
                "action": "query", "generator": "search", "gsrsearch": keywords(question.title, 8), "gsrlimit": 2,
                "prop": "extracts", "exintro": 1, "explaintext": 1, "exchars": 1200, "format": "json",
            },
            timeout=20,
            headers={"User-Agent": USER_AGENT},
        )  # fmt: skip
        response.raise_for_status()
        pages = sorted((response.json().get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
        base = "https://en.wikipedia.org/?curid="
        return [
            Source(ENCYCLOPEDIA, page["title"], f"{base}{page.get('pageid', '')}", "", page["extract"].strip())
            for page in pages
            if page.get("extract")
        ]

    def _manifold(self, question: Question) -> list[Source]:
        response = self.session.get(
            "https://api.manifold.markets/v0/search-markets",
            params={"term": keywords(question.title), "filter": "open", "contractType": "BINARY", "limit": 5},
            timeout=20,
        )
        response.raise_for_status()
        return [
            Source(MARKET, f"Manifold: {m['question']}", m.get("url", ""), "", f"Yes {m['probability']:.0%}")
            for m in response.json()
            if "probability" in m
        ]

    def _polymarket(self, question: Question) -> list[Source]:
        response = self.session.get(
            "https://gamma-api.polymarket.com/public-search",
            params={"q": keywords(question.title), "limit_per_type": 5},
            timeout=20,
        )
        response.raise_for_status()
        found = []
        for event in response.json().get("events") or []:
            url = f"https://polymarket.com/event/{event['slug']}" if event.get("slug") else ""
            for market in event.get("markets") or []:
                prices = json.loads(market.get("outcomePrices") or "[]")
                if prices and not market.get("closed"):
                    title = f"Polymarket: {market.get('question')}"
                    found.append(Source(MARKET, title, url, "", f"Yes {float(prices[0]):.0%}"))
        return found[:5]

    def _fred(self, question: Question) -> list[Source]:
        base = "https://api.stlouisfed.org/fred"
        common = {"api_key": self.fred_api_key, "file_type": "json"}
        search = {"search_text": keywords(question.title), "limit": 2, "order_by": "popularity"}
        listed = self.session.get(f"{base}/series/search", params={**common, **search}, timeout=20).json()
        found = []
        for series in listed.get("seriess", []):
            wanted = {"series_id": series["id"], "sort_order": "desc", "limit": 12}
            rows = self.session.get(f"{base}/series/observations", params={**common, **wanted}, timeout=20).json()
            values = ", ".join(f"{row['date']}: {row['value']}" for row in rows.get("observations", []))
            title = f"{series['id']} ({series['title']}, {series.get('units', '')})"
            found.append(Source(SERIES, title, f"https://fred.stlouisfed.org/series/{series['id']}", "", values))
        return found


def _merged(lists: list) -> list[Hit]:
    """The results of several searches in one list, taken in turn so that every search contributes."""
    lists = [hits for hits in lists if hits]
    merged: dict[str, Hit] = {}
    for rank in range(max(map(len, lists), default=0)):
        for hits in lists:
            if rank < len(hits):
                merged.setdefault(hits[rank].url.split("#")[0], hits[rank])
    return list(merged.values())


def _joined(lists: list) -> list[Source]:
    """One list without repeats: the first source with an address or a title wins."""
    found: dict[str, Source] = {}
    for source in (source for sources in lists for source in sources or []):
        found.setdefault(source.url.split("#")[0] or source.title.lower(), source)
    return list(found.values())


def keywords(title: str, count: int = 6) -> str:
    words = [w for w in re.findall(r"[\w'-]+", title) if w.lower() not in _STOPWORDS and not w.isdigit()]
    return " ".join(words[:count])


def web_queries(title: str, today: datetime) -> list[str]:
    """Three searches: the key words, the key words with the month (for the latest news), the full title."""
    queries = [keywords(title, 10), f"{keywords(title, 6)} latest news {today:%B %Y}", " ".join(title.split()[:16])]
    return list(dict.fromkeys(q for q in queries if q.strip()))


def headlines_from_rss(xml_text: str, count: int) -> list[Source]:
    """Google News titles already end with the outlet. Their links are long redirects, so they are left out."""
    found = []
    for item in ET.fromstring(xml_text).iter("item"):
        title, published = (item.findtext("title") or "").strip(), item.findtext("pubDate")
        try:
            day = f"{parsedate_to_datetime(published):%Y-%m-%d}" if published else ""
        except (TypeError, ValueError):
            day = ""
        if title:
            found.append(Source(HEADLINE, title, "", day))
        if len(found) == count:
            break
    return found


def excerpt(text: str, words: str, size: int) -> str:
    """The start of a long text and the part of it that has the most of the given words."""
    if len(text) <= size:
        return text
    head, window = size // 3, size - size // 3 - 5
    wanted = {word.lower() for word in words.split() if len(word) > 2}
    step = max(window // 2, 1)
    starts = range(head, max(len(text) - window // 2, head + 1), step)

    def score(start: int) -> int:
        part = text[start : start + window].lower()
        return sum(min(part.count(word), 3) for word in wanted)

    best = max(starts, key=score)  # the earliest of equals
    return f"{text[:head]} ... {text[best : best + window]}"


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def outlet(source: Source) -> str:
    """The site a source is from. A headline has no address, but Google News ends its title with the paper's name."""
    if source.url:
        return host(source.url)
    return source.title.rpartition(" - ")[2].strip()[:40] if " - " in source.title else ""


def age(day: str, today: datetime) -> str:
    """How long ago a day was. Models are bad at this sum, and it decides what a piece of news is worth."""
    try:
        days = (today.date() - date.fromisoformat(day)).days
    except ValueError:
        return ""
    if days == 0:
        return "today"
    count = f"{abs(days)} day{'' if abs(days) == 1 else 's'}"
    return f"{count} ago" if days > 0 else f"in {count}"


def render(sources: list[Source], question: Question, limit: int = PROMPT_CHARS, today: datetime | None = None) -> str:
    """The sources as a prompt shows them, the most useful kinds first, up to `limit` characters."""
    order = list(SHOWN_CHARS)
    words, blocks, used = keywords(question.title, 12), [], 0
    for source in sorted(sources, key=lambda s: order.index(s.kind)):
        day = source.date or "undated"
        if today and (how_old := age(source.date, today)):
            day += f", {how_old}"
        heading = " | ".join(part for part in (source.kind, day, source.title, source.url) if part)
        block = f"{heading}\n{excerpt(source.text, words, SHOWN_CHARS[source.kind])}".strip()
        if used + len(block) > limit:
            continue
        blocks.append(block)
        used += len(block) + 2
    return "\n\n".join(blocks) or "(no research available)"
