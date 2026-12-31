"""The plan guard: decides whether Claude may be asked, and remembers every time it was.

The bot shares its owner's Claude plan, and the owner's own work comes first. Two things protect it. The bot counts
its own calls, which works even if everything else fails. And after each call it reads the plan's own meter and stops
for a while once that reaches a limit. When anything is unclear, the answer is no: the free models carry on alone.
"""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from forecast_bot.due import write_atomically
from forecast_bot.logs import SafeError

DAY = timedelta(days=1)
WEEK = timedelta(days=7)
SESSION = timedelta(hours=5)
SLACK = timedelta(hours=1)  # a reset time may lie this much further away than its window is long
MEMORY = timedelta(days=30)  # calls older than this are forgotten

CREDITS = "paid usage credits were in use"


class ClaudeSkipped(SafeError):
    """The guard said no. The message is the reason, in fixed words."""


class StateError(SafeError):
    """The record of earlier calls can't be read or written."""


# --- settings ---------------------------------------------------------------------------------------------------


def _number(raw: str | None) -> tuple[float | None, bool]:
    """A setting as a number (None if it is missing, unreadable or negative), and whether it had a percent sign."""
    text = (raw or "").strip().replace(",", ".")  # 0,40 is how 0.40 is written in French
    percent = text.endswith("%")
    try:
        value = float(text.removesuffix("%"))
    except ValueError:
        return None, percent
    return (value if math.isfinite(value) and value >= 0 else None), percent


def _share(raw: str | None, default: float, ceiling: float) -> float:
    """A part of the plan. 50, 50% and 0.50 mean the same; from 1 upwards a number is a percentage."""
    value, percent = _number(raw)
    if value is None:
        return default
    return min(value / 100 if percent or value >= 1 else value, ceiling)


def _count(raw: str | None, default: int, ceiling: int) -> int:
    value, _ = _number(raw)
    return default if value is None else int(min(value, ceiling))


def _level(raw: str | None, default: int, ceiling: int) -> int:
    """The main switch. Anything written here that isn't a number, such as `off`, also means 0."""
    if not (raw or "").strip():
        return default
    return _count(raw, 0, ceiling)


@dataclass(frozen=True)
class Limits:
    """How much of the plan the bot may use."""

    level: int = 1  # 0 = never ask Claude, 1 = one judgment for each question
    week_stop: float = 0.50  # no calls once the weekly meter reads this
    session_stop: float = 0.40  # no calls once the five-hour meter reads this
    daily_calls: int = 30  # most calls in any 24 hours
    weekly_calls: int = 90  # most calls in any 7 days

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Limits:
        base, top = cls(), CEILINGS
        return cls(
            level=_level(env.get("CLAUDE_LEVEL"), base.level, top.level),
            week_stop=_share(env.get("CLAUDE_WEEK_STOP"), base.week_stop, top.week_stop),
            session_stop=_share(env.get("CLAUDE_SESSION_STOP"), base.session_stop, top.session_stop),
            daily_calls=_count(env.get("CLAUDE_DAILY_CALLS"), base.daily_calls, top.daily_calls),
            weekly_calls=_count(env.get("CLAUDE_WEEKLY_CALLS"), base.weekly_calls, top.weekly_calls),
        )


# No setting can go above these, so a typo can only make the bot stricter.
CEILINGS = Limits(level=1, week_stop=0.60, session_stop=0.50, daily_calls=40, weekly_calls=120)


# --- the meter --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """What the plan's meter said after a call. Shares run from 0 to 1; None means it did not say."""

    week: float | None = None
    week_reset: datetime | None = None
    session: float | None = None
    session_reset: datetime | None = None
    refused: str = ""  # the limit that refused the call: "week", "session" or "unknown"
    credits: bool = False  # paid usage credits are in use


# --- memory -----------------------------------------------------------------------------------------------------


@dataclass
class Memory:
    """What the state file holds. It lies on a public branch, so it has times and question ids and nothing else."""

    calls: list[tuple[datetime, int | None]] = field(default_factory=list)
    paused_until: datetime | None = None
    off: str = ""
    # Set while a run is under way. If the next run still finds it, the calls of that run were never saved.
    open_since: datetime | None = None

    @classmethod
    def load(cls, path: Path) -> Memory:
        """The saved memory, or an empty one if there is no file yet. A file that makes no sense is an error."""
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            calls = [(_time(call["at"]), call["question"]) for call in raw["calls"]]
            if any(not isinstance(question, int | None) for _, question in calls):
                raise ValueError
            if raw["off"] not in ("", CREDITS):
                raise ValueError
            return cls(calls, _time(raw["paused_until"], True), raw["off"], _time(raw["open_since"], True))
        except FileNotFoundError:
            return cls()
        except Exception:
            raise StateError("the record of earlier calls can't be read") from None

    def save(self, path: Path, now: datetime) -> None:
        content = {
            "calls": [{"at": at.isoformat(), "question": question} for at, question in self.calls if at > now - MEMORY],
            "paused_until": self.paused_until.isoformat() if self.paused_until else None,
            "off": self.off,
            "open_since": self.open_since.isoformat() if self.open_since else None,
        }
        try:
            write_atomically(path, content)
        except Exception:
            raise StateError("the record of earlier calls can't be written") from None

    def count(self, now: datetime, span: timedelta) -> int:
        """Calls in the last `span`. One exactly that old still counts, and so does one dated in the future."""
        return sum(1 for at, _ in self.calls if at >= now - span)


