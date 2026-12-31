"""Command line. Heavy imports sit inside the commands, so `due` starts with little installed."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
from datetime import UTC, date, datetime
from pathlib import Path

from forecast_bot import logs
from forecast_bot.config import Settings

log = logging.getLogger("forecast_bot")


def now() -> datetime:
    return datetime.now(UTC)


def main(argv: list[str] | None = None) -> int:
    logs.setup()
    args = _parser().parse_args(argv)
    if args.command is _watch:  # its screen has no room for raw log lines, except for a crash
        log.handlers[0].setLevel(logging.ERROR)
    try:
        settings = Settings.from_env(os.environ)
        if args.tournament:
            settings = dataclasses.replace(settings, tournaments=tuple(args.tournament))
        return args.command(args, settings)
    except Exception as error:  # a traceback could print a forecast or a key into a public log
        log.error("stopped: %s", logs.describe(error))
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="forecast_bot")
    parser.add_argument("--tournament", action="append", help="overrides TOURNAMENTS; repeatable")
    commands = parser.add_subparsers(dest="name", required=True)

    due = commands.add_parser("due", help="print how many questions need a forecast")
    due.set_defaults(command=_due)

    run = commands.add_parser("run", help="forecast the questions that are due and post the forecasts")
    run.add_argument("--dry-run", action="store_true", help="forecast but post nothing")
    run.add_argument("--limit", type=int, help="at most this many questions")
    run.add_argument("--out", type=Path, help="with --dry-run: write the forecasts here (keep this file private)")
    run.add_argument("--sample", type=int, default=0, help="with --dry-run: use this many recently closed questions")
    run.set_defaults(command=_run)

    test = commands.add_parser("backtest", help="score the free models on resolved questions; posts nothing")
    test.add_argument("--source", choices=("manifold", "metaculus", "file"), default="manifold")
    test.add_argument("--file", type=Path, help="questions as JSON lines (with --source file)")
    test.add_argument("--save", type=Path, help="also write the questions as JSON lines")
    test.add_argument("--limit", type=int, default=30)
    test.add_argument("--closed-after", type=date.fromisoformat, required=True, help="set it after the model cutoff")
    test.add_argument("--out", type=Path, help="write one scored row for each question")
    test.add_argument("--workers", type=int, default=1, help="questions replayed at the same time")
    test.add_argument("--cache", type=Path, help="folder that keeps every model answer and all research")
    test.set_defaults(command=_backtest)

    plan = commands.add_parser("plan-test", help="ask Claude sample questions and print what they cost on the plan")
    plan.add_argument("--calls", type=int, default=10)
    plan.set_defaults(command=_plan_test)

    for name, words in (("state-begin", "mark the record of Claude calls as in use"), ("state-end", "clear that mark")):
        state = commands.add_parser(name, help=f"{words} (the workflow does this)")
        state.set_defaults(command=_state, begin=name == "state-begin")

    data = commands.add_parser("dataset", help="collect resolved Manifold questions and split them by close date")
    data.add_argument("--closed-after", type=date.fromisoformat, required=True)
    data.add_argument("--min-traders", type=int, default=20)
    data.add_argument("--min-days", type=float, default=3.0)
    data.add_argument("--holdout-fraction", type=float, default=0.5)
    data.add_argument("--out-dir", type=Path, required=True)
    data.set_defaults(command=_dataset)

    calibrate = commands.add_parser("calibrate", help="compare simple changes, and a constant 50%%, on scored rows")
    calibrate.add_argument("--tuning", type=Path, required=True, help="rows written by backtest --out")
    calibrate.add_argument("--holdout", type=Path, required=True)
    calibrate.set_defaults(command=_calibrate)

    watch = commands.add_parser("watch", help="watch the bot answer one question, step by step; posts nothing")
    watch.add_argument("question", nargs="*", help="a yes/no question; without one, you are asked for it")
    watch.add_argument("--closes", type=_day, metavar="YYYY-MM-DD", help="its last day (default: 30 days from now)")
    watch.add_argument("--rules", default="", help="how it resolves, in your own words")
    watch.add_argument("--demo", action="store_true", help="a show with made-up data: no key, no internet")
    watch.add_argument("--fast", action="store_true", help="with --demo: without the pauses")
    watch.set_defaults(command=_watch)
    return parser


def _due(args, settings: Settings) -> int:
    """Print the number of questions due, alone on standard output."""
    from forecast_bot.due import Posted, due_questions
    from forecast_bot.platform import Platform

    if not settings.metaculus_token:
        log.error("METACULUS_TOKEN is not set")
        return 1
    posted = Posted(settings.state_dir / "posted.json")
    questions, failures = due_questions(Platform(settings.metaculus_token), settings, now(), posted)
    if failures and not questions:
        return 1
    print(len(questions))
    return 0


def build_guard(settings: Settings):
    from forecast_bot.plan_guard import Limits, PlanGuard

    ready = os.environ.get("CLAUDE_STATE_READY") == "1"  # set by the workflow, and only when it is sure
    return PlanGuard(
        settings.state_dir / "claude.json", Limits.from_env(os.environ), bool(settings.claude_token), ready
    )


def build_claude(settings: Settings):
    from forecast_bot.claude_plan import ClaudePlan

    return ClaudePlan(
        build_guard(settings), settings.claude_token, settings.claude_model, settings.claude_effort, clock=now
    )


def build_forecaster(settings: Settings, claude=None, cache_dir: Path | None = None):
    import requests

    from forecast_bot.llm import CachingModel, Gemini, GeminiPool, RateLimiter
    from forecast_bot.loop import FreeLoop
    from forecast_bot.pipeline import Forecaster
    from forecast_bot.research import AskNews, Researcher
    from forecast_bot.websearch import Keenable, Searxng, SearxngService

    limiter = RateLimiter(settings.gemini_rpm)
    key, timeout, budget = settings.gemini_api_key, settings.gemini_timeout, settings.gemini_retry_budget
    models = [Gemini(name, key, limiter=limiter, timeout=timeout, retry_budget=budget) for name in settings.models]
    pool = GeminiPool(models)
    second = GeminiPool(sorted(models, key=lambda model: "lite" not in model.name))  # the big quotas first
    session = requests.Session()
    asknews = None
    if settings.asknews_client_id and settings.asknews_secret:
        try:
            asknews = AskNews(settings.asknews_client_id, settings.asknews_secret)
        except Exception as error:  # like every source it is optional, so it must not stop the bot
            log.warning("AskNews can't be used: %s", logs.describe(error))
    engines = [Keenable(session, settings.keenable_api_key)]
    if settings.web_search == "searxng":  # its container only starts with the first search
        engines.append(Searxng(SearxngService(settings.searxng_url), session))
    research = Researcher(session, engines, asknews, settings.fred_api_key)
    if cache_dir:  # every answer is kept, so a rerun never repeats a request
        from forecast_bot.backtest import CachingResearch

        cache_dir.mkdir(parents=True, exist_ok=True)
        pool = CachingModel(pool, cache_dir / "answers.jsonl")
        second = CachingModel(second, cache_dir / "second.jsonl")
        research = CachingResearch(research, cache_dir / "research.jsonl")
    return Forecaster(FreeLoop(pool, research, settings, now), second, settings, claude, now)


def _state(args, settings: Settings) -> int:
    guard = build_guard(settings)
    if args.begin:
        guard.begin_run(now())
    else:
        guard.end_run(now())
    return 0


def _plan_test(args, settings: Settings) -> int:
    from forecast_bot import plan_test

    return plan_test.run(build_claude(settings), now, args.calls)


def _run(args, settings: Settings) -> int:
    from forecast_bot.due import Posted, due_questions, tournaments
    from forecast_bot.platform import Platform
    from forecast_bot.run import forecast_all, write_summary

    if (args.sample or args.out) and not args.dry_run:
        log.error("--sample and --out need --dry-run")
        return 2
    if not settings.metaculus_token or not settings.gemini_api_key:
        log.error("METACULUS_TOKEN and GEMINI_API_KEY must both be set")
        return 1
    platform = Platform(settings.metaculus_token)
    posted = Posted(settings.state_dir / "posted.json")
    failures = 0
    if args.sample:
        names = tournaments(platform, settings, now())
        questions = [question for name in names for question in platform.recent_questions(name, args.sample)]
    else:
        questions, failures = due_questions(platform, settings, now(), posted)
    log.info("%d questions due", len(questions))
    claude = build_claude(settings)
    forecaster = build_forecaster(settings, claude)
    outcomes = forecast_all(
        settings, platform, forecaster, questions[: args.limit], posted, now, args.out, args.dry_run
    )
    notes = sorted(claude.guard.notes)
    for note in notes:
        log.info(note)
    write_summary(outcomes, notes)
    return 1 if failures or any(not outcome.ok for outcome in outcomes) else 0


def _backtest(args, settings: Settings) -> int:
    import requests

    from forecast_bot import backtest
    from forecast_bot.platform import Platform

    if not settings.gemini_api_key:
        log.error("GEMINI_API_KEY is not set")
        return 1
    if args.source == "file":
        if not args.file:
            log.error("--source file needs --file")
            return 2
        questions = backtest.load(args.file)
    elif args.source == "manifold":
        questions = backtest.manifold_questions(requests.Session(), args.limit, args.closed_after)
    else:
        platform = Platform(settings.metaculus_token)
        questions = [q for name in settings.tournaments for q in platform.resolved_questions(name)]
    cutoff = datetime.combine(args.closed_after, datetime.min.time(), UTC)
    questions = [q for q in questions if q.close_time and q.close_time >= cutoff][: args.limit]
    if args.save:
        backtest.save(questions, args.save)
    summary = backtest.run(questions, build_forecaster(settings, cache_dir=args.cache), args.out, args.workers)
    print(json.dumps(summary, indent=2))
    return 0 if summary["scored"] else 1


def _dataset(args, settings: Settings) -> int:
    """Write every question, then the tuning and holdout files, before any model runs."""
    import requests

    from forecast_bot import backtest

    questions = backtest.manifold_dataset(requests.Session(), args.closed_after, args.min_traders, args.min_days)
    tuning, holdout = backtest.split_by_date(questions, args.holdout_fraction)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    backtest.save(questions, args.out_dir / "all.jsonl")
    backtest.save(tuning, args.out_dir / "tuning.jsonl")
    backtest.save(holdout, args.out_dir / "holdout.jsonl")
    print(json.dumps({"questions": len(questions), "tuning": len(tuning), "holdout": len(holdout)}))
    return 0 if questions else 1


def _calibrate(args, settings: Settings) -> int:
    from forecast_bot import calibration

    report = calibration.evaluate(calibration.load_rows(args.tuning), calibration.load_rows(args.holdout))
    print(json.dumps(report, indent=2))
    return 0


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("write the day like this: 2027-01-31") from None


def _watch(args, settings: Settings) -> int:
    print("Starting the bot...", flush=True)  # the first time, loading everything can take a while
    try:
        from forecast_bot import watch

        return watch.run(args, settings)
    except KeyboardInterrupt:
        print("\n  Stopped. Nothing was posted.")
        return 130
