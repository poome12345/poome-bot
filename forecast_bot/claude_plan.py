"""Asks Claude through Claude Code, signed in with the owner's plan. Every call goes through the plan guard.

One call is one request with a bounded answer. Left alone, Claude Code repeats a refused request up to ten times, and
when an answer hits the output limit it asks for more, up to three times. Both are turned off or cut short here.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from forecast_bot.llm import LlmError, Reply
from forecast_bot.plan_guard import ClaudeSkipped, PlanGuard, Reading
from forecast_bot.prompts import RULES

VERSION = "2.1.358"  # the Claude Code version this was tested with; the workflows install exactly this one
TIMEOUT = 240.0  # seconds
MAX_OUTPUT_TOKENS = 16_000  # thinking included; an eighth of what Claude Code allows by itself


@dataclass(frozen=True)
class Answer:
    text: str = ""
    error: str = ""  # fixed words only, because it is logged
    reading: Reading | None = None


class ClaudePlan:
    def __init__(
        self,
        guard: PlanGuard,
        token: str,
        model: str = "claude-opus-5-6",
        effort: str = "medium",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        timeout: float = TIMEOUT,
        binary: str = "claude",
        base_url: str = "",  # tests only: the command line never sets it
    ) -> None:
        self.name = model
        self.guard = guard
        self.effort = effort
        self.clock = clock
        self.timeout = timeout
        self.binary = binary
        self._token = token
        self._base_url = base_url

    def complete(
        self, prompt: str, temperature: float = 0.5, as_json: bool = False, question: int | None = None
    ) -> Reply:
        """One judgment, or ClaudeSkipped with the reason. Claude Code has no setting for the temperature."""
        if not self.installed():
            raise ClaudeSkipped("Claude Code is not installed")
        answer = self.guard.call(self.clock, question, lambda: self.ask(prompt))
        if answer.error:
            raise LlmError(f"{self.name}: {answer.error}")
        return Reply(answer.text, self.name)

    def installed(self) -> bool:
        return shutil.which(self.binary) is not None

    def command(self) -> list[str]:
        """The arguments. Never add --bare: it ignores the plan's sign-in and would need a paid key."""
        return [
            self.binary, "-p",
            "--model", self.name,
            "--effort", self.effort,
            "--tools", "",
            "--system-prompt", RULES,
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--setting-sources", "",
            "--no-session-persistence",
            "--output-format", "stream-json",
            "--verbose",
        ]  # fmt: skip

    def environment(self, home: str) -> dict[str, str]:
        """Built from nothing, so that no API key can get in: Claude Code would use it first, and it costs money."""
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": home,
            "CLAUDE_CONFIG_DIR": str(Path(home, "config")),
            "CLAUDE_CODE_OAUTH_TOKEN": self._token,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_MAX_RETRIES": "0",
            "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_OUTPUT_TOKENS),
            # Each call stands alone, so a cache would never be read, and filling a one-hour cache costs extra.
            "DISABLE_PROMPT_CACHING": "1",
        }
        if self._base_url:
            env["ANTHROPIC_BASE_URL"] = self._base_url
        return env

    def ask(self, prompt: str) -> Answer:
        """Run Claude Code once in an empty folder and read what it prints. Only the guard should call this."""
        events: list[dict] = []
        out_of_time = threading.Event()
        with tempfile.TemporaryDirectory(prefix="claude-", ignore_cleanup_errors=True) as home:
            for name in ("work", "config"):
                Path(home, name).mkdir()
            process = subprocess.Popen(
                self.command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=Path(home, "work"),
                env=self.environment(home),
                start_new_session=True,  # its own process group, so that everything it starts can be stopped
            )

            def stop_late() -> None:
                out_of_time.set()
                _kill_group(process)

            timer = threading.Timer(self.timeout, stop_late)
            timer.start()
            try:
                process.stdin.write(prompt.encode())
                process.stdin.close()
                for line in process.stdout:
                    events.append(_event(line))
                    if events[-1].get("type") == "user":  # it is about to ask for the rest of a cut-off answer
                        break
            except OSError:
                pass  # it ended before it read the prompt; what it printed tells why
            finally:
                timer.cancel()
                _kill_group(process)
                process.wait()
                process.stdout.close()
        answer = read_answer(events)
        if out_of_time.is_set() and not answer.text:
            return Answer(error=f"no answer in {self.timeout:.0f} seconds", reading=answer.reading)
        return answer


