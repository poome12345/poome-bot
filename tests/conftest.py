"""No test may reach the internet: only this machine's own addresses are allowed."""

import logging
import socket
import sys
import threading

import pytest

real_connect = socket.socket.connect
real_lookup = socket.getaddrinfo
LOCAL = ("127.0.0.1", "::1", "localhost")
BOT_VARIABLES = """
METACULUS_TOKEN GEMINI_API_KEY KEENABLE_API_KEY ASKNEWS_CLIENT_ID ASKNEWS_SECRET FRED_API_KEY CLAUDE_CODE_OAUTH_TOKEN
TOURNAMENTS GEMINI_MODEL GEMINI_FALLBACK_MODELS GEMINI_RPM GEMINI_TIMEOUT GEMINI_RETRY_BUDGET WEB_SEARCH SEARXNG_URL
BINARY_SHRINK RUN_BUDGET_MINUTES WORKERS STATE_DIR GITHUB_STEP_SUMMARY CLAUDE_MODEL CLAUDE_EFFORT CLAUDE_STATE_READY
CLAUDE_LEVEL CLAUDE_WEEK_STOP CLAUDE_SESSION_STOP CLAUDE_DAILY_CALLS CLAUDE_WEEKLY_CALLS
""".split()


def guarded_connect(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if isinstance(address, tuple) and host not in LOCAL:
        raise AssertionError(f"a test tried to reach {host}")
    return real_connect(self, address)


def guarded_lookup(host, *args, **kwargs):
    if host not in LOCAL:
        raise AssertionError(f"a test tried to look up {host}")
    return real_lookup(host, *args, **kwargs)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_lookup)
    for name in BOT_VARIABLES:  # what happens to be set on this machine must not change a test
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fresh_logging():
    """`setup` changes logging for the whole process; put it back afterwards."""
    root, own = logging.getLogger(), logging.getLogger("forecast_bot")
    before = root.handlers[:], own.handlers[:], own.propagate, own.level, logging.raiseExceptions
    hooks = sys.excepthook, threading.excepthook, sys.unraisablehook
    yield
    root.handlers[:], own.handlers[:], own.propagate, level, logging.raiseExceptions = before
    own.setLevel(level)
    sys.excepthook, threading.excepthook, sys.unraisablehook = hooks
