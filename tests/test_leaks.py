"""The whole program with marked keys, probabilities and reasoning. None of them may reach a public place."""

import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
import requests

from forecast_bot import cli, research, websearch
from forecast_bot.prompts import PERCENTILES

from .fakes import Response, binary_raw, post

KEYS = {
    "METACULUS_TOKEN": "KEYMETACULUS0001",
    "GEMINI_API_KEY": "KEYGEMINI0002",
    "KEENABLE_API_KEY": "KEYKEENABLE0003",
    "ASKNEWS_CLIENT_ID": "KEYASKNEWSID0004",
    "ASKNEWS_SECRET": "KEYASKNEWSSECRET0005",
    "FRED_API_KEY": "KEYFRED0006",
    "CLAUDE_CODE_OAUTH_TOKEN": "KEYCLAUDE0007",
}
# What the models say, what the bot makes of it, and what the plan's meter shows.
PRIVATE = [
    *KEYS.values(), "KEYSEARXNG",
    "37.37", "0.3737", "41.41", "0.4141", "79.79", "0.7979", "52.8", "0.528",
    "61.61", "0.6161", "1234.5", "1299.5",
    "FREETHOUGHTS", "SECONDTHOUGHTS", "CLAUDETHOUGHTS", "OUTSIDEVIEW", "SEARCHWORDS", "WEBPAGETEXT", "HEADLINETEXT",
    "PROMPTECHO", "43.21", "0.4321", "0.3219", "32.19",
]  # fmt: skip
NUMBERS = "\n".join(f"Percentile {p:g}: {1234.5 + 10 * i}" for i, p in enumerate(PERCENTILES))
FORECASTS = {
    "binary": "Probability: {}%",
    "multiple_choice": "Red: 61.61%\nGreen: 20%\nBlue: 18.39%",
    "numeric": NUMBERS,
}


def raw(qid, kind, **extra):
    soon = datetime.now(UTC) + timedelta(hours=2, minutes=qid)
    scaling = {"range_min": 0, "range_max": 5000, "open_upper_bound": True, "inbound_outcome_count": 200}
    return binary_raw(
        qid,
        type=kind,
        options=["Red", "Green", "Blue"] if kind == "multiple_choice" else None,
        scaling=scaling if kind == "numeric" else {},
        open_time="2026-01-01T00:00:00Z",
        scheduled_close_time=soon.isoformat(),
        **extra,
    )