def _time(value: str | None, may_be_missing: bool = False) -> datetime | None:
    if value is None and may_be_missing:
        return None
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError
    return moment.astimezone(UTC)


# --- the guard --------------------------------------------------------------------------------------------------


class Verdict(NamedTuple):
    ok: bool
    reason: str = ""


class PlanGuard:
    """`allow` before a call, `reserve` as it starts, `settle` when it ends. `call` does all three under one lock."""

    def __init__(self, path: Path, limits: Limits, has_token: bool, ready: bool) -> None:
        self.path = path
        self.limits = limits
        self.has_token = has_token
        self.ready = ready  # the workflow confirmed that the memory of earlier runs is in place
        self.notes: set[str] = set()  # for the run summary
        self.last_reading: Reading | None = None  # only the plan test looks at this; it is never saved or logged
        self._turn = threading.Lock()

    def allow(self, now: datetime, question: int | None = None) -> Verdict:
        """Whether a call may start now, and if not, why."""
        limits = self.limits
        if limits.level < 1:
            return Verdict(False, "switched off by CLAUDE_LEVEL")
        if min(limits.week_stop, limits.session_stop) <= 0:
            return Verdict(False, "a stop is set to 0")
        if not self.has_token:
            return Verdict(False, "no Claude token")
        if not self.ready:
            return Verdict(False, "the record of earlier calls was not restored")
        try:
            memory = Memory.load(self.path)
        except StateError as error:
            return Verdict(False, str(error))
        if memory.off:
            return Verdict(False, f"switched off for good: {memory.off}")
        if memory.paused_until and now < memory.paused_until:
            return Verdict(False, f"paused until {memory.paused_until:%Y-%m-%d %H:%M} UTC")
        if memory.count(now, DAY) >= limits.daily_calls:
            return Verdict(False, "the most calls for 24 hours were made")
        if memory.count(now, WEEK) >= limits.weekly_calls:
            return Verdict(False, "the most calls for 7 days were made")
        if question is not None and any(asked == question for _, asked in memory.calls):
            return Verdict(False, "already asked about this question")
        return Verdict(True)

    def reserve(self, now: datetime, question: int | None = None) -> None:
        """Write the call down before it starts, so that a crash still counts it."""
        memory = Memory.load(self.path)
        memory.calls.append((now, question))
        memory.save(self.path, now)

    def settle(self, reading: Reading | None, now: datetime) -> None:
        """Read the meter after a call, and pause or stop if it says so."""
        self.last_reading = reading
        if reading is None:
            self.notes.add("Claude's meter was not readable; the call counts still hold.")
            return
        if reading.week is None and not reading.refused:
            self.notes.add("Claude's weekly meter was not readable; the call counts still hold.")
        memory = Memory.load(self.path)
        ends = []
        if reading.credits:
            memory.off = CREDITS
        if reading.refused == "unknown":
            ends.append(now + DAY)
        if reading.refused == "week" or _reached(reading.week, self.limits.week_stop):
            ends.append(_end(reading.week_reset, now, WEEK, unknown=DAY))
        if reading.refused == "session" or _reached(reading.session, self.limits.session_stop):
            ends.append(_end(reading.session_reset, now, SESSION, unknown=SESSION))
        if not ends and not reading.credits:
            return
        if ends:
            memory.paused_until = max(ends + [memory.paused_until or now])
        memory.save(self.path, now)

    def call(self, clock: Callable[[], datetime], question: int | None, ask: Callable):
        """Ask once if the guard allows it. `ask` returns an answer that carries its meter reading.

        The lock is held from the check to the reading. Two questions can't pass the same limit together, so the
        bot can overshoot a stop by one call at most.
        """
        with self._turn:
            verdict = self.allow(clock(), question)
            if not verdict.ok:
                raise ClaudeSkipped(verdict.reason)
            self.reserve(clock(), question)
            reading = None
            try:
                answer = ask()
                reading = answer.reading
                return answer
            finally:
                self.settle(reading, clock())

    def begin_run(self, now: datetime) -> None:
        """Mark the memory as in use. The workflow saves this mark before a run may ask Claude anything.

        A mark left by an earlier run means that its calls were lost, for example because the machine died. They are
        then assumed to be as many as a day allows, which also keeps Claude quiet for the next 24 hours.
        """
        memory = Memory.load(self.path)
        if memory.open_since:
            memory.calls += [(now, None)] * self.limits.daily_calls
        memory.open_since = now
        memory.save(self.path, now)

    def end_run(self, now: datetime) -> None:
        memory = Memory.load(self.path)
        memory.open_since = None
        memory.save(self.path, now)


def _reached(share: float | None, stop: float) -> bool:
    return share is not None and share >= stop


def _end(reset: datetime | None, now: datetime, window: timedelta, unknown: timedelta) -> datetime:
    """When a pause ends: at the reset, or after `unknown` if the reset time is missing, past or too far away."""
    if reset is not None and now < reset <= now + window + SLACK:
        return reset
    return now + unknown
