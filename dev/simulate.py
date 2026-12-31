"""Plays whole MiniBench rounds with the real bot and a pretend world, and checks what the bot promised.

    python dev/simulate.py --seeds 40

Real: finding due questions, the pipeline, the plan guard, reading the meter, the state files, posting. Pretend: the
clock, Metaculus, the models with their daily quotas, the searches, the owner's Claude plan and GitHub.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from forecast_bot.claude_plan import ClaudePlan, read_answer  # noqa: E402
from forecast_bot.config import Settings  # noqa: E402
from forecast_bot.due import Posted, due_questions  # noqa: E402
from forecast_bot.llm import GeminiPool, LlmError, QuotaExhausted, Reply  # noqa: E402
from forecast_bot.loop import FreeLoop  # noqa: E402
from forecast_bot.pipeline import Forecaster  # noqa: E402
from forecast_bot.plan_guard import Limits, PlanGuard  # noqa: E402
from forecast_bot.prompts import PERCENTILES  # noqa: E402
from forecast_bot.questions import Question  # noqa: E402
from forecast_bot.research import HEADLINE, Source  # noqa: E402
from forecast_bot.run import forecast_all  # noqa: E402

START = datetime(2027, 1, 11, 15, tzinfo=UTC)
DAYS, QUESTIONS, OPEN_FOR, PAUSE = 2.5, 60, timedelta(hours=3), timedelta(minutes=25)
FLASH = ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3-flash-preview")
LITE = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")
LIMITS = Limits()


@dataclass(frozen=True)
class Case:
    name: str
    lost_runs: float = 0.0
    outage: bool = False
    flash_works: bool = True
    lite_works: bool = True
    claude_refuses: bool = False
    week_starts_at: float = 0.10
    metaculus_forgets: bool = False


CASES = (
    Case("normal"),
    Case("10% of runs lost", lost_runs=0.10),
    Case("one 90-minute outage", outage=True),
    Case("all Flash models out of quota", flash_works=False),
    Case("Claude refusing", claude_refuses=True),
    Case("weekly meter starts at 45%", week_starts_at=0.45),
    Case("no free model at all", flash_works=False, lite_works=False),
    Case("Metaculus forgets our forecasts", metaculus_forgets=True),
)


class MachineDied(BaseException):
    """The runner is gone. Nothing in the bot may catch this, and nothing after it is saved."""


@dataclass
class Report:
    forecast: int = 0
    missed: int = 0
    missed_without_reason: int = 0  # a run worked on it and some model was up
    missed_without_run: int = 0  # no run came while it was open
    twice: int = 0
    late: int = 0
    claude_calls: int = 0
    most_in_a_day: int = 0
    most_in_a_week: int = 0
    calls_after_a_stop: int = 0
    calls_after_a_lost_stop: int = 0  # the machine that saw the stop died before it could save it
    highest_meter_asked_at: float = 0.0
    runs: int = 0
    lost: int = 0


class World:
    """One round. `play` runs it to the end and returns the report."""

    def __init__(self, case: Case, seed: int, folder: Path) -> None:
        self.case, self.pick, self.folder = case, random.Random(f"{case.name}{seed}"), folder
        self.now, self.lock, self.report = START, threading.Lock(), Report()
        self.branch: dict[str, str] = {}  # the state branch
        self.questions = [self._question(number) for number in range(1, QUESTIONS + 1)]
        self.done: dict[int, datetime] = {}
        self.chances: dict[int, bool] = {}  # questions a run worked on, and whether any model was up then
        self.used: Counter = Counter()  # free requests by model and day
        self.dies_after, self.dead = 0, False
        # The owner's plan: a weekly window and a five-hour one, both also filled by the owner's own work.
        self.week, self.session = case.week_starts_at, 0.0
        self.week_reset = START + timedelta(days=self.pick.uniform(3, 7))
        self.session_reset = START
        self.own_work = sorted(
            START + timedelta(hours=self.pick.uniform(0, 72)) for _ in range(self.pick.randrange(5, 40))
        )
        self.calls: list[datetime] = []
        self.stopped_until, self.stop_was_lost, self.saw_stop_in_run = START, False, False
        begins = START + timedelta(days=self.pick.uniform(0, DAYS))
        self.outage = (begins, begins + timedelta(minutes=90)) if case.outage else (START, START)

    def _question(self, number: int) -> Question:
        opened = START + timedelta(days=self.pick.uniform(0, DAYS))
        kind = self.pick.choice(["binary"] * 3 + ["multiple_choice", "numeric"])
        extra = {"options": ("Red", "Green", "Blue")} if kind == "multiple_choice" else {}
        extra |= {"lower": 0.0, "upper": 100.0, "open_upper": True} if kind == "numeric" else {}
        title = f"Will event number {number} happen?"
        return Question(
            number, number, kind, title, f"https://m/{number}/", open_time=opened, close_time=opened + OPEN_FOR, **extra
        )

    def clock(self) -> datetime:
        return self.now

    def spend(self, low: float, high: float) -> None:
        with self.lock:
            self.now += timedelta(seconds=self.pick.uniform(low, high))

    # Metaculus

    def open_questions(self, tournament: str) -> list[Question]:
        known = {} if self.case.metaculus_forgets else self.done
        live = [q for q in self.questions if q.open_time <= self.now < q.close_time]
        return [replace(q, already_forecast=q.question_id in known) for q in live]

    def with_rules(self, question: Question) -> Question:
        return replace(question, resolution_criteria="It happens.")

    def post_forecast(self, question: Question, payload: dict) -> None:
        self.still_alive()
        if question.question_id in self.done:
            self.report.twice += 1
        if self.now >= question.close_time:
            self.report.late += 1
            raise RuntimeError("closed")
        self.done[question.question_id] = self.now
        self._maybe_die()

    def post_comment(self, post_id: int, text: str) -> None:
        self.spend(1, 3)

    # the owner's plan

    def _catch_up(self) -> None:
        """The windows that ended, and the work done since the last call. Each piece fills the window it is in."""
        while self.own_work and self.own_work[0] <= self.now:
            self._turn_over(self.own_work.pop(0))
            self.week += self.pick.uniform(0.002, 0.03)
            self.session += self.pick.uniform(0.02, 0.25)
        self._turn_over(self.now)

    def _turn_over(self, at: datetime) -> None:
        if at >= self.week_reset:
            self.week, self.week_reset = 0.0, self.week_reset + timedelta(days=7)
        if at >= self.session_reset:
            self.session, self.session_reset = 0.0, at + timedelta(hours=5)

    def ask_claude(self, prompt: str):
        self.still_alive()
        self._catch_up()
        if self.now < self.stopped_until:
            if self.stop_was_lost:
                self.report.calls_after_a_lost_stop += 1
            else:
                self.report.calls_after_a_stop += 1
        self.stop_was_lost = False
        self.calls.append(self.now)
        self.report.highest_meter_asked_at = max(self.report.highest_meter_asked_at, self.week)
        day, week = self.now - timedelta(days=1), self.now - timedelta(days=7)
        self.report.most_in_a_day = max(self.report.most_in_a_day, sum(at >= day for at in self.calls))
        self.report.most_in_a_week = max(self.report.most_in_a_week, sum(at >= week for at in self.calls))
        self.spend(40, 200)
        refused = self.case.claude_refuses
        if not refused:
            self.week += self.pick.uniform(0.001, 0.006)
            self.session += self.pick.uniform(0.005, 0.03)
        if refused or self.week >= LIMITS.week_stop:
            self.stopped_until, self.saw_stop_in_run = max(self.stopped_until, self.week_reset), True
        if self.session >= LIMITS.session_stop:
            self.stopped_until, self.saw_stop_in_run = max(self.stopped_until, self.session_reset), True
        self._maybe_die()
        windows = {
            "five_hour": {"utilization": round(self.session, 4), "resetsAt": self.session_reset.timestamp()},
            "seven_day": {
                "utilization": 1.0 if refused else round(self.week, 4),
                "resetsAt": self.week_reset.timestamp(),
            },
        }
        info = {"status": "rejected" if refused else "allowed", "rateLimitType": "seven_day", "unifiedWindows": windows}
        result = {"type": "result", "is_error": refused, "result": "refused" if refused else answer(prompt)}
        result |= {"api_error_status": 429} if refused else {}
        return read_answer([{"type": "rate_limit_event", "rate_limit_info": info}, result])

    # GitHub

    def _maybe_die(self) -> None:
        if self.dies_after:
            self.dies_after -= 1
            self.dead = not self.dies_after
        self.still_alive()

    def still_alive(self) -> None:
        """The questions that were waiting for a thread must not go on after the machine is gone."""
        if self.dead:
            raise MachineDied

    def _files(self, work: Path) -> dict[str, str]:
        return {path.name: path.read_text() for path in work.iterdir()}

    def run_once(self) -> None:
        """What forecast.yml does: restore, count, mark, forecast, save."""
        self.report.runs += 1
        self.saw_stop_in_run = False
        self.spend(40, 90)
        work = Path(tempfile.mkdtemp(dir=self.folder))
        for name, text in self.branch.items():
            (work / name).write_text(text)
        settings = Settings(tournaments=("minibench",), workers=1)
        posted = Posted(work / "posted.json")
        due, _ = due_questions(self, settings, self.now, posted)
        if not due:
            return
        guard = PlanGuard(work / "claude.json", LIMITS, has_token=True, ready=True)
        guard.begin_run(self.now)
        self.branch = self._files(work)
        free = [FreeModel(self, name) for name in (*FLASH, *LITE)]
        loop = FreeLoop(GeminiPool(free), self, settings, self.clock)
        second = GeminiPool(sorted(free, key=lambda model: "lite" not in model.name))
        forecaster = Forecaster(loop, second, settings, PretendClaude(self, guard), self.clock)
        try:
            outcomes = forecast_all(settings, self, forecaster, due, posted, self.clock)
        except MachineDied:
            self.report.lost += 1
            self.stop_was_lost = self.saw_stop_in_run
            return
        for outcome in outcomes:
            number, up = outcome.question.question_id, self.case.flash_works or self.case.lite_works
            self.chances[number] = self.chances.get(number, False) or up or "Claude skipped" not in outcome.status
        guard.end_run(self.now)
        self.branch = self._files(work)

    def play(self) -> Report:
        end = START + timedelta(days=DAYS) + OPEN_FOR
        while self.now < end:
            if self.outage[0] <= self.now < self.outage[1]:
                self.now = self.outage[1]
            self.dies_after, self.dead = 0, False
            if self.pick.random() < self.case.lost_runs:
                if self.pick.random() < 0.5:  # it never started, and the watchdog has to notice
                    self.report.lost += 1
                    self.now += timedelta(minutes=self.pick.uniform(45, 75))
                    continue
                self.dies_after = self.pick.randrange(1, 5)
            self.run_once()
            self.now += PAUSE + timedelta(seconds=self.pick.uniform(20, 60))
        report = self.report
        report.forecast, report.claude_calls = len(self.done), len(self.calls)
        missed = [q.question_id for q in self.questions if q.question_id not in self.done]
        report.missed = len(missed)
        report.missed_without_reason = sum(self.chances.get(number, False) for number in missed)
        report.missed_without_run = sum(number not in self.chances for number in missed)
        return report

    # research

    def first(self, question, as_of, today) -> list[Source]:
        self.spend(10, 60)
        return [Source(HEADLINE, f"News about {question.title}", "", "2027-01-10")]

    def follow(self, searches, pages, as_of, today) -> list[Source]:
        self.spend(10, 60)
        return [Source(HEADLINE, f"More about {' '.join(searches)}", "", "2027-01-11")]


def answer(prompt: str) -> str:
    """A fitting answer to any of the bot's prompts."""
    if "Percentile 50" in prompt:
        return "\n".join(f"Percentile {p:g}: {10 * i}" for i, p in enumerate(PERCENTILES, 1))
    return "Red: 50%\nGreen: 30%\nBlue: 20%" if "Red" in prompt else "Probability: 40%"


