"""Two free search engines, a page reader that refuses private addresses, and a second reader for pages that say no.

SearXNG (AGPL-3.0) runs as its own container and is only called over HTTP, so none of its code is part of this package.
The Keenable client follows integrations/keenable_searcher.py of metac-bot-template (MIT, Copyright (c) 2024 Metaculus).
"""

from __future__ import annotations

import atexit
import ipaddress
import logging
import re
import secrets
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

from forecast_bot.logs import SafeError, describe

log = logging.getLogger(__name__)

# Pinned by digest so a new upstream release cannot change what the bot runs.
SEARXNG_IMAGE = "searxng/searxng@sha256:12a3ae4fb007c08a874606c05d9ba6d1a54e071c7dd1774c7929b3a4e53c8464"
SETTINGS_FILE = Path(__file__).with_name("searxng_settings.yml")
STARTUP_SECONDS = 60.0
SEARCH_SECONDS = 25.0
HITS_PER_QUERY = 8
SNIPPET_CHARS = 300
MAX_REDIRECTS = 4
MAX_PAGE_BYTES = 2_000_000
PAGE_SECONDS = 30.0  # for one page, redirects and all
TEXT_TYPES = ("text/html", "text/plain", "application/xhtml", "application/json", "text/csv")
USER_AGENT = "Mozilla/5.0 (compatible; forecast-bot research fetcher)"
SKIP_HOSTS = ("metaculus.com",)
KEENABLE = "https://api.keenable.ai/v1/search"
KEENABLE_PAGES = "https://api.keenable.ai/v1/fetch"
COPY_PAGES = 10  # the most pages in one request; without a key the service takes no more
COPY_CHARS = 60_000
COPY_HOURS = 24  # an older stored copy is read again by the service first
COPY_SECONDS = 35.0
ARCHIVE_CHARS = 3000  # how much of a page an archive search returns
_DATE_FIELDS = ("publishedDate", "published_date", "published_at", "published", "date")


class SearchUnavailable(SafeError):
    """The search engine can't be used in this run. The log says so once, when its start fails."""


class BlockedAddress(ValueError):
    """The URL points at something that is not a public web address."""


@dataclass(frozen=True)
class Hit:
    title: str
    url: str
    snippet: str
    published: str  # YYYY-MM-DD, or "" when the engine gave no date


def _clean(text: object, limit: int) -> str:
    line = " ".join(text.split()) if isinstance(text, str) else ""
    return line[:limit]


def parse_hits(payload: object, limit: int, chars: int = SNIPPET_CHARS) -> list[Hit]:
    """Results from either engine's JSON answer. Anything that is not a result with an http(s) address is dropped."""
    results = payload.get("results") if isinstance(payload, dict) else None
    hits = []
    for item in results if isinstance(results, list) else []:
        url = item.get("url") if isinstance(item, dict) else None
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https"):
            continue
        if any(host in (urlsplit(url).hostname or "") for host in SKIP_HOSTS):  # the platform itself is no evidence
            continue
        text = next((item[key] for key in ("content", "description", "snippet") if item.get(key)), "")
        dates = (str(item.get(key) or "")[:10] for key in _DATE_FIELDS)
        date = next((day for day in dates if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)), "")
        hits.append(Hit(_clean(item.get("title"), 160) or url, url, _clean(text, chars), date))
        if len(hits) == limit:
            break
    return hits


