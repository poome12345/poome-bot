"""Test doubles: posts as the API returns them, scripted models and a recording session."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from forecast_bot.llm import Reply
from forecast_bot.questions import Question

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def post(post_id=1, question=None, **extra):
    return {"id": post_id, "title": f"Post {post_id}", **extra, "question": question}


def binary_raw(qid=10, **extra):
    return {
        "id": qid,
        "type": "binary",
        "title": "Will it rain?",
        "description": "Background text.",
        "resolution_criteria": "Resolves per https://example.org/rain.",
        "fine_print": "",
        "scaling": {"range_min": None, "range_max": None, "zero_point": None, "inbound_outcome_count": None},
        "open_time": "2026-12-06T09:00:00Z",
        "scheduled_close_time": "2026-12-06T15:00:00Z",
        **extra,
    }


def question(kind="binary", **overrides) -> Question:
    base = dict(
        post_id=1,
        question_id=10,
        type=kind,
        title="Test question",
        url="https://www.metaculus.com/questions/1/",
        open_time=datetime(2026, 12, 6, 9, tzinfo=UTC),
        close_time=datetime(2026, 12, 6, 15, tzinfo=UTC),
    )
    if kind == "multiple_choice":
        base["options"] = ("Red", "Green", "Blue")
    if kind == "numeric":
        base.update(lower=0.0, upper=100.0, open_lower=True, open_upper=True, unit="units")
    if kind == "discrete":
        base.update(lower=-0.5, upper=10.5, cdf_size=12, open_upper=True)
    if kind == "date":
        base.update(
            lower=datetime(2027, 1, 1, tzinfo=UTC).timestamp(), upper=datetime(2028, 1, 1, tzinfo=UTC).timestamp()
        )
    base.update(overrides)
    return Question(**base)


class ScriptedModel:
    """Returns each `first` answer once, then cycles through `answers`; an exception is raised."""

    def __init__(self, name, answers, first=()):
        self.name = name
        self.answers = list(answers)
        self.first = list(first)
        self.calls = []
        self.unusable = ""

    def usable(self):
        return not self.unusable

    def complete(self, prompt, temperature=0.5, as_json=False, skip=()):
        self.calls.append({"prompt": prompt, "temperature": temperature, "as_json": as_json})
        index = len(self.calls) - 1
        if index < len(self.first):
            answer = self.first[index]
        else:
            answer = self.answers[(index - len(self.first)) % len(self.answers)]
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, self.name)


class Response:
    encoding = "utf-8"
    headers: dict = {}

    def __init__(self, status_code=200, body=None, text=None):
        self.status_code = status_code
        self.ok = status_code < 400
        self.text = text if text is not None else json.dumps(body)

    def json(self):
        return json.loads(self.text)

    def iter_content(self, size):
        data = self.text.encode()
        return iter([data[i : i + size] for i in range(0, len(data), size)])

    def close(self):
        pass

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


class Session:
    """requests.Session stand-in: `answer(method, url, kwargs)` returns a Response."""

    def __init__(self, answer):
        self.answer = answer
        self.headers = {}
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.answer(method, url, kwargs)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


def study_json(forecast="Probability: 30%", facts=(), missing=(), reasoning="because"):
    return json.dumps({"facts": list(facts), "missing": list(missing), "reasoning": reasoning, "forecast": forecast})


PLAN = json.dumps(
    {
        "reference_class": "Similar events happen about one time in four.",
        "base_rate": "25%",
        "searches": ["rain radar", "rain totals"],
        "pages": ["https://weather.example.org/now", "not an address"],
    }
)


class FakeResearch:
    """Returns the same sources for every first search, and others for every follow-up."""

    def __init__(self, first=(), follow=()):
        self.found, self.more, self.calls = list(first), list(follow), []
        self.news = True

    def has_news(self, today):
        return self.news

    def first(self, question, as_of, today):
        self.calls.append(("first", question.question_id, as_of))
        return self.found

    def follow(self, searches, pages, as_of, today):
        self.calls.append(("follow", list(searches), list(pages), as_of))
        return self.more
