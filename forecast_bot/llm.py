"""The free models: Gemini through Google AI Studio, one model at a time or as a pool.

Errors name the model and the HTTP status and never what the server said, because the bot's logs are public.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Protocol

import requests

from forecast_bot.logs import SafeError

RETRY_STATUSES = {429, 500, 502, 503, 504}
REQUEST_TIMEOUT = 120  # seconds for one HTTP call; a hung call must not eat the whole run
MAX_WAIT = 60  # longest single backoff sleep, seconds
RETRY_BUDGET = 150  # most time one call may spend retrying, seconds
TRIES = 2  # per model; the pool then moves on to the next one
REST = 600  # seconds a model that was overloaded or silent goes to the back of the pool
_RETRY_HINT = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')


class LlmError(SafeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class QuotaExhausted(LlmError):
    """A daily quota is spent. Waiting inside this run will not help."""


class RateLimiter:
    """Spaces the start of requests at least 60/rpm seconds apart, across threads."""

    def __init__(self, rpm: float, clock: Callable[[], float] = time.monotonic, sleep=time.sleep) -> None:
        self.interval = 60.0 / rpm if rpm > 0 else 0.0
        self.clock = clock
        self.sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self.clock()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            self.sleep(start - now)


@dataclass(frozen=True)
class Reply:
    text: str
    model: str = ""  # the model that answered


class Model(Protocol):
    name: str

    def complete(self, prompt: str, temperature: float = 0.5, as_json: bool = False) -> Reply: ...


class Gemini:
    url = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(
        self,
        model: str,
        api_key: str,
        session=None,
        sleep: Callable[[float], None] | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = REQUEST_TIMEOUT,
        retry_budget: float = RETRY_BUDGET,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.name = model
        self.api_key = api_key
        self.session = session or requests.Session()
        self.sleep = sleep or time.sleep
        self.limiter = limiter
        self.timeout = timeout
        self.retry_budget = retry_budget
        self.clock = clock
        # Set once in a run: later calls fail at once instead of repeating a call that can't work.
        self.unusable = ""
        self._rests_until = -math.inf
        self._counts: Counter = Counter()
        self._lock = threading.Lock()

    def _count(self, what: str) -> None:
        with self._lock:
            self._counts[what] += 1

    def usage(self) -> str:
        """What this run took from the model's quota, in words that are safe to publish. Empty if it was not asked."""
        with self._lock:
            counts = self._counts.copy()
        sent, answered = counts.pop("sent", 0), counts.pop("answered", 0)
        if not sent:
            return ""
        parts = [f"{count} x {failure}" for failure, count in counts.most_common()]
        parts += [self.unusable] if self.unusable else []
        return f"{self.name} answered {answered} of {sent} requests" + (f" ({', '.join(parts)})" if parts else "")

    @property
    def resting(self) -> bool:
        """Overloaded a moment ago: worth asking only when no other model is left."""
        return self.clock() < self._rests_until

    def complete(self, prompt: str, temperature: float = 0.5, as_json: bool = False) -> Reply:
        if self.unusable:
            raise QuotaExhausted(f"{self.name}: {self.unusable}")
        config: dict = {"temperature": temperature}
        if as_json:
            config["responseMimeType"] = "application/json"
        data = self._post({"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": config})
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        except (KeyError, IndexError, TypeError, AttributeError):
            text = ""
        if not text.strip():
            raise LlmError(f"{self.name}: an answer without text")
        return Reply(text, self.name)

    def _post(self, body: dict) -> dict:
        """One request with a bounded backoff that honours the server's own retry hint."""
        started = self.clock()
        for attempt in range(1, TRIES + 1):
            if self.limiter:
                self.limiter.wait()
            status, hint = None, None
            self._count("sent")
            try:
                response = self.session.post(
                    self.url.format(model=self.name),
                    timeout=self.timeout,
                    headers={"x-goog-api-key": self.api_key},
                    json=body,
                )
            except (requests.Timeout, requests.ConnectionError) as error:
                failure = type(error).__name__
                self._count(failure)
            else:
                status = response.status_code
                failure = f"HTTP {status}"
                if status < 400:
                    try:
                        answer = response.json()
                    except ValueError:
                        raise LlmError(f"{self.name}: an answer that is not JSON") from None
                    self._count("answered")
                    return answer
                self._count(failure)
                if status == 429 and ("PerDay" in response.text or "per day" in response.text.lower()):
                    self.unusable = "no daily quota left"
                    raise QuotaExhausted(f"{self.name}: {self.unusable}", status)
                if status == 404:
                    self.unusable = "no such model"
                if status not in RETRY_STATUSES:
                    raise LlmError(f"{self.name}: {failure}", status)
                hint = _RETRY_HINT.search(response.text)
            delay = min(float(hint.group(1)) + 1 if hint else 5.0 * 2**attempt, MAX_WAIT)
            if attempt == TRIES or self.clock() - started + delay > self.retry_budget:
                self._rests_until = self.clock() + REST
                raise LlmError(f"{self.name}: {failure}", status)
            self.sleep(delay)
        raise AssertionError("unreachable")


