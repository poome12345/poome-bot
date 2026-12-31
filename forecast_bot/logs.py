"""What the bot may say in public.

Anyone can read the logs of a public repository while its questions are still open. So only this package's own lines
are printed, an error is named but not quoted, and anything shaped like a key is cut from a comment before it is sent.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
import traceback
import warnings
from collections.abc import Iterable
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
REMOVED = "[removed]"

_KEY_SHAPES = re.compile(
    r"""
      -----BEGIN[ A-Z]*PRIVATE\ KEY-----[\s\S]*?(?:-----END[ A-Z]*PRIVATE\ KEY-----|\Z)
    | \b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}                          # Anthropic, OpenAI, OpenRouter
    | \bAIza[A-Za-z0-9_-]{20,}                                   # Google
    | \b(?:gh[pousr]_|github_pat_|xox[abprs]-)[A-Za-z0-9_-]{10,} # GitHub, Slack
    | \beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*  # signed web tokens
    | \b(?i:bearer|token)\s+[A-Za-z0-9._~+/-]{20,}=*
    | (?i:api[_-]?key|access[_-]?token|client[_-]?secret|secret|password|token)["']?\s*[=:]\s*["']?[^\s"'&,;]{8,}
    | \b[0-9A-Fa-f]{32,}\b
    | \b(?=[A-Za-z0-9_]*[0-9])(?=[A-Za-z0-9_]*[a-z])(?=[A-Za-z0-9_]*[A-Z])[A-Za-z0-9_]{32,}
    """,
    re.VERBOSE,
)


class SafeError(RuntimeError):
    """An error that may be logged: its message holds only fixed words, model names, API paths and status codes."""


def describe(error: BaseException) -> str:
    """An error in words that are safe to publish: its kind and where in this package it happened."""
    if isinstance(error, SafeError):
        return str(error)
    frames = [f for f in traceback.extract_tb(error.__traceback__) if Path(f.filename).resolve().parent == PACKAGE]
    where = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    status = getattr(getattr(error, "response", None), "status_code", None)
    return type(error).__name__ + (f" {status}" if isinstance(status, int) else "") + where


def scrub(text: str, secrets: Iterable[str] = ()) -> str:
    """The text without the bot's own secrets and without anything shaped like a key."""
    for secret in secrets:
        if len(secret) >= 6:
            text = text.replace(secret, REMOVED)
    return _KEY_SHAPES.sub(REMOVED, text)


def setup() -> None:
    """Print this package's log lines and nothing else: other libraries put addresses, and keys in them, in theirs."""
    logging.raiseExceptions = False
    warnings.simplefilter("ignore")
    logging.getLogger().handlers[:] = [logging.NullHandler()]
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    own = logging.getLogger("forecast_bot")
    own.handlers[:] = [handler]
    own.setLevel(logging.INFO)
    own.propagate = False
    sys.excepthook = lambda kind, error, trace: own.error("stopped: %s", describe(error))
    threading.excepthook = lambda args: own.error("a helper thread stopped: %s", describe(args.exc_value))
    sys.unraisablehook = lambda args: None