class Internet:
    """Every site the bot talks to. Several of them fail, and repeat private things while they do."""

    def __init__(self):
        self.forecasts, self.comments, self.prompts = {}, {}, []

    def __call__(self, session, method, url, **kw):
        if "metaculus.com/api" in url:
            return self.metaculus(session, url, kw)
        if "googleapis.com" in url:
            return self.gemini(url, kw)
        if "keenable" in url:
            assert kw["headers"]["X-API-Key"] == KEYS["KEENABLE_API_KEY"]
            hit = {
                "title": "WEBPAGETEXT title",
                "url": "https://page.example.org/WEBPAGETEXT",
                "description": "WEBPAGETEXT",
            }
            return Response(body={"results": [hit]})
        if "stlouisfed" in url:
            raise requests.ConnectionError(f"cannot reach {url}?api_key={kw['params']['api_key']}")
        if "news.google.com" in url:
            return Response(text="<rss><channel><item><title>HEADLINETEXT</title></item></channel></rss>")
        if "page.example.org" in url:
            return Response(text="<p>WEBPAGETEXT is on this page</p>")
        raise RuntimeError(f"WEBPAGETEXT {url} {kw}")

    def metaculus(self, session, url, kw):
        assert session.headers["Authorization"] == f"Token {KEYS['METACULUS_TOKEN']}"
        if url.endswith("/posts/"):
            kinds = ("binary", "multiple_choice", "numeric", "binary", "numeric", "binary")
            return Response(body={"results": [post(i, raw(i, kind)) for i, kind in enumerate(kinds, 1)], "next": None})
        if url.endswith("/questions/forecast/"):
            (body,) = kw["json"]
            if body["question"] == 2:  # refused, with the forecast in the answer
                return Response(400, text=json.dumps(body))
            self.forecasts[body["question"]] = body
            return Response(body={})
        self.comments[kw["json"]["on_post"]] = kw["json"]["text"]
        if kw["json"]["on_post"] == 4:
            return Response(500, text=kw["json"]["text"])
        return Response(body={})

    def gemini(self, url, kw):
        assert kw["headers"]["x-goog-api-key"] == KEYS["GEMINI_API_KEY"]
        prompt = kw["json"]["contents"][0]["parts"][0]["text"]
        self.prompts.append(prompt)
        number = next(int(line.split()[1]) for line in prompt.splitlines() if line.startswith("Post "))
        kind = ("binary", "multiple_choice", "numeric", "binary", "numeric", "binary")[number - 1]
        if "gemini-3.7" in url:
            return Response(503, text="PROMPTECHO " + prompt)
        if number == 5:  # an answer that can't be read, with private words where numbers should be
            return self.say("Percentile 2.5: FREETHOUGHTS 1234.5 or so")
        if number == 6:
            return Response(400, text="PROMPTECHO " + prompt + KEYS["GEMINI_API_KEY"])
        if "not seen any news" in prompt:
            plan = {"reference_class": "OUTSIDEVIEW", "base_rate": "37.37%", "searches": ["SEARCHWORDS"], "pages": []}
            return self.say(json.dumps(plan))
        if "JSON object" in prompt:
            fact = {"claim": "WEBPAGETEXT", "quote": "WEBPAGETEXT is on this page", "url": "https://page.example.org/x"}
            thoughts = f"FREETHOUGHTS and a key {KEYS['GEMINI_API_KEY']}"
            forecast = FORECASTS[kind].format("37.37")
            answer = {"facts": [fact], "missing": ["SEARCHWORDS"], "reasoning": thoughts, "forecast": forecast}
            return self.say(json.dumps(answer))
        return self.say("SECONDTHOUGHTS\n" + FORECASTS[kind].format("41.41"))

    def say(self, text):
        return Response(body={"candidates": [{"content": {"parts": [{"text": text}]}}]})


CLAUDE = """#!{python}
import json, sys
prompt = sys.stdin.read()
print("CLAUDETHOUGHTS 79.79", file=sys.stderr)
windows = dict(five_hour=dict(utilization=0.3219), seven_day=dict(utilization=0.4321))
print(json.dumps(dict(type="rate_limit_event", rate_limit_info=dict(status="allowed", unifiedWindows=windows))))
if "Post 1" in prompt:
    print(json.dumps(dict(type="result", is_error=False, result="CLAUDETHOUGHTS\\nProbability: 79.79%")))
elif "Post 4" in prompt:
    print(json.dumps(dict(type="result", is_error=True, result="CLAUDETHOUGHTS 79.79", api_error_status=529)))
else:
    print("CLAUDETHOUGHTS 79.79 not json")
"""