def _kill_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


# --- reading the output -----------------------------------------------------------------------------------------


def _event(line: bytes) -> dict:
    """One line of output as an object; an empty one if the line is anything else."""
    try:
        event = json.loads(line)
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def read_answer(events: list[dict]) -> Answer:
    """The answer and the meter in what Claude Code printed."""
    reading = read_meter(events)
    result = next((event for event in reversed(events) if event.get("type") == "result"), None)
    if result and result.get("api_error_status") == 429 and not (reading and reading.refused):
        reading = replace(reading or Reading(), refused="unknown")
    if result is None:
        cut_off = any(event.get("type") == "user" for event in events)
        return Answer(error="the answer was cut off" if cut_off else "no answer", reading=reading)
    text = result.get("result")
    if result.get("is_error") is not False or not isinstance(text, str) or not text.strip():
        return Answer(error=_failure(result), reading=reading)
    return Answer(text, reading=reading)


def _failure(result: dict) -> str:
    """What went wrong, without Claude Code's own words."""
    status = result.get("api_error_status")
    if status in (401, 403):
        return "the sign-in was refused; make a new token (SETUP.md)"
    if status == 429:
        return "the plan refused the call"
    return (
        f"HTTP {status}"
        if isinstance(status, int) and not isinstance(status, bool)
        else "an error instead of an answer"
    )


def read_meter(events: Iterable[dict]) -> Reading | None:
    """The plan's meter from the `rate_limit_event` lines, or None if none can be read.

    The last value for each window wins. Paid credits count if any line reports them.
    """
    found: dict[str, tuple[float | None, datetime | None]] = {}
    refused, credits = "", False
    for event in events:
        info = event.get("rate_limit_info")
        if event.get("type") != "rate_limit_event" or not isinstance(info, dict):
            continue
        credits = credits or str(info.get("isUsingOverage")).strip().lower() not in ("false", "none", "0", "")
        windows = info.get("unifiedWindows")
        windows = dict(windows) if isinstance(windows, dict) else {}
        kind = info.get("rateLimitType")
        if isinstance(kind, str) and "utilization" in info:  # the flat form: one window in each line
            windows.setdefault(kind, info)
        latest: dict[str, tuple[float | None, datetime | None]] = {}
        refused = (_window(kind) or "unknown") if info.get("status") == "rejected" else ""
        for name, window in windows.items():
            which = _window(name)
            if not which or not isinstance(window, dict):
                continue
            share, reset = _fraction(window.get("utilization")), _moment(window.get("resetsAt"))
            if which not in latest or (share or 0) > (latest[which][0] or 0):  # of two weekly windows, the fuller one
                latest[which] = share, reset
            if window.get("status") == "rejected" and refused in ("", "unknown"):
                refused = which
        if refused in ("week", "session") and refused not in latest:
            latest[refused] = None, _moment(info.get("resetsAt"))
        found.update({name: value for name, value in latest.items() if value[0] is not None or name not in found})
    if not credits and not refused and all(share is None for share, _ in found.values()):
        return None
    week, week_reset = found.get("week", (None, None))
    session, session_reset = found.get("session", (None, None))
    return Reading(week, week_reset, session, session_reset, refused, credits)


def _window(name: object) -> str:
    if not isinstance(name, str):
        return ""
    return "week" if name.startswith("seven_day") else "session" if name.startswith("five_hour") else ""


def _fraction(value: object) -> float | None:
    """A meter value as a share from 0 to 1 or a little over. Above 2 it must be a percentage."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number / 100 if number > 2 else number


def _moment(value: object) -> datetime | None:
    """A reset time: seconds or milliseconds since 1970, or an ISO date."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except ValueError:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    try:
        return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, UTC)
    except (ValueError, OverflowError, OSError):
        return None