class GeminiPool:
    """Free models in order of preference, used as one model.

    Free quotas count per model, so a model whose daily quota is spent, or that is overloaded, hands the call to the
    next one. Each call starts at the first model that still works and was not overloaded a moment ago.
    """

    def __init__(self, models: list) -> None:
        if not models:
            raise ValueError("a pool needs at least one model")
        self.models = models
        self.name = models[0].name

    def usable(self) -> bool:
        return any(not model.unusable for model in self.models)

    def report(self) -> list[str]:
        used = [words for model in self.models if (words := model.usage())]
        return ["Free models: " + "; ".join(used) + "."] if used else []

    def complete(
        self, prompt: str, temperature: float = 0.5, as_json: bool = False, skip: Collection[str] = ()
    ) -> Reply:
        """The first answer from the pool. `skip` names models to leave out."""
        failures = []
        able = [model for model in self.models if not model.unusable and model.name not in skip]
        for model in sorted(able, key=lambda model: model.resting):
            try:
                return model.complete(prompt, temperature, as_json)
            except LlmError as error:
                failures.append(str(error))
        raise QuotaExhausted("no free model answered (" + ("; ".join(failures) or "none has quota left") + ")")


class Steady(GeminiPool):
    """One model that keeps its job. In the exam a stand-in would make two versions incomparable, so the bot waits."""

    TURNS, PAUSE = 10, 60.0

    def __init__(self, model, sleep=time.sleep) -> None:
        super().__init__([model])
        self.sleep = sleep

    def complete(
        self, prompt: str, temperature: float = 0.5, as_json: bool = False, skip: Collection[str] = ()
    ) -> Reply:
        for turn in range(1, self.TURNS + 1):
            try:
                return super().complete(prompt, temperature, as_json, skip)
            except QuotaExhausted:
                if turn == self.TURNS or not self.usable() or self.name in skip:
                    raise
                self.sleep(self.PAUSE)
        raise AssertionError("unreachable")


class CachingModel:
    """Wraps a pool for backtests and keeps every answer in a file, so that a repeated prompt is never sent twice.

    A failed call is not stored.
    """

    def __init__(self, inner: GeminiPool, path) -> None:
        self.inner = inner
        self.name = inner.name
        self.path = path
        self.hits = 0
        self.misses = 0
        self._lock = threading.Lock()
        self._answers: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self._answers[row["key"]] = row

    @property
    def models(self) -> list:
        return self.inner.models

    def usable(self) -> bool:
        return self.inner.usable()

    def report(self) -> list[str]:
        return self.inner.report()

    def complete(
        self, prompt: str, temperature: float = 0.5, as_json: bool = False, skip: Collection[str] = ()
    ) -> Reply:
        key = hashlib.sha256(f"{self.name}|{temperature}|{as_json}|{sorted(skip)}|{prompt}".encode()).hexdigest()
        with self._lock:
            cached = self._answers.get(key)
            if cached:
                self.hits += 1
        if cached:
            return Reply(cached["text"], cached["model"])
        reply = self.inner.complete(prompt, temperature, as_json, skip)
        row = {"key": key, "model": reply.model, "text": reply.text}
        with self._lock:
            self.misses += 1
            self._answers[key] = row
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row) + "\n")
        return reply
