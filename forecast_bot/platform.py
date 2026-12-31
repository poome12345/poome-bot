"""Client for the Metaculus API.

No error raised here repeats what the server said: an answer to a refused forecast can hold the forecast itself, and
the bot's logs are public.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime

import requests

from forecast_bot.config import PRACTICE
from forecast_bot.logs import SafeError
from forecast_bot.questions import Question, parse_post, parse_time

log = logging.getLogger(__name__)

API = "https://www.metaculus.com/api"
WEB = "https://www.metaculus.com"
PAGE_SIZE = 100
MAX_PAGES = 30
RETRY_STATUSES = {429, 500, 502, 503, 504}
SAFE_STATUSES = {429, 503}  # the server refused the call before acting on it
WHOLE = {"with_cp": "true", "include_descriptions": "true"}  # Metaculus names the second one for the rules in a list


class PlatformError(SafeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Platform:
    def __init__(
        self,
        token: str = "",
        session: requests.Session | None = None,
        sleep: Callable[[float], None] | None = None,
        tries: int = 4,
    ) -> None:
        self.session = session or requests.Session()
        self.session.headers["Accept-Language"] = "en"
        if token:
            self.session.headers["Authorization"] = f"Token {token}"
        self.sleep = sleep or time.sleep
        self.tries = tries

    def _request(self, method: str, path: str, repeatable: bool = True, **kwargs) -> requests.Response:
        """One API call, retried with backoff on timeouts, connection errors and 429/5xx.

        With `repeatable=False` (a comment, which would show twice) only failures where the server cannot
        have acted are retried: a connect timeout and 429 or 503. A read timeout or a 500 is raised.
        """
        statuses = RETRY_STATUSES if repeatable else SAFE_STATUSES
        name = f"{method} {path}"
        for attempt in range(1, self.tries + 1):
            status = None
            try:
                response = self.session.request(method, f"{API}{path}", timeout=(10, 60), **kwargs)
            except requests.ConnectTimeout:  # the request never left: safe to repeat
                failure = "no connection"
            except (requests.Timeout, requests.ConnectionError) as error:
                if not repeatable:
                    raise PlatformError(f"{name}: {type(error).__name__}, not repeated") from None
                failure = type(error).__name__
            else:
                status = response.status_code
                if status < 400:
                    return response
                failure = f"HTTP {status}"
                if status not in statuses:
                    raise PlatformError(f"{name}: {failure}", status)
            if attempt == self.tries:
                raise PlatformError(f"{name} failed after {attempt} tries: {failure}", status)
            self.sleep(5 * 2**attempt)
        raise AssertionError("unreachable")

    def posts(self, params: dict) -> Iterator[dict]:
        """Every post the filter matches, walking offsets until an empty page."""
        for page in range(MAX_PAGES):
            batch = self._request(
                "GET", "/posts/", params={**params, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE}
            ).json()
            results = batch.get("results", [])
            yield from results
            if not results or not batch.get("next"):
                return

    def questions(self, tournament: str, status: str, **filters) -> list[Question]:
        params = {"tournaments": tournament, "statuses": status, **WHOLE, **filters}
        return [question for post in self.posts(params) for question in parse_post(post, WEB, tournament)]

    def open_questions(self, tournament: str) -> list[Question]:
        return self.questions(tournament, "open")

    def recent_questions(self, tournament: str, count: int, skip: int = 0) -> list[Question]:
        """Questions for a rehearsal, newest first, from one page: closed ones, with what the other bots said.

        Metaculus shows the rules of a closed question only to bots that forecast it in time (dev/fields.py), so the
        others are left out. The practice area counts for nothing, and there the open questions will do.
        """
        params = {"tournaments": tournament, "order_by": "-open_time", "limit": count, "offset": skip, **WHOLE}
        params["statuses"] = "open" if tournament == PRACTICE else "closed"
        posts = self._request("GET", "/posts/", params=params).json().get("results", [])
        listed = [q for post in posts for q in parse_post(post, WEB, tournament, crowd=True) if q.resolution is None]
        found = [question for question in listed if question.resolution_criteria.strip()]
        if len(found) < len(listed):
            left = f"{len(listed) - len(found)} of {len(listed)} left out"
            log.warning("%s: %s: Metaculus does not show this bot their rules", tournament, left)
        return found

    def with_rules(self, question: Question) -> Question:
        """The question with its rules. If a list ever leaves them out, a bot would forecast from the title alone."""
        if question.resolution_criteria.strip():
            return question
        post = self._request("GET", f"/posts/{question.post_id}/", params=WHOLE).json()
        parsed = parse_post(post, WEB, question.tournament)
        same = next((q for q in parsed if q.question_id == question.question_id), question)
        texts = {name: getattr(same, name) for name in ("description", "resolution_criteria", "fine_print")}
        return replace(question, **texts)

    def resolved_questions(self, tournament: str) -> list[Question]:
        """Questions with an answer, and with what the other bots said."""
        posts = self.posts({"tournaments": tournament, "statuses": "resolved", **WHOLE})
        found = [question for post in posts for question in parse_post(post, WEB, tournament, crowd=True)]
        return [question for question in found if question.resolution is not None]

    def post_forecast(self, question: Question, payload: dict) -> None:
        body = [{"question": question.question_id, "source": "api", **payload}]
        self._request("POST", "/questions/forecast/", json=body)

    def post_comment(self, post_id: int, text: str) -> None:
        body = {"on_post": post_id, "text": text, "is_private": True, "included_forecast": True}
        self._request("POST", "/comments/create/", repeatable=False, json=body)

    def active_bot_tournaments(self, now: datetime) -> list[str]:
        """Slugs of the FutureEval bot tournaments running at `now`, so a new season needs no change of settings."""
        listing = self._request("GET", "/projects/tournaments/").json()
        found = []
        for project in listing.get("results", listing) if isinstance(listing, dict) else listing:
            start, end = parse_time(project.get("start_date")), parse_time(project.get("close_date"))
            running = start is not None and start <= now and (end is None or now <= end)
            if running and "bot tournament" in (project.get("name") or "").lower() and project.get("slug"):
                found.append(project["slug"])
        return found