class FreeModel:
    resting = False

    def __init__(self, world: World, name: str) -> None:
        self.world, self.name, self.unusable = world, name, ""

    def complete(self, prompt: str, temperature: float = 0.5, as_json: bool = False) -> Reply:
        world, lite = self.world, self.name in LITE
        works = world.case.lite_works if lite else world.case.flash_works
        day = (world.now - timedelta(hours=8)).date()  # quotas start again at midnight Pacific
        if not works or world.used[self.name, day] >= (500 if lite else 20):
            self.unusable = "no daily quota left"
            raise QuotaExhausted(f"{self.name}: {self.unusable}")
        world.used[self.name, day] += 1
        world.spend(5, 45)
        if world.pick.random() < 0.05:
            raise LlmError(f"{self.name}: HTTP 503")
        if "not seen any news" in prompt:
            return Reply(json.dumps({"base_rate": "30%", "searches": ["a", "b"], "pages": []}), self.name)
        if as_json:
            missing = ["c"] if world.pick.random() < 0.5 else []
            return Reply(json.dumps({"facts": [], "missing": missing, "forecast": answer(prompt)}), self.name)
        return Reply(answer(prompt), self.name)


class PretendClaude(ClaudePlan):
    """The real Claude step with only the program itself replaced."""

    def __init__(self, world: World, guard: PlanGuard) -> None:
        super().__init__(guard, "token", clock=world.clock)
        self.world = world

    def installed(self) -> bool:
        return True

    def ask(self, prompt: str):
        return self.world.ask_claude(prompt)


