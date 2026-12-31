"""Watch the bot answer one yes/no question in a terminal, step by step.

The question goes through the same forecaster as in the live bot, which reports every step to the view. Nothing is
posted, nothing is saved, and Claude is never asked.
"""

from __future__ import annotations

import contextlib
import getpass
import logging
import re
import sys
import time
import warnings
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial

from forecast_bot import cli, prompts
from forecast_bot.config import Settings
from forecast_bot.facts import Fact, strings
from forecast_bot.llm import QuotaExhausted, Reply
from forecast_bot.loop import Member, Study
from forecast_bot.pipeline import Forecast, ForecastError
from forecast_bot.questions import BINARY, Question
from forecast_bot.research import COPY, ENCYCLOPEDIA, HEADLINE, MARKET, NAMED, NEWS, PAGE, RESULT, UNREAD, Source, host
from forecast_bot.screen import CYAN, GREEN, GREY, WHITE, YELLOW, Screen, bar, big, count, percent

KEY_PAGE = "https://aistudio.google.com/apikey"
# Where a source comes from. Whatever is not listed here was found by the web search.
PLACES = {HEADLINE: "Google News", NEWS: "AskNews", NAMED: "Links in your rules", ENCYCLOPEDIA: "Wikipedia"}
USUAL = ("Web search", "Google News", "Wikipedia", "Manifold", "Polymarket")
THINGS = {"Google News": "headline", "Wikipedia": "article", "Manifold": "price", "Polymarket": "price"}
WRONG_KEY, OFFLINE = "refused the key", "could not be reached"  # when two models say so, the others would too


def trouble(error: Exception) -> tuple[str, str]:
    """Why a model gave no answer, and what to say about it at the end if no model did."""
    status, words = getattr(error, "status", None) or 0, str(error)
    if isinstance(error, QuotaExhausted):
        limit = "The free limit for today is probably used up. It starts again at midnight, Pacific time."
        return "has no free requests left today", limit
    if status in (400, 401, 403):
        return WRONG_KEY, f"The key is probably wrong. Check it, or make a new one, at {KEY_PAGE}"
    if "Connect" in words:
        return OFFLINE, "Google could not be reached. Is the internet connection working?"
    if status == 429 or status >= 500 or "Timeout" in words:
        return "is too busy right now", "The free models are probably too busy. Try again in a few minutes."
    return "gave no usable answer", "It is not clear why. Try again in a few minutes."


