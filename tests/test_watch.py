"""The live view: what it shows, that watching changes nothing, and that trouble is told in plain words."""

import getpass
import io
import json
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
import types
from datetime import datetime, timedelta
from importlib import import_module
from pathlib import Path

import pytest
import requests

from forecast_bot import cli, screen, watch, websearch
from forecast_bot.config import Settings
from forecast_bot.llm import GeminiPool, LlmError
from forecast_bot.loop import FreeLoop
from forecast_bot.pipeline import Forecaster, ForecastError
from forecast_bot.research import HEADLINE, PAGE, Source

from .fakes import NOW, PLAN, FakeResearch, Response, ScriptedModel, question, study_json

ROOT = Path(__file__).parent.parent
KEY = "FAKEGEMINIKEY-0001"
ASKED = "Will it rain in Paris on January 9?"
NEWS = Source(HEADLINE, "Rain is near - The Paper", "", "2026-12-05")
RADAR = Source(PAGE, "Radar", "https://weather.example.org/now", "2026-12-06", "heavy rain is falling now")
FACT = {"claim": "It rains.", "quote": "heavy rain is falling now", "date": "2026-12-06", "url": RADAR.url}


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def show(monkeypatch, fresh_logging, capsys):
    """Runs the command and returns its exit code and what it showed. A mistake in the view makes the test fail."""

    def strict(self, step, *news):
        if self.observer:
            self.observer(step, *news)

    def play(*args, width=80):
        monkeypatch.setenv("COLUMNS", str(width))
        monkeypatch.setattr(FreeLoop, "tell", strict)
        code = cli.main(["watch", *args])
        captured = capsys.readouterr()
        assert captured.err == ""  # above all, no raw log line
        return code, captured.out

    return play


# --- the demo


@pytest.mark.parametrize("width", [66, 80, 120])
def test_the_demo_shows_every_step_in_order_and_fits_the_window(show, width):
    code, text = show("--demo", "--fast", width=width)
    assert code == 0
    steps = "THE QUESTION, THE PLAN, THE SEARCH, THE READING, THE FACTS, A SECOND LOOK, THE FORECASTS, THE ANSWER"
    assert re.findall(r"─ (\d)\. ([A-Z ]+) ─", text) == [(str(n), s) for n, s in enumerate(steps.split(", "), 1)]
    assert max(map(len, text.splitlines())) < width
    assert set(re.sub(r"[ -~\n]", "", text)) == set("█░─")  # the classic Windows console can show nothing fancier


def test_the_demo_says_what_the_bot_does_and_that_it_is_made_up(show):
    _, text = show("--demo", "--fast", width=120)
    for words in (
        "The pages, quotes and numbers are made up.",
        "It closes on January 3, 2027, in 3 days.",
        "waiting for gemini-3.8-flash to write the plan...",
        "Base rate: 50%",
        "- Montreal days with snow in January",
        "Google News                     3 headlines",
        "Polymarket                      did not answer",
        "- Light snow possible in Montreal on Sunday (Demo Daily, 2026-12-31)",
        "read 3 pages in full. 1 page did not open.",
        "[checked]  In a normal January, it snows on 16 of 31 days. (climate.example)",
        '"Montreal has 16 days with at least 0.2 cm of snow"',
        "[no proof] A big storm will certainly hit the city.",
        "- latest path of the Sunday storm",
        "gemini-3.8-flash read that too and noted 1 new fact",
        "gemini-3.8-flash           46%  █████████░░░░░░░░░░░",
        "gemini-3.1-flash-lite      41%  ████████░░░░░░░░░░░░",
        "The bot sees a chance of 43.5% that the answer is YES.",
        "This is the plain mean of the forecasts: (46% + 41%) / 2.",
        "The live bot also asks Claude for one judgment. This view never does.",
        "Nothing was posted.",
    ):
        assert words in text, words
    assert text.count("[checked]  ") == 3  # a fact that was shown once is not shown again after the second look


# What Windows does not have is taken away first; a program or a connection that is started counts as a failure.
LIKE_WINDOWS = """
import os, signal, socket, subprocess, sys
import requests, numpy, scipy.interpolate

GONE = {"fcntl", "resource", "termios", "pwd", "grp", "pty", "tty", "readline", "syslog", "crypt"}

class NotOnWindows:
    def find_spec(self, name, path=None, target=None):
        if name in GONE:
            raise ModuleNotFoundError(f"{name} does not exist on Windows")

for name in GONE:
    sys.modules.pop(name, None)
sys.meta_path.insert(0, NotOnWindows())
for module, names in ((os, "killpg setsid getuid geteuid fork getpgid"), (signal, "SIGKILL SIGALRM SIGHUP")):
    for name in names.split():
        delattr(module, name)

def refuse(*args, **options):
    raise AssertionError("started a program or a connection")

subprocess.Popen.__init__ = socket.socket.connect = socket.getaddrinfo = refuse
from forecast_bot.cli import main
sys.exit(main(["watch", "--demo", "--fast"]))
"""


