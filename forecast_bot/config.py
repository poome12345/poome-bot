"""Settings read from environment variables, with the defaults the bot runs on.

A value that can't be read falls back to its default, so a typo never stops the bot. The settings that protect the
Claude plan are in plan_guard.py, because they have ceilings of their own.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)

PRACTICE = "bot-testing-area"
LIVE = "live"  # stands for MiniBench plus every FutureEval bot tournament that is open now
EFFORTS = ("low", "medium", "high")  # the levels above these would eat the plan


def _list(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    """Comma-separated names. An unset repository variable arrives as an empty string and means the default."""
    if not (value or "").strip():
        return default
    if value.strip().lower() == "none":
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _number(env: Mapping[str, str], key: str, default: float, low: float = 0.0, high: float = math.inf) -> float:
    raw = (env.get(key) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not low <= value <= high:
        log.warning("%s is not a number the bot can use; using %g", key, default)
        return default
    return value


def _choice(env: Mapping[str, str], key: str, allowed: tuple[str, ...], default: str) -> str:
    value = (env.get(key) or default).strip().lower()
    if value not in allowed:
        log.warning("%s must be one of %s; using %s", key, ", ".join(allowed), default)
        return default
    return value


@dataclass(frozen=True)
class Settings:
    # Secrets. `repr=False` keeps them out of any message that prints the settings.
    metaculus_token: str = field(default="", repr=False)
    gemini_api_key: str = field(default="", repr=False)
    keenable_api_key: str = field(default="", repr=False)
    asknews_client_id: str = field(default="", repr=False)
    asknews_secret: str = field(default="", repr=False)
    fred_api_key: str = field(default="", repr=False)
    claude_token: str = field(default="", repr=False)

    # What to forecast. The default is Metaculus's practice area, so a new bot can't go live by accident.
    tournaments: tuple[str, ...] = (PRACTICE,)

    # The free models, best first. Free quotas count per model, so each one is more capacity.
    gemini_model: str = "gemini-3.8-flash"
    gemini_fallback_models: tuple[str, ...] = (
        "gemini-3.7-flash",
        "gemini-3.5-flash",
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
    )
    gemini_rpm: float = 10.0  # requests a minute this bot sends
    gemini_timeout: float = 120.0  # seconds one request may take
    gemini_retry_budget: float = 150.0  # seconds one call may spend retrying

    claude_model: str = "claude-opus-5-6"
    claude_effort: str = "medium"

    web_search: str = "searxng"  # "searxng" starts a container on the first question; "off" leaves it out
    searxng_url: str = ""  # a running SearXNG to use instead of starting one

    binary_clamp: tuple[float, float] = (0.03, 0.97)
    # Weight of the mean on a yes/no question; the rest goes to 50%. 1 leaves the mean alone.
    binary_shrink: float = 1.0
    mc_floor: float = 0.01
    tail_widening: float = 1.25

    # Questions closing sooner than this are skipped: there is no time to finish.
    min_minutes_before_close: float = 8.0
    # A run stops starting questions after this long, so it ends before the workflow's time limit.
    run_budget_minutes: float = 35.0
    # Questions worked on at the same time. Claude is still asked one question at a time.
    workers: int = 3
    state_dir: Path = Path("state")

    @property
    def models(self) -> tuple[str, ...]:
        """Every free model once, in order of preference."""
        return tuple(dict.fromkeys((self.gemini_model, *self.gemini_fallback_models)))

    @property
    def secrets(self) -> tuple[str, ...]:
        """Every secret value the bot holds, so that text on its way out can be searched for them."""
        return tuple(value for item in fields(self) if not item.repr and (value := getattr(self, item.name)))

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        base = cls()

        def secret(key: str) -> str:
            return (env.get(key) or "").strip()  # a pasted key often brings a line break with it

        model = (env.get("CLAUDE_MODEL") or "").strip()
        return cls(
            metaculus_token=secret("METACULUS_TOKEN"),
            gemini_api_key=secret("GEMINI_API_KEY"),
            keenable_api_key=secret("KEENABLE_API_KEY"),
            asknews_client_id=secret("ASKNEWS_CLIENT_ID"),
            asknews_secret=secret("ASKNEWS_SECRET"),
            fred_api_key=secret("FRED_API_KEY"),
            claude_token=secret("CLAUDE_CODE_OAUTH_TOKEN"),
            tournaments=_list(env.get("TOURNAMENTS"), base.tournaments),
            gemini_model=(env.get("GEMINI_MODEL") or "").strip() or base.gemini_model,
            gemini_fallback_models=_list(env.get("GEMINI_FALLBACK_MODELS"), base.gemini_fallback_models),
            gemini_rpm=_number(env, "GEMINI_RPM", base.gemini_rpm),
            gemini_timeout=_number(env, "GEMINI_TIMEOUT", base.gemini_timeout, 1),
            gemini_retry_budget=_number(env, "GEMINI_RETRY_BUDGET", base.gemini_retry_budget),
            claude_model=model if re.fullmatch(r"claude-[a-z0-9.-]+", model) else base.claude_model,
            claude_effort=_choice(env, "CLAUDE_EFFORT", EFFORTS, base.claude_effort),
            web_search=_choice(env, "WEB_SEARCH", ("searxng", "off"), base.web_search),
            searxng_url=(env.get("SEARXNG_URL") or "").strip(),
            binary_shrink=_number(env, "BINARY_SHRINK", base.binary_shrink, 0, 1),
            run_budget_minutes=_number(env, "RUN_BUDGET_MINUTES", base.run_budget_minutes),
            workers=int(_number(env, "WORKERS", base.workers, 1, 8)),
            state_dir=Path((env.get("STATE_DIR") or "").strip() or base.state_dir),
        )