class View(Screen):
    """Shows each step that the forecaster reports. It listens, and never touches a prompt, a fact or a forecast."""

    def __init__(self, out, settings: Settings, engines: list[str], clock: Callable[[], float] = time.monotonic):
        super().__init__(out, settings.secrets, clock)
        self.settings, self.engines = settings, engines  # the engines are the web searches, by name
        self.model, self.task, self.answered = "", "to write the plan", clock()  # who works, on what, and done when
        self.silent: Counter = Counter()  # places and pages that failed, by name
        self.tally = None  # the bot's own count of pages, when it searches for real
        self.troubles: list[tuple[str, str, str]] = []  # a model, why it gave no answer, and what to say at the end
        self.facts: list[Fact] = []
        self.members: list[Member] = []

    def __call__(self, step: str, *news) -> None:
        with self.lock:
            getattr(self, step)(*news)

    # --- what it hears besides the steps

    def heard(self, record: logging.LogRecord) -> None:
        """The bot's log says which places and pages failed. Its lines are not shown, only counted."""
        if "gave nothing" in str(record.msg) and record.args:
            self.silent[str(record.args[0])] += 1

    def listen(self, models: list) -> None:
        """Make every model say when it starts to work and, if it fails, why. Hopeless ones are not asked again."""
        for model in models:
            model.complete = partial(self.asked, models, model, model.complete)

    def asked(self, models: list, model, ask: Callable[..., Reply], *args, **options) -> Reply:
        given_up = model.unusable  # then it fails at once, and the view has said why
        if not given_up:
            self.wait(f"waiting for {model.name} {self.task}")
        try:
            reply = ask(*args, **options)
        except Exception as error:
            if not given_up:
                why, advice = trouble(error)
                self.troubles.append((model.name, why, advice))
                self.put(f"{model.name} {why}.", colour=YELLOW)
                if why in (WRONG_KEY, OFFLINE) and len({name for name, said, _ in self.troubles if said == why}) > 1:
                    for other in models:
                        other.unusable = other.unusable or why
            raise
        self.model, self.answered = model.name, self.clock()
        self.doing, self.since = "waiting for the first search" if self.steps == 2 else "", self.clock()
        return reply

    # --- the steps, in the order in which they are reported

    def question(self, question: Question, today: datetime) -> None:
        self.step("THE QUESTION")
        self.put(question.title, colour=WHITE)
        if question.resolution_criteria:
            self.put(f"The rules: {question.resolution_criteria}")
        close = question.close_time
        days = (close.date() - today.date()).days
        left = f"in {count(days, 'day')}" if days else "today"
        self.put(f"It closes on {close:%B} {close.day}, {close.year}, {left}.")

    def planned(self, plan: dict | None, study: Study) -> None:
        both, own = self.clock() - self.began, self.answered - self.began
        if plan:
            self.done(f"{self.model} wrote this before it saw any news", own)
            self.line()
            self.put("How often do such things happen?")
            self.put(plan.get("reference_class") or "It did not say.", by=6)
            self.put(f"Base rate: {plan.get('base_rate') or 'not given'}", by=6, colour=WHITE)
            self.line()
            wishes = strings(plan.get("searches"), prompts.MAX_SEARCHES)
            wishes += [f"the page {url}" for url in strings(plan.get("pages"), prompts.MAX_PAGES)]
            self.put("What does it want to look up?" if wishes else "It does not want to look anything up.")
            for wish in wishes:
                self.put(wish, "- ", by=6)
        else:
            self.done("There is no plan this time. The bot goes on with its first search.", both)
        self.step("THE SEARCH")
        words = "Meanwhile, the bot looked in the usual places:"
        if plan and both > own + 0.5:  # the search was the slower one, so this time is its own
            self.done(words, both)
        else:
            self.put(words)
        self.places(study.sources, USUAL)

    def searching(self, study: Study, searches: list[str]) -> None:
        if study.members:
            self.step("A SECOND LOOK")
            self.put("The bot never trusts its first impression, so it searches once more:")
            for words in searches:
                self.put(words, "- ", by=6)
        self.line()
        self.wait(f"looking up {count(len(searches), 'thing')}" if searches else "opening the pages of the plan")

    def found(self, study: Study, new: list[Source]) -> None:
        if study.members:
            self.done(f"It found {count(len(new), 'new thing')}{':' if new else '.'}")
            self.titles(new)
            self.line()
            self.task = "to read that too"
        else:
            self.done("Then it ran the searches of its plan:")
            self.places(new, USUAL[:1])

    def reading(self, study: Study) -> None:
        pages = [source for source in study.sources if source.kind in (NAMED, PAGE)]
        others = [source for source in study.sources if source.kind not in (NAMED, PAGE)]
        if others:
            self.line()
            self.put("Some of what it found:")
            self.titles(others)
        self.step("THE READING")
        closed = self.tally.pages(UNREAD) if self.tally else self.silent["A page"]
        refused = f" {count(closed, 'page')} did not open." if closed else ""
        if self.tally and (helped := self.tally.pages(COPY)):
            refused += f" {count(helped, 'page')} came through Keenable, because the site refused the bot."
        if pages:
            self.put(f"While it searched, the bot also read {count(len(pages), 'page')} in full.{refused}")
        else:
            self.put(f"The bot could not read any page, so it works with titles and short texts.{refused}")
        for page in pages:
            self.title(page)
        self.step("THE FACTS")
        self.task = "to read everything"

    def read(self, study: Study) -> None:
        what, thing = ("that too", "new fact") if self.facts else ("all of it", "fact")
        self.done(f"{self.model} read {what} and noted {count(len(self.news(study)), thing)}")
        self.show(self.news(study))

    def unread(self, study: Study) -> None:
        if study.members:
            self.put("Its answer could not be used, so the first one stays.")
        else:
            self.put("There was no answer that the bot can use.")
            self.task = "to try it in plain words"
        self.show(self.news(study))

    def studied(self, study: Study) -> None:
        self.step("THE FORECASTS")
        for member in study.members:
            self.member(member)
            self.line()
        self.task = "for a second opinion"

    def forecasts(self, members: list[Member]) -> None:
        for member in members[len(self.members) :]:
            self.member(member, f"{self.clock() - self.began:.1f} s")

    def answer(self, forecast: Forecast) -> None:
        value, shares = forecast.value, [member.value for member in forecast.members]
        mean = sum(shares) / len(shares)
        self.step("THE ANSWER")
        self.line()
        for row in big(percent(value)):
            self.line("      " + self.paint(row, WHITE))
        self.line()
        self.line(f"      0%  {self.paint(bar(value, 40), CYAN)}  100%")
        self.line()
        self.put(f"The bot sees a chance of {percent(value)} that the answer is YES.", colour=WHITE)
        if len(shares) > 1:
            self.put(f"This is the plain mean of the forecasts: ({' + '.join(map(percent, shares))}) / {len(shares)}.")
        else:
            self.put("Only one model gave a forecast, so its number is the answer.")
        if abs(value - mean) > 0.0005:
            low, high = map(percent, self.settings.binary_clamp)
            pulled = ", then pulled toward 50% by BINARY_SHRINK" if self.settings.binary_shrink < 1 else ""
            self.put(f"The mean was {percent(mean)}{pulled}. The bot always stays between {low} and {high}.")
        self.line()
        self.put("The live bot also asks Claude for one judgment. This view never does.")
        self.put(f"Nothing was posted. It took {self.clock() - self.started:.0f} seconds.")

    # --- pieces of a step

    def places(self, sources: list[Source], names: tuple[str, ...]) -> None:
        """How much each place gave, and which ones did not answer."""
        found = Counter(
            source.title.split(":")[0] if source.kind == MARKET else PLACES.get(source.kind, "Web search")
            for source in sources
        )
        for name in dict.fromkeys([*names, *found]):
            web = name == "Web search"
            broken = not found[name] and any(self.silent[each] for each in (self.engines if web else [name]))
            gave = count(found[name], THINGS.get(name, "page")) if found[name] else "nothing"
            label = f"{name} ({', '.join(self.engines)})" if web else name
            said = self.paint("did not answer", YELLOW) if broken else self.paint(gave, WHITE)
            self.line(f"      {label:<32}{said}")

    def titles(self, sources: list[Source]) -> None:
        """A few of each kind, the news first."""
        for kinds, most in (((NEWS, HEADLINE), 4), ((MARKET,), 2), ((PAGE, RESULT), 3)):
            for source in [source for source in sources if source.kind in kinds][:most]:
                self.title(source)

    def title(self, source: Source) -> None:
        title, site = source.title, host(source.url)
        if source.kind == HEADLINE and " - " in title:  # Google News puts the name of the paper there
            title, _, site = title.rpartition(" - ")
        if source.kind == MARKET:
            title += f" {source.text}"
        self.put(title, "- ", ("" if title.startswith("http") else site, source.date), by=6)

    def news(self, study: Study) -> list[Fact]:
        return [fact for fact in study.facts if fact not in self.facts]

    def show(self, facts: list[Fact]) -> None:
        if facts and not self.facts:
            self.put("[checked] means that the bot found the exact words on the page, [no proof] that it did not.")
            self.line()
        for fact in facts:
            mark, colour = ("[checked]  ", GREEN) if fact.quote else ("[no proof] ", YELLOW)
            self.put(fact.claim or "The page says:", mark, (host(fact.url), fact.date), of_mark=colour)
            if fact.quote:
                self.put(f'"{self.clean(fact.quote, self.width - 17)}"', by=4 + len(mark), colour=GREY)
        self.facts += facts

    def member(self, member: Member, took: str = "") -> None:
        """A model's name, its number, a bar, and the first sentence or two of its reasoning."""
        self.members.append(member)
        share = self.paint(f"{percent(member.value):>6}", WHITE) + "  " + self.paint(bar(member.value, 20), CYAN)
        room = " " * (self.width - 56 - len(took))
        self.line(f"    {member.model:<24}{share}{room}{self.paint(took, GREY)}".rstrip())
        words = " ".join(re.sub(r"(?im)^\W*probability\W*[\d.]+\s*%\W*$", "", member.text).replace("*", "").split())
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", words)
        self.put(self.clean(" ".join(sentences[:2]), 300) or "It gave no reason.", by=6)