class KeenableRefused(SafeError):
    """Keenable answered with an error. The message holds the status only."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


class _KeenableClient:
    def __init__(self, session: requests.Session, api_key: str = "") -> None:
        self.session = session
        self.api_key = api_key

    def _ask(self, address: str, body: dict, seconds: float) -> object:
        response = self.session.post(
            address if self.api_key else f"{address}/public",
            json=body,
            headers={"X-Keenable-Title": "forecast-bot", **({"X-API-Key": self.api_key} if self.api_key else {})},
            timeout=seconds,
            allow_redirects=False,  # a redirect must not carry the key to another site
        )
        if response.status_code >= 300:
            raise KeenableRefused(response.status_code)
        return response.json()


class Keenable(_KeenableClient):
    """Web search over HTTP. It works without a key; a free key raises the limits."""

    name = "Keenable"
    past_index = True  # until the service says that its index can't be searched as it was at a past moment

    def search(self, query: str, limit: int = HITS_PER_QUERY) -> list[Hit]:
        return parse_hits(self._ask(KEENABLE, {"query": query, "max_results": limit}, SEARCH_SECONDS), limit)

    def archive(self, query: str, until: datetime, limit: int = HITS_PER_QUERY) -> list[Hit]:
        """What this search would have found at `until`, with a long extract of each page. For replays.

        Only pages published on an earlier day come back. The service's own cards are left out, because they show
        today's prices and facts.
        """
        moment = f"{until.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"
        body = {
            "query": query, "max_results": limit, "published_before": moment,
            "snippet_max_length": ARCHIVE_CHARS, "disable_cards": True,
        }  # fmt: skip
        try:
            answer = self._ask(KEENABLE, body | {self._bound(): moment}, SEARCH_SECONDS)
        except KeenableRefused as refusal:
            if refusal.status not in (400, 402, 403) or not self.past_index:
                raise
            self.past_index = False
            log.warning("Keenable can't search its index as it was (HTTP %d); using its date filters", refusal.status)
            answer = self._ask(KEENABLE, body | {self._bound(): moment}, SEARCH_SECONDS)
        hits = parse_hits(answer, limit, ARCHIVE_CHARS)
        return [hit for hit in hits if hit.published and hit.published < f"{until.astimezone(UTC):%Y-%m-%d}"]

    def _bound(self) -> str:
        return "query_time" if self.past_index else "acquired_before"


class KeenableReader(_KeenableClient):
    """Page text from Keenable, for pages that a direct request could not read.

    Many sites refuse every request from GitHub's computers. The bot takes that no and never pretends to be a browser.
    Keenable reads pages for AI agents as a service, and says so when a site refuses it too.
    """

    name = "Keenable's page reader"

    def texts(self, urls: list[str]) -> dict[str, str]:
        """The text of every page it could read, under the address that was asked for."""
        urls = list(dict.fromkeys(urls))[:COPY_PAGES]
        if not urls:
            return {}
        body = {"urls": urls, "content": {"max_chars": COPY_CHARS}, "retrieval": {"max_age_hours": COPY_HOURS}}
        answer = self._ask(KEENABLE_PAGES, body, COPY_SECONDS)
        results = answer.get("results") if isinstance(answer, dict) else None
        if not isinstance(results, list) or len(results) != len(urls):  # they come in the order of the request
            return {}
        found = {}
        for url, item in zip(urls, results, strict=True):
            text = item.get("content") if isinstance(item, dict) and item.get("status") == "ok" else None
            if isinstance(text, str) and text.strip():
                note = "(an older copy of this page) " if item.get("stale") else ""
                found[url] = note + re.sub(r"\s+", " ", unescape(text)).strip()
        return found


class Searxng:
    name = "SearXNG"

    def __init__(self, service: SearxngService, session: requests.Session) -> None:
        self.service = service
        self.session = session
        self._places = threading.Semaphore(4)  # more at once and the engines behind it start to refuse

    def search(self, query: str, limit: int = HITS_PER_QUERY) -> list[Hit]:
        with self._places:
            response = self.session.get(
                f"{self.service.base_url()}/search",
                params={"q": query, "format": "json", "language": "en"},
                timeout=SEARCH_SECONDS,
                allow_redirects=False,  # SearXNG answers a "!!" query with a redirect to another site
            )
        response.raise_for_status()
        return parse_hits(response.json(), limit)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class SearxngService:
    """A SearXNG instance, started on the first search so that a run with nothing to forecast never starts it.

    With `url` set, that instance is used as it is (a local one, for example). Otherwise Docker starts the
    pinned image, published on loopback only. A failed start is remembered, so one run never retries it.
    """

    def __init__(
        self,
        url: str = "",
        image: str = SEARXNG_IMAGE,
        startup_seconds: float = STARTUP_SECONDS,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._url = url.rstrip("/")
        self.image = image
        self.startup_seconds = startup_seconds
        self._run = run
        self._session = session or requests.Session()
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._failure = ""
        self._container = ""

    def base_url(self) -> str:
        with self._lock:
            if self._url:
                return self._url
            if self._failure:
                raise SearchUnavailable(self._failure)
            started = self._clock()
            try:
                self._url = self._start()
            except Exception as error:
                self._failure = f"SearXNG did not start: {describe(error)}"
                log.warning(self._failure)
                self._stop()
                raise SearchUnavailable(self._failure) from error
            log.info("SearXNG ready after %.1f s", self._clock() - started)
            return self._url

    def _start(self) -> str:
        port = _free_port()
        self._container = f"forecast-bot-searxng-{secrets.token_hex(4)}"
        command = [
            "docker", "run", "-d", "--rm", "--name", self._container,
            "-p", f"127.0.0.1:{port}:8080",
            "-e", f"SEARXNG_SECRET={secrets.token_hex(32)}",
            "-v", f"{SETTINGS_FILE}:/etc/searxng/settings.yml:ro",
            self.image,
        ]  # fmt: skip
        self._run(command, check=True, capture_output=True, text=True, timeout=120)
        atexit.register(self.close)
        url = f"http://127.0.0.1:{port}"
        deadline = self._clock() + self.startup_seconds
        while self._clock() < deadline:
            try:
                if self._session.get(f"{url}/healthz", timeout=5).status_code == 200:
                    return url
            except requests.RequestException:
                pass
            self._sleep(0.5)
        raise SearchUnavailable("no answer within the start-up time")

    def close(self) -> None:
        with self._lock:
            self._stop()

    def _stop(self) -> None:
        if not self._container:
            return
        name, self._container = self._container, ""
        try:
            self._run(["docker", "stop", "-t", "2", name], capture_output=True, timeout=30)
        except Exception as error:  # the container is --rm and the runner is discarded anyway
            log.warning("the SearXNG container could not be stopped: %s", describe(error))


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def html_text(html: str) -> str:
    # Page furniture goes first, so the length limit keeps the article and not the menus.
    html = re.sub(r"(?is)<(script|style|noscript|nav|header|footer|aside|form|svg)[^>]*>.*?</\1>", " ", html)
    return re.sub(r"\s+", " ", unescape(re.sub(r"(?s)<[^>]+>", " ", html))).strip()


class PageFetcher:
    """Reads a page as text. Every address, including each redirect hop, must be public.

    The check resolves the name before the request, so a hostile DNS server that changes its answer
    between the two lookups is not covered; the bot holds no secret that a runner address could reach.
    """

    def __init__(
        self,
        session: requests.Session,
        resolve: Callable[[str], list[str]] = _resolve,
        timeout: float = 12.0,
    ) -> None:
        self.session = session
        self.resolve = resolve
        self.timeout = timeout

    def check_public(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise BlockedAddress(f"not an http(s) URL: {url[:80]}")
        if parts.port not in (None, 80, 443):
            raise BlockedAddress(f"port {parts.port} is not allowed")
        try:
            addresses = [str(ipaddress.ip_address(parts.hostname))]
        except ValueError:
            addresses = self.resolve(parts.hostname)
        if not addresses:
            raise BlockedAddress(f"{parts.hostname} did not resolve")
        for address in addresses:
            if not ipaddress.ip_address(address.split("%")[0]).is_global:
                raise BlockedAddress(f"{parts.hostname} is not a public address")

    def text(self, url: str) -> str:
        """The page as plain text, cut at a size and a time limit so that no page can hold up a run."""
        deadline = time.monotonic() + PAGE_SECONDS
        for _ in range(MAX_REDIRECTS + 1):
            if time.monotonic() > deadline:
                raise TimeoutError("page fetch ran out of time")
            self.check_public(url)
            response = self.session.get(
                url, timeout=self.timeout, headers={"User-Agent": USER_AGENT}, allow_redirects=False, stream=True
            )
            location = response.headers.get("Location")
            if response.status_code in (301, 302, 303, 307, 308) and location:
                url = urljoin(url, location)
                continue
            response.raise_for_status()
            kind = (response.headers.get("Content-Type") or "text/html").lower()
            if not kind.startswith(TEXT_TYPES):
                raise ValueError("not a text page")
            return html_text(_body(response, kind, deadline))
        raise ValueError("too many redirects")


def _body(response: requests.Response, kind: str, deadline: float) -> str:
    data = b""
    try:
        for chunk in response.iter_content(16_384):
            data += chunk
            if len(data) >= MAX_PAGE_BYTES or time.monotonic() > deadline:
                break
    finally:
        response.close()
    named = re.search(r"charset=[\"']?([\w-]+)", kind) or re.search(rb"charset=[\"']?([\w-]+)", data[:4096])
    charset = named.group(1) if named else "utf-8"
    try:
        return data.decode(charset if isinstance(charset, str) else charset.decode(), errors="replace")
    except LookupError:
        return data.decode(errors="replace")