def test_the_demo_runs_without_keys_internet_or_anything_that_windows_lacks(tmp_path):
    env = {"PYTHONPATH": str(ROOT), "PATH": "", "HOME": str(tmp_path), "PYTHONIOENCODING": "cp1252"}  # a Windows pipe
    ran = subprocess.run([sys.executable, "-B", "-c", LIKE_WINDOWS], env=env, cwd=tmp_path, capture_output=True)
    assert (ran.returncode, ran.stderr) == (0, b"")
    assert "8. THE ANSWER" in ran.stdout.decode("utf-8") and "█" in ran.stdout.decode("utf-8")
    assert list(tmp_path.iterdir()) == []  # nothing is written


def test_the_command_has_a_name_of_its_own():
    module, name = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]["poome-bot"].split(":")
    assert getattr(import_module(module), name) is cli.main


# --- watching changes nothing

SCRIPTS = {
    "a second look": [PLAN, study_json(missing=["flood"], facts=[FACT]), study_json("Probability: 60%")],
    "no plan": [LlmError("flash: HTTP 503", 503), study_json(facts=[FACT])],
    "unreadable answers": [PLAN, "{broken", "Some words.\nProbability: 45%"],
    "nothing works": [LlmError("flash: HTTP 503", 503)],
}


@pytest.mark.parametrize("script", SCRIPTS)
def test_an_observer_changes_nothing_even_when_it_fails(script):
    def play(observer):
        flash, lite = ScriptedModel("flash", SCRIPTS[script]), ScriptedModel("lite", ["Probability: 40%"])
        lite = flash if script == "nothing works" else lite
        research = FakeResearch([NEWS], [RADAR])
        loop = FreeLoop(flash, research, Settings(), lambda: NOW)
        if observer:
            loop.observer = observer
        try:
            result = Forecaster(loop, lite, Settings(), clock=lambda: NOW).forecast(question())
        except ForecastError as error:
            result = str(error)
        return result, flash.calls, lite.calls, research.calls

    def broken(*args):
        raise RuntimeError("the view is broken")

    seen = []
    alone = play(None)
    assert play(lambda step, *news: seen.append(step)) == alone == play(broken)
    assert play(watch.View(io.StringIO(), Settings(), ["Keenable"])) == alone
    assert seen[0] == "planned" and seen[-1] == "forecasts" and {"reading", "studied"} < set(seen)
    assert all(callable(getattr(watch.View, step)) for step in seen)


def test_nobody_watches_the_live_bot():
    assert cli.build_forecaster(Settings(gemini_api_key="k")).loop.observer is None


# --- a real question, with a pretend internet


class Internet:
    """Every site that a question can reach. Whatever is not listed here is a failure."""

    def __init__(self):
        self.calls, self.prompts, self.refuse = [], [], None

    def __call__(self, session, method, url, **kw):
        self.calls.append((method, url))
        if "generativelanguage.googleapis.com" in url:
            assert kw["headers"]["x-goog-api-key"] == KEY
            self.prompts.append(kw["json"]["contents"][0]["parts"][0]["text"])
            text = self.refuse(url) if self.refuse else self.answer(self.prompts[-1])
            return text if isinstance(text, Response) else self.say(text)
        if "keenable" in url or "searx.example" in url:
            hit = {"title": "Radar \x1b[2J\u2602 now", "url": RADAR.url, "description": "rain", "date": "2026-12-06"}
            return Response(body={"results": [hit]})
        if "news.google.com" in url:
            return Response(text="<rss><channel><item><title>Rain is near - The Paper</title></item></channel></rss>")
        if url == RADAR.url:
            return Response(text=f"<p>{RADAR.text}</p>")
        assert re.search(r"wikipedia\.org|manifold\.markets|polymarket\.com", url), f"nothing should go to {url}"
        return Response(503, text="closed")

    def say(self, text):
        return Response(body={"candidates": [{"content": {"parts": [{"text": text}]}}]})

    def answer(self, prompt):
        if "not seen any news" in prompt:
            return PLAN
        return study_json("Probability: 30%", [FACT]) if "JSON object" in prompt else "It may.\nProbability: 40%"

    def asked(self, site):
        return [url for _, url in self.calls if site in url]


