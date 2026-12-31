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

MODELS_KNOW_UNTIL = date(2026, 11, 1)  # a model may know the answer to a question that closed before this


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
    run.add_argument("--notes", type=Path, help="write encrypted notes here: what the bot read and thought")
    run.set_defaults(command=_run)

    again = commands.add_parser("replay", help="forecast closed questions of past rounds as if they were new")
    again.add_argument("--rounds", required=True, help="study, closed, or names such as polymarket-2026-11-24")
    again.add_argument("--closed-after", type=date.fromisoformat, default=MODELS_KNOW_UNTIL)
    again.add_argument("--count", type=int, default=20)
    again.add_argument("--skip", type=int, default=0, help="leave out this many of the fixed order first")
    again.add_argument("--minutes", type=float, default=40, help="start no new question after this long")
    again.add_argument("--with-claude", action="store_true", help="ask Claude too, within the plan guard")
    again.add_argument("--cache", type=Path, help="folder that keeps every answer and all research")
    again.add_argument("--notes", type=Path, help="write the encrypted scores and notes here")
    again.add_argument("--list", action="store_true", help="only say how many questions there are")
    again.set_defaults(command=_replay)

    read = commands.add_parser("notes", help="read encrypted notes about closed questions with your key")
    read.add_argument("file", type=Path)
    read.add_argument("--key", type=Path, required=True)
    read.add_argument("--worst", type=int, default=5, help="show this many of the biggest misses")
    read.set_defaults(command=_notes)

    both = commands.add_parser("compare", help="two versions on the same questions, with a verdict (needs your key)")
    both.add_argument("old", type=Path)
    both.add_argument("new", type=Path)
    both.add_argument("--key", type=Path, required=True)
    both.add_argument("--by", choices=("points", "free_points", "claude_points"), default="points")
    both.set_defaults(command=_compare)

    draw = commands.add_parser("draw", help="draw more questions for one half of the exam and print their numbers")
    draw.add_argument("--half", choices=("study", "closed"), required=True)
    draw.add_argument("--days", required=True, help="days in the past, separated by commas")
    draw.set_defaults(command=_draw)

    rules = commands.add_parser("harness", help="where the project stands, and which of its own rules are broken")
    rules.add_argument("--page", type=Path, help="also check the owner's page")
    rules.set_defaults(command=_harness)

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
    from forecast_bot.websearch import Keenable, KeenableReader, Searxng, SearxngService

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
    reader = KeenableReader(session, settings.keenable_api_key)
    research = Researcher(session, engines, asknews, settings.fred_api_key, reader=reader)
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
    kept = []
    outcomes = forecast_all(
        settings, platform, forecaster, questions[: args.limit], posted, now, args.out, args.dry_run, kept.append
    )
    notes = [*_report(forecaster), *sorted(claude.guard.notes)]
    for note in notes:
        log.info(note)
    write_summary(outcomes, notes)
    if args.notes and kept:
        _seal(kept, args.notes, settings, notes, claude)
    return 1 if failures or any(not outcome.ok for outcome in outcomes) else 0


def _report(forecaster) -> list[str]:
    """What worked in this run: sources, pages and free models. Numbers only."""
    parts = (forecaster.loop.research, forecaster.loop.pool)
    return [line for part in parts if hasattr(part, "report") for line in part.report()]


def _seal(forecasts: list, path: Path, settings: Settings, report: list[str], claude) -> None:
    """Keep what the bot read and thought, encrypted. Failing at this never fails the run."""
    from forecast_bot.notes import about_run, note, seal

    try:
        rows = [note(forecast.question, forecast, settings.secrets) for forecast in forecasts]
        seal([about_run(report, claude, now()), *rows], path)
    except Exception as error:
        log.warning("no notes were kept: %s", logs.describe(error))


def _round(name: str, args, settings: Settings) -> list:
    """The questions of one past round: a day on Polymarket, or a tournament in which this bot took part."""
    import requests

    from forecast_bot import exam, polymarket, replay
    from forecast_bot.platform import Platform

    day = polymarket.day_of(name)
    if name in (exam.STUDY, exam.CLOSED):
        found = exam.questions(requests.Session(), name)[args.skip : args.skip + args.count]
    elif day:
        if day < args.closed_after:
            log.error("the models may know the answers: pick a day after %s", args.closed_after)
            return []
        if exam.is_closed(day):
            log.error("%s belongs to the closed half of the exam: use --rounds closed, which shows no question", day)
            return []
        found = polymarket.round_questions(requests.Session(), day, args.count, args.skip)
    else:
        cutoff = datetime.combine(args.closed_after, datetime.min.time(), UTC)
        listed = Platform(settings.metaculus_token).resolved_questions(name)
        found = replay.pick([q for q in listed if q.close_time and q.close_time >= cutoff], args.count, args.skip)
    log.info(
        "%s: %d questions, %d with what others said", logs.scrub(name), len(found), sum(bool(q.crowd) for q in found)
    )
    return found