# --- the command --------------------------------------------------------------------------------------------------


def ask_key() -> str:
    """The key for the free models, typed without showing it. It stays in memory and is never written down."""
    print(f"  The bot needs a free Gemini key. You can make one at {KEY_PAGE}")
    print("  Paste it with a right-click and press Enter. Nothing shows while you do, and it is not saved.")
    warnings.simplefilter("error", getpass.GetPassWarning)  # rather no key than one that anyone can read
    for _ in range(3):
        with contextlib.suppress(EOFError, getpass.GetPassWarning):
            if key := "".join(filter(str.isprintable, getpass.getpass("  Key: "))).strip():
                return key
        print("  No key arrived. Ctrl+V may not work here: paste with a right-click.")
    raise SystemExit("  Without a key the bot can't ask its models.")


def here() -> datetime:
    """The time of this computer, so that "today" and a typed day mean the same."""
    return datetime.now().astimezone()


def typed_question(args) -> Question:
    now, title = here(), " ".join(args.question)
    with contextlib.suppress(EOFError):
        title = title or input("  Type a question that can be answered with yes or no:\n  > ")
    if not title.strip():
        raise SystemExit("  There is no question, so there is nothing to do.")
    day = args.closes or (now + timedelta(days=30)).date()
    if day < now.date():
        raise SystemExit(f"  {day} is over. Give a day that is still to come after --closes.")
    close = datetime(day.year, day.month, day.day, 23, 59, tzinfo=now.tzinfo)
    return Question(0, 0, BINARY, title.strip(), "", resolution_criteria=args.rules, close_time=close)