def play(case: Case, seed: int) -> Report:
    with tempfile.TemporaryDirectory() as folder:
        return World(case, seed, Path(folder)).play()


def broken_promises(report: Report) -> list[str]:
    """What the bot promised and did not keep; empty when all is well."""
    checks = {
        "a question was forecast twice": report.twice,
        "a question was missed although a model was up": report.missed_without_reason,
        # Several lost machines in a row can cost a question. Without a lost one, the chain itself would be to blame.
        "a question was missed because no run came in time": 0 if report.lost else report.missed_without_run,
        "a forecast came after the close": report.late,
        "Claude was asked after a stop": report.calls_after_a_stop,
        "a lost stop was overshot by more than one call": max(0, report.calls_after_a_lost_stop - report.lost),
        "too many calls in 24 hours": max(0, report.most_in_a_day - LIMITS.daily_calls),
        "too many calls in 7 days": max(0, report.most_in_a_week - LIMITS.weekly_calls),
    }
    return [f"{promise} ({count})" for promise, count in checks.items() if count]


def table(results: dict[Case, list[Report]]) -> str:
    head = "case                             rounds  forecast  missed  twice  Claude calls  most/24h  after stop  meter"
    lines = [head, "-" * len(head)]
    for case, reports in results.items():
        total = {
            name: sum(getattr(r, name) for r in reports) for name in ("forecast", "missed", "twice", "claude_calls")
        }
        stops = sum(r.calls_after_a_stop for r in reports), sum(r.calls_after_a_lost_stop for r in reports)
        lines.append(
            f"{case.name:<33}{len(reports):>6}  {total['forecast']:>8}  {total['missed']:>6}  {total['twice']:>5}"
            f"  {total['claude_calls'] / len(reports):>7.1f}/round  {max(r.most_in_a_day for r in reports):>8}"
            f"  {f'{stops[0]} (+{stops[1]})':>10}  {max(r.highest_meter_asked_at for r in reports):>5.0%}"
        )
    lines.append(
        "missed: no model was left in any run that saw the question. meter: highest week when Claude was asked."
    )
    lines.append("after stop: calls made while the bot should wait (+ those after a stop that died with its machine).")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, default=20)
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    results = {case: [play(case, seed) for seed in range(args.seeds)] for case in CASES}
    print(table(results))
    broken = [f"{c.name}: {p}" for c, reports in results.items() for r in reports for p in broken_promises(r)]
    print("\n".join(broken) or "Every promise was kept in every round.")
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
