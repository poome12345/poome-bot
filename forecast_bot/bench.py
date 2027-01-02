"""The bench: other judges answer the same question from the same facts.

Their answers go into the encrypted notes and never into the forecast. So every model that could get a job as a judge
is measured against the ones that have it, without a second search and for one request each. `harness/team.json` says
who waits for a trial.

`team:a+b+c` stands for the judges of a planned upgrade, and they work as they would live: two answers from different
models, each from the first one that has quota left.
"""

from __future__ import annotations

import copy
import logging
from pathlib import Path

from forecast_bot.claude_plan import ClaudePlan
from forecast_bot.config import EFFORTS, Settings
from forecast_bot.llm import CachingModel, Gemini, GeminiPool, RateLimiter
from forecast_bot.logs import describe
from forecast_bot.loop import Member
from forecast_bot.pipeline import Forecast, Forecaster
from forecast_bot.questions import Question
from forecast_bot.replay import TEAM, KeptClaude

log = logging.getLogger(__name__)

ANSWERS = 2  # of a team for each question


class Bench:
    def __init__(self, judges: dict[str, object]) -> None:
        self.judges = judges  # by the name under which their answers are noted

    @classmethod
    def build(cls, names: str, settings: Settings, claude: ClaudePlan | None, cache_dir: Path | None = None) -> Bench:
        """From names separated by commas. `claude-opus-5-6:high` asks Claude with another effort, within the guard."""
        judges: dict[str, object] = {}
        limiter, key, seconds = RateLimiter(settings.gemini_rpm), settings.gemini_api_key, settings.gemini_timeout
        for name in filter(None, (name.strip() for name in names.split(","))):
            short = "team" if name.startswith(TEAM) else name.replace(":", "-")
            kept = cache_dir / f"bench-{short}.jsonl" if cache_dir else None
            if not name.startswith("claude-"):
                # A strong model has about 20 requests a day, and refused ones count: a team passes over who is busy.
                more = {"retry_budget": 0} if short == "team" else {}
                members = name.removeprefix(TEAM).split("+")
                pool = GeminiPool([Gemini(one, key, limiter=limiter, timeout=seconds, **more) for one in members])
                judges[TEAM if short == "team" else name] = CachingModel(pool, kept) if kept else pool
            elif claude:
                model, _, effort = name.partition(":")
                effort = effort if effort in EFFORTS else settings.claude_effort
                judge = ClaudePlan(claude.guard, settings.claude_token, model, effort, claude.clock)
                judges[f"{model}:{effort}"] = KeptClaude(judge, kept) if kept else judge
        return cls(judges)

    def answers(self, forecaster: Forecaster, question: Question, forecast: Forecast) -> list[Member]:
        """One forecast by each judge, from the facts that the forecast itself was made from. It never fails the run."""
        found, study = [], forecast.study
        for name, judge in self.judges.items() if study else ():
            other = copy.copy(forecaster)
            try:
                if name.startswith("claude-"):
                    other.claude = judge
                    members, _ = other._judge(question, study, study.today, replay=True)
                else:
                    other.second, members, heard = judge, [], copy.copy(study)
                    for _ in range(ANSWERS if name == TEAM else 1):
                        heard.members = [*study.members, *members]  # nobody is asked twice
                        members += other._second_forecast(question, heard, study.today) if judge.usable() else []
            except Exception as error:
                log.warning("question %d: %s on the bench failed: %s", question.question_id, name, describe(error))
                continue
            named = [TEAM + member.model if name == TEAM else name for member in members]
            found += [Member(said, one.text, one.value) for said, one in zip(named, members, strict=True)]
        return found