def _replay(args, settings: Settings) -> int:
    from forecast_bot import exam, notes, replay

    rounds = [name.strip() for name in args.rounds.split(",") if name.strip()]
    if exam.CLOSED in rounds and len(rounds) > 1:
        log.error("the closed half takes a run of its own")
        return 2
    questions = []
    for name in rounds:
        questions += _round(name, args, settings)
    if len(rounds) > 1:
        questions = replay.pick(questions, args.count)
    if args.list or not questions:
        return 0 if questions else 1
    if not settings.gemini_api_key or not args.notes:
        log.error("a replay needs GEMINI_API_KEY and --notes")
        return 2
    claude = build_claude(settings) if args.with_claude else None
    forecaster = build_forecaster(settings, claude, cache_dir=args.cache)
    if claude:
        forecaster.claude_in_replays = True
        if args.cache:
            forecaster.claude = replay.KeptClaude(claude, args.cache / "claude.jsonl")
    research = getattr(forecaster.loop.research, "inner", forecaster.loop.research)
    has_news = getattr(research, "has_news", None)  # an older version of the bot does not have it
    if has_news and not has_news(now()):  # half the news would be missing, and two versions could not be compared
        log.error("Google News refuses this machine. Start the replay again, and GitHub gives it another one.")
        return 3
    rows = replay.replay(questions, forecaster, settings, now, args.minutes)
    report = [*_report(forecaster), *(sorted(claude.guard.notes) if claude else [])]
    for line in report:
        log.info(line)
    if not rows:
        return 1
    if exam.CLOSED in rounds:
        rows = exam.blind(rows, settings.gemini_api_key)
    notes.seal([notes.about_run(report, claude, now()), *rows], args.notes)
    log.info("%d of %d questions replayed; the scores are in the encrypted notes", len(rows), len(questions))
    return 0


def _draw(args, settings: Settings) -> int:
    import requests

    from forecast_bot import exam

    session, days = requests.Session(), [date.fromisoformat(day.strip()) for day in args.days.split(",")]
    if min(days) <= MODELS_KNOW_UNTIL:
        log.error("the models may know the answers: pick days after %s", MODELS_KNOW_UNTIL)
        return 1
    before = [*exam.questions(session, exam.STUDY), *exam.questions(session, exam.CLOSED)]
    drawn = exam.draw(session, days, before)
    log.info("DRAWN %s %s", args.half, json.dumps(drawn))  # numbers only: a title of the closed half is never shown
    return 0


def _compare(args, settings: Settings) -> int:
    from forecast_bot import notes, replay

    old, new = ([row for row in notes.unseal(file, args.key) if "run" not in row] for file in (args.old, args.new))
    found = replay.compare(old, new, args.by)
    if "gain" not in found:
        print(f"{found['questions']} questions in both: too few to say anything.")
        return 1
    print(
        f"{found['questions']} questions in both: {found['old']:+.1f} before, {found['new']:+.1f} now.\n"
        f"Difference {found['gain']:+.1f}, give or take {found['error']:.1f}: {found['verdict']}. "
        f"It takes more than {replay.LUCK * found['error']:.1f} to count."
    )
    return 0


def _harness(args, settings: Settings) -> int:
    from forecast_bot import harness

    broken = harness.problems(page=args.page.read_text(encoding="utf-8") if args.page else None)
    print("\n".join([*harness.state(), "", *(f"BROKEN: {line}" for line in broken or [])]).rstrip())
    print("" if broken else "Every rule holds.")
    return 1 if broken else 0


def _notes(args, settings: Settings) -> int:
    from forecast_bot import notes, replay

    everything = notes.unseal(args.file, args.key)
    for run in notes.runs(everything):
        meter = ", ".join(f"{name.replace('_', ' ')} {share:.0%}" for name, share in run["meter"].items() if share)
        print("\n".join([f"Run of {run['at'][:16]}", *run["report"], f"Claude's meter: {meter or 'not read'}", ""]))
    rows = [row for row in everything if "run" not in row]
    if any(row.get("blind") for row in rows):
        print("The closed half of the exam: only the totals can be read.")
        print("\n".join(replay.summary(rows)))
        return 0
    closed = notes.closed_only(rows, now())
    if len(closed) < len(rows):
        print(f"{len(rows) - len(closed)} questions are still open, so their notes stay hidden.\n")
    marked = [row for row in closed if row.get("points") is not None]
    print("\n".join(replay.summary(marked)) if marked else f"{len(closed)} closed questions.")
    for row in replay.worst(marked, args.worst) if marked else closed[: args.worst]:
        print("\n" + "=" * 100 + "\n" + notes.show(row))
    return 0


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