@pytest.fixture
def world(tmp_path, monkeypatch, fresh_logging):
    """The program's surroundings, all fake. Returns the internet, and a function that reads every public place."""
    internet = Internet()
    program = tmp_path / "bin" / "claude"
    program.parent.mkdir()
    program.write_text(CLAUDE.format(python=sys.executable))
    program.chmod(0o755)
    for name, key in KEYS.items():
        monkeypatch.setenv(name, key)
    monkeypatch.setenv("PATH", str(program.parent))
    monkeypatch.setenv("STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_STATE_READY", "1")
    monkeypatch.setenv("TOURNAMENTS", "minibench")
    monkeypatch.setenv("GEMINI_RPM", "0")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.7-flash")
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "gemini-3.8-flash,gemini-3.1-flash-lite")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setattr(requests.Session, "request", lambda self, method, url, **kw: internet(self, method, url, **kw))
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr(websearch, "_resolve", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(
        websearch.PageFetcher.__init__, "__defaults__", (lambda host: ["93.184.216.34"], lambda u, t: None, 5.0)
    )

    def docker(command, **kw):
        raise subprocess.CalledProcessError(1, [*command, "KEYSEARXNG"], output="KEYSEARXNG")

    monkeypatch.setattr(
        websearch.SearxngService.__init__,
        "__defaults__",
        ("", "image", 1.0, docker, None, *websearch.SearxngService.__init__.__defaults__[5:]),
    )

    class BrokenAskNews:
        def __init__(self, client_id, secret):
            self.words = f"{client_id} {secret} HEADLINETEXT"

        def latest(self, query):
            raise RuntimeError(self.words)

        def archive(self, query, until=None):
            raise RuntimeError(self.words)

    monkeypatch.setattr(research, "AskNews", BrokenAskNews)

    def public(captured):
        files = [tmp_path / "summary.md", *(tmp_path / "state").glob("*")]
        text = captured.out + captured.err + "".join(path.read_text() for path in files if path.exists())
        return re.sub(r"T\d\d:\d\d:\d\d\.\d+", "", text)  # a time such as 19:33:52.8 is no forecast of 52.8

    return internet, public


def leaks(text):
    return [secret for secret in PRIVATE if secret.lower() in text.lower()]


def test_a_whole_run_shows_nothing_private_in_public(world, capfd):
    internet, public = world
    code = cli.main(["run"])
    shown = public(capfd.readouterr())
    assert leaks(shown) == []

    # The private things really went through the program, and each kind of trouble really happened.
    assert code == 1
    assert internet.forecasts[1]["probability_yes"] == pytest.approx((0.3737 + 0.4141 + 0.7979) / 3)
    assert set(internet.forecasts) == {1, 3, 4}
    comment = internet.comments[1]
    assert "FREETHOUGHTS" in comment and "SECONDTHOUGHTS" in comment and "CLAUDETHOUGHTS" in comment
    assert not [key for key in KEYS.values() if key in "".join(internet.comments.values())]
    for words in (
        "forecast posted; models: gemini-3.8-flash, gemini-3.1-flash-lite, claude-opus-5-6; Claude used",
        "the forecast could not be posted: POST /questions/forecast/: HTTP 400",
        "forecast posted, but its comment failed: POST /comments/create/: HTTP 500",
        "Claude failed: claude-opus-5-6: HTTP 529",
        "nothing posted: no model gave a usable forecast",
        "gemini-3.7-flash: HTTP 503",
        "FRED gave nothing: ConnectionError",
        "AskNews gave nothing: RuntimeError",
        "SearXNG did not start: CalledProcessError",
        "https://www.metaculus.com/questions/1/",
    ):
        assert words in shown, words


def test_a_crash_shows_its_kind_and_place_and_nothing_else(world, capfd, monkeypatch):
    _, public = world

    def crash(*args):
        raise ValueError(f"37.37 {KEYS['METACULUS_TOKEN']} FREETHOUGHTS")

    monkeypatch.setattr("forecast_bot.run.write_summary", crash)
    assert cli.main(["run", "--limit", "1"]) == 1
    shown = public(capfd.readouterr())
    assert leaks(shown) == [] and "stopped: ValueError at cli.py:" in shown and "Traceback" not in shown


def test_the_due_count_is_all_that_reaches_standard_output(world, capfd):
    assert cli.main(["due"]) == 0
    captured = capfd.readouterr()
    assert captured.out == "6\n" and leaks(captured.err) == []


def test_a_second_run_forecasts_nothing_twice(world, capfd):
    internet, _ = world
    cli.main(["run"])
    first = dict(internet.forecasts)
    internet.forecasts.clear()
    internet.comments.clear()
    cli.main(["run"])
    assert set(first) == {1, 3, 4} and internet.forecasts == {} and set(internet.comments) == set()