def run(args, settings: Settings) -> int:
    """The command. Returns 0 after a forecast, and 1 if no model gave one."""
    if args.demo:
        from forecast_bot import watch_demo

        question, forecaster = watch_demo.build(settings, pause=0.0 if args.fast else 1.0)
    else:
        question = typed_question(args)
        search = "searxng" if settings.searxng_url else "off"  # never start Docker here
        settings = replace(settings, gemini_api_key=settings.gemini_api_key or ask_key(), web_search=search)
        forecaster = cli.build_forecaster(settings)  # the live bot's own, and without Claude
        forecaster.clock = forecaster.loop.clock = here
    view = View(sys.stdout, settings, [engine.name for engine in forecaster.loop.research.engines])
    view.tally = getattr(forecaster.loop.research, "tally", None)
    view.listen(forecaster.loop.pool.models)
    forecaster.loop.observer = view
    log, ear = logging.getLogger("forecast_bot"), logging.Handler()
    ear.emit = view.heard
    log.addHandler(ear)
    try:
        if args.demo:
            view.line()
            view.put("A demo with its own question. The pages, quotes and numbers are made up.", colour=YELLOW)
        view.question(question, forecaster.clock())
        if not args.demo and not args.closes:
            view.put(f"That is the usual 30 days. To set the day yourself, add --closes {question.close_time:%Y-%m-%d}")
        view.step("THE PLAN")
        view.answer(view.beside(lambda: forecaster.forecast(question)))
        if args.demo:
            view.put("For a real question, write it between quotes in place of --demo.", colour=YELLOW)
        return 0
    except ForecastError:
        view.put("No model gave a forecast, so there is no answer. The live bot would post nothing.", colour=YELLOW)
        advice = Counter(advice for _, _, advice in view.troubles).most_common(1)
        view.put(advice[0][0] if advice else "Their answers could not be read. Try again in a few minutes.")
        return 1
    finally:
        view.close()
        log.removeHandler(ear)