@pytest.fixture
def internet(monkeypatch, tmp_path):
    internet = Internet()
    monkeypatch.setattr(requests.Session, "request", lambda self, method, url, **kw: internet(self, method, url, **kw))
    public = (lambda host: ["93.184.216.34"], 5.0)
    monkeypatch.setattr(websearch.PageFetcher.__init__, "__defaults__", public)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kw: pytest.fail("a program was started"))
    monkeypatch.setattr(cli, "build_claude", lambda settings: pytest.fail("Claude was made ready"))
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    monkeypatch.setenv("GEMINI_RPM", "0")
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "a-token-that-stays-unused")
    monkeypatch.setenv("CLAUDE_EFFORT", "a typing mistake")  # it must not put a log line on the screen
    monkeypatch.chdir(tmp_path)
    return internet


def test_a_typed_question_goes_through_the_real_bot_and_is_posted_nowhere(show, internet, tmp_path):
    day = datetime.now().astimezone() + timedelta(days=9)
    code, text = show(*ASKED.split(), "--closes", f"{day:%Y-%m-%d}", "--rules", "Any rain at the airport counts.")
    assert code == 0 and ASKED in text and f"{day:%B} {day.day}, {day.year}, in 9 days." in text
    assert "The rules: Any rain at the airport counts." in text and "--closes" not in text
    for prompt in internet.prompts[:2]:
        assert ASKED in prompt and "Any rain at the airport counts." in prompt
        assert f"Forecasting closes on {day:%Y-%m-%d}." in prompt
    assert "Radar now (weather.example.org, 2026-12-06)" in text.replace("[2J ", "") and "\x1b" not in text
    assert "[checked]  It rains. (weather.example.org, 2026-12-06)" in text
    assert "(30% + 40%) / 2" in text and "chance of 35% that" in text
    assert [method for method, url in internet.calls if "google" not in url and method != "GET"] == ["POST"] * len(
        internet.asked("keenable")
    )
    assert set(internet.asked("keenable")) == {"https://api.keenable.ai/v1/search/public"}  # it works without a key
    assert KEY not in text and list(tmp_path.iterdir()) == []


def test_without_a_date_it_takes_thirty_days_and_searxng_only_joins_when_it_runs_already(show, internet, monkeypatch):
    monkeypatch.setenv("KEENABLE_API_KEY", "FAKEKEENABLEKEY-02")
    monkeypatch.setenv("SEARXNG_URL", "http://searx.example")
    _, text = show(ASKED)
    assert "in 30 days." in text and "To set the day yourself, add --closes 20" in text
    assert "Web search (Keenable, SearXNG)" in text and internet.asked("http://searx.example/search")
    assert set(internet.asked("keenable")) == {"https://api.keenable.ai/v1/search"}


def test_a_missing_key_is_asked_for_and_never_shown(show, internet, monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY")
    typed = iter(["\x16", "", f"{KEY}\n"])  # Ctrl+V at the hidden prompt of Windows arrives as a sign of its own
    monkeypatch.setattr(getpass, "getpass", lambda prompt: next(typed))
    code, text = show(ASKED)
    assert code == 0 and text.count("paste with a right-click") == 2 and "35%" in text
    assert KEY not in text and "GEMINI_API_KEY" not in os.environ and list(tmp_path.iterdir()) == []


def test_a_key_is_never_typed_where_it_can_be_read(monkeypatch, internet, fresh_logging, capsys):
    monkeypatch.delenv("GEMINI_API_KEY")

    def shown(prompt):
        import warnings

        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        pytest.fail("the prompt went on although the key would be shown")

    monkeypatch.setattr(getpass, "getpass", shown)
    with pytest.raises(SystemExit, match="Without a key"):
        cli.main(["watch", ASKED])
    assert internet.calls == []


def test_the_question_is_asked_for_and_must_make_sense(show, internet, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: f" {ASKED} ")
    assert show()[0] == 0 and ASKED in internet.prompts[0]
    monkeypatch.setattr("builtins.input", lambda prompt: (_ for _ in ()).throw(EOFError))
    with pytest.raises(SystemExit, match="no question"):
        show()
    with pytest.raises(SystemExit, match="2020-01-31 is over"):
        show(ASKED, "--closes", "2020-01-31")
    with pytest.raises(SystemExit) as wrong:
        show(ASKED, "--closes", "January 3")
    assert wrong.value.code == 2


# --- trouble


def dead(url):
    raise requests.ConnectionError("no route, and a private address")


@pytest.mark.parametrize(
    ("refuse", "words", "requests_made"),
    [
        (lambda url: Response(429, text="PerDay"), ("no free requests left today", "starts again at midnight"), 6),
        (lambda url: Response(400, text="API key not valid"), ("refused the key", "The key is probably wrong"), 2),
        (dead, ("could not be reached", "Is the internet connection working?"), 4),
        (lambda url: Response(503, text="x"), ("too busy right now", "probably too busy"), 48),
        (lambda url: "I would rather not say.", ("no plan this time", "answers could not be read"), 4),
    ],
    ids=["daily limit", "wrong key", "offline", "overloaded", "unreadable"],
)
def test_when_no_model_answers_it_says_what_probably_happened(show, internet, refuse, words, requests_made):
    internet.refuse = refuse
    code, text = show(ASKED, width=120)
    assert code == 1 and "No model gave a forecast, so there is no answer." in text and "THE ANSWER" not in text
    assert all(word in text for word in words) and "private address" not in text
    assert len(internet.prompts) == requests_made  # with a wrong key or without internet, it does not try them all


def test_one_model_that_fails_is_named_and_the_next_one_goes_on(show, internet):
    spent = Response(429, text="PerDay")
    internet.refuse = lambda url: spent if "3.8" in url or "lite" in url else internet.answer(internet.prompts[-1])
    code, text = show(ASKED, width=120)
    assert code == 0 and text.count("gemini-3.8-flash has no free requests left today.") == 1
    assert "gemini-3.7-flash wrote this before it saw any news" in text and "gemini-3.5-flash  " in text


def test_a_page_that_refuses_the_bot_is_shown_as_read_through_keenable(show, internet, monkeypatch):
    kept = Internet.__call__

    def refuse(self, session, method, url, **kw):
        if url == RADAR.url:
            return Response(403, text="no")
        if url.endswith("/v1/fetch/public"):
            return Response(body={"results": [{"status": "ok", "content": RADAR.text} for _ in kw["json"]["urls"]]})
        return kept(self, session, method, url, **kw)

    monkeypatch.setattr(Internet, "__call__", refuse)
    code, text = show(ASKED)
    assert code == 0 and "came through Keenable, because the site refused the bot." in " ".join(text.split())
    assert "did not open" not in text and "[checked]  It rains." in text


def test_two_bad_answers_of_one_model_do_not_stop_the_others(show, internet):
    odd = Response(400, text="this model can't do that")
    internet.refuse = lambda url: odd if "3.8" in url else internet.answer(internet.prompts[-1])
    code, text = show(ASKED)
    assert code == 0 and text.count("gemini-3.8-flash refused the key.") == 2 and "(30% + 40%) / 2" in text


def test_strange_answers_do_not_break_the_view(show, internet):
    plan = json.dumps({"reference_class": ["a", {"b": 1}], "base_rate": 0.25, "searches": "rain", "pages": [7, "no"]})
    facts = [{"quote": FACT["quote"], "url": RADAR.url}, {"claim": "東京 \U0001f525 \x1b[31mred", "quote": 5}, "x"]
    texts = {"seen any news": plan, "JSON object": study_json("Probability: 1%", facts, ["more"], "")}
    internet.refuse = lambda url: next((texts[w] for w in texts if w in internet.prompts[-1]), "**Probability: 2%**")
    code, text = show(ASKED, width=66)
    assert code == 0 and "Base rate: 0.25" in text and "[checked]  The page says:" in text
    assert max(map(len, text.splitlines())) < 66
    assert "[no proof] ?? [31mred" in text and text.count("It gave no reason.") == 2 and "\x1b" not in text
    assert "The mean was 1.5%. The bot always stays between 3% and 97%." in " ".join(text.split())


def test_a_single_forecast_is_the_answer():
    out = io.StringIO()
    view = watch.View(out, Settings(binary_shrink=0.5), [])
    pool = GeminiPool([ScriptedModel("flash", [PLAN, study_json("Probability: 80%")])])
    pool.models[0].resting = False
    loop = FreeLoop(pool, FakeResearch([NEWS]), Settings(), lambda: NOW)
    loop.observer = view
    view.answer(Forecaster(loop, ScriptedModel("lite", ["?"]), Settings(binary_shrink=0.5)).forecast(question()))
    text = " ".join(out.getvalue().split())
    assert "Only one model gave a forecast" in text and "chance of 65% that" in text
    assert "The mean was 80%, then pulled toward 50% by BINARY_SHRINK." in text


# --- the end by Ctrl+C


def test_ctrl_c_ends_it_with_one_plain_line(show, monkeypatch):
    monkeypatch.setattr(screen.Screen, "tick", lambda self: (_ for _ in ()).throw(KeyboardInterrupt))
    code, text = show("--demo")
    assert code == 130 and text.endswith("\n  Stopped. Nothing was posted.\n")


@pytest.mark.skipif(sys.platform == "win32", reason="sends a POSIX signal")
def test_a_real_ctrl_c_ends_the_program_at_once():
    env = {"PYTHONPATH": str(ROOT), "PATH": ""}
    command = [sys.executable, "-B", "-u", "-m", "forecast_bot", "watch", "--demo"]
    process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    while b"waiting for gemini" not in process.stdout.readline():
        assert process.poll() is None
    process.send_signal(signal.SIGINT)
    started = time.monotonic()
    out, err = process.communicate(timeout=20)
    assert process.returncode == 130 and err == b"" and b"Stopped. Nothing was posted." in out
    assert time.monotonic() - started < 2.5  # the pretend model would have worked for three seconds


# --- the screen


def test_the_last_line_counts_the_seconds_and_goes_away(monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    now = [100.0]
    out = Terminal()
    view = screen.Screen(out, clock=lambda: now[0])
    view.wait("waiting for flash")
    now[0] += 12.6
    view.tick()
    assert out.getvalue().endswith("waiting for flash... 12 s")
    drawn = len(out.getvalue())
    view.tick()
    assert len(out.getvalue()) == drawn  # nothing new to draw, so nothing flickers
    view.done("It answered")
    assert re.search(r"\r {29}\r    It answered +12\.6 s\n$", out.getvalue())
    view.tick()
    view.wait("waiting again")
    view.tick()
    view.close()
    ended = out.getvalue()
    view.line("too late")
    view.tick()
    assert out.getvalue() == ended and ended.endswith("\r") and "\x1b" not in ended


def test_colours_only_where_they_work(monkeypatch):
    for name in ("NO_COLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    assert screen.shows_colours(Terminal()) and not screen.shows_colours(io.StringIO())
    monkeypatch.setenv("TERM", "dumb")
    assert not screen.shows_colours(Terminal())
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("NO_COLOR", "1")
    assert not screen.shows_colours(Terminal())


def test_the_windows_console_is_switched_to_colours_and_back(monkeypatch):
    import ctypes

    modes, restore = [], []

    class Console:
        works = True

        def GetConsoleMode(self, handle, mode):  # noqa: N802
            mode._obj.value = 3
            return self.works

        def SetConsoleMode(self, handle, mode):  # noqa: N802
            modes.append(mode)
            return self.works

    for name in ("NO_COLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: Console(), raising=False)
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(get_osfhandle=lambda number: 7))
    monkeypatch.setattr(screen.atexit, "register", lambda *call: restore.append(call[1:]))
    monkeypatch.setattr(Terminal, "fileno", lambda self: 1)
    assert screen.shows_colours(Terminal()) and modes == [7] and [mode for _, mode in restore] == [3]
    monkeypatch.setattr(Console, "works", False)  # an old Windows
    assert not screen.shows_colours(Terminal()) and len(restore) == 1
    monkeypatch.delattr(ctypes, "WinDLL")
    assert not screen.shows_colours(Terminal())


def test_words_from_the_web_are_safe_to_print():
    view = screen.Screen(io.StringIO(), secrets=["my-own-secret"])
    assert view.clean("a\x1b[2J\x07b\r\nc\x9bd\x00") == "a [2J b c d"
    assert view.clean("“It’s” – ½ of −5 °C… ≥ 3€") == """"It's" - 1/2 of -5 °C... >= 3€"""
    assert view.clean("Montréal \u200bsn\u00adow \U0001f328\ufe0f 大雪 Снег ₹5") == "Montréal snow ?? Снег ?5"
    assert view.clean("key my-own-secret and AIza" + "SyA1234567890abcdefghijklmn") == "key [removed] and [removed]"
    assert view.clean("word " * 200).endswith("word...") and len(view.clean("word " * 200)) <= 400


def test_the_big_figures_can_be_read():
    assert ["".join("#" if c == "█" else c for c in row) for row in screen.big("2.5%")] == [
        "######      ######  ##  ##",
        "    ##      ##          ##",
        "######      ######    ##",
        "##              ##  ##",
        "######  ##  ######  ##  ##",
    ]
    assert screen.bar(0.5, 4) == "██░░" and screen.bar(0, 3) == "░░░" and screen.bar(1, 3) == "███"
