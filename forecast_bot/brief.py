"""The short brief for Claude: everything a judge needs, in at most 4,000 tokens by a count on the safe side.

The free models' own forecasts are left out, so that Claude's view stays independent. Web text is fenced as data.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime

from forecast_bot import prompts
from forecast_bot.facts import Fact
from forecast_bot.logs import SafeError
from forecast_bot.questions import MULTIPLE_CHOICE, Question
from forecast_bot.research import (
    ENCYCLOPEDIA,
    HEADLINE,
    MARKET,
    NAMED,
    NEWS,
    PAGE,
    RESULT,
    SERIES,
    Source,
    excerpt,
    host,
    keywords,
)

MAX_TOKENS = 4000  # the rules and the brief together
CUT, CUT_START = " [cut]", "[cut] "
BACKGROUND = "BACKGROUND"
MAX_FACTS = 12

# A claim that speaks of the model's own forecast would give its probability away.
_OWN_FORECAST = re.compile(
    r"probability\W*\d|percentile\W*\d"
    r"|\b(?:i|we|my|our)\b[^.]{0,60}\b(?:forecast|estimat|probab|think|believe|expect|predict)",
    re.IGNORECASE,
)


class BriefTooLong(SafeError):
    """The question alone, or its list of options, does not fit."""


def tokens(text: str) -> int:
    """A count on the safe side: 3.5 plain characters make one token, and every other character makes one of its own."""
    plain = len(text.encode("ascii", "ignore"))
    return (2 * plain + 7 * (len(text) - plain) + 6) // 7


def trim(text: str, most: int, keep_end: bool = False) -> str:
    """The start of the text, or its end, cut at a space so that it counts at most `most` tokens."""
    text = text.strip()
    if tokens(text) <= most:
        return text
    if keep_end:
        kept = _fitting(text[::-1], most - tokens(CUT_START))[::-1]
        return CUT_START + kept if kept else ""
    kept = _fitting(text, most - tokens(CUT))
    return kept + CUT if kept else ""


def _fitting(text: str, most: int) -> str:
    room, end = 7 * most, 0
    for char in text:
        room -= 2 if char < "\x80" else 7
        if room < 0:
            break
        end += 1
    kept = text[:end]
    space = kept.rfind(" ")
    return (kept[:space] if space > 0.7 * end else kept).strip()


def build(
    question: Question,
    facts: list[Fact],
    sources: list[Source],
    outside_view: str,
    today: datetime,
    limit: int = MAX_TOKENS,
    sums: str = "",
    yes_means: str = "",
) -> str:
    """The brief. When it would get too long, the sections added last are the first to be cut. The background, which is
    long and full of numbers in a real round, also gets the room that is left at the end.

    `sums` is what code worked out about a price that has to reach a level. `yes_means` says what a Yes stands for.
    """
    rule, lines = prompts.answer_lines(question)
    if question.type == MULTIPLE_CHOICE and tokens(lines) > 0.15 * limit:  # the options are listed above already
        lines = "<exact name of the option>: PP%   (one line for each option)"
    head = f"QUESTION\n{question.title}\n{question.outcomes_text()}\n{prompts.when(question, today)}"
    tail = f"YOUR ANSWER\n{rule} End with exactly these lines:\n{lines}"
    left = limit - sum(tokens(part) + 1 for part in (prompts.RULES, head, tail, prompts.fence("", "web")))
    if left < 0.1 * limit:
        raise BriefTooLong("the question is too long for the brief")
    own: dict[str, str] = {}  # Metaculus's words and the outside view
    web: dict[str, str] = {}  # what comes from web pages

    def add(place: dict[str, str], name: str, body: str, share: float, keep_end: bool = False) -> None:
        """Put a section in, with at most `share` of the limit, and with what is left if that is less."""
        nonlocal left
        body, heading = _clean(body), f"{name}\n"
        room = min(left, int(share * limit)) - tokens(heading) - 1
        if body and room > 15:
            place[name] = heading + trim(body, room, keep_end)
            left -= tokens(place[name]) + 1

    words = keywords(question.title, 12)
    add(own, "HOW IT RESOLVES", question.resolution_criteria, 0.25)
    add(own, "WHAT A YES MEANS, AS ANOTHER READER UNDERSTANDS IT", yes_means, 0.03)
    add(own, "WORKED OUT BY CODE", sums, 0.06)
    add(own, "FINE PRINT", question.fine_print, 0.12)
    if facts:
        add(web, "FACTS", "\n".join(filter(None, (_fact_line(fact, today) for fact in facts[:MAX_FACTS]))), 0.33)
    else:  # the free models gave nothing, so the first search has to speak for itself
        add(web, "WHAT A SEARCH FOUND", _found(sources, words), 0.40)
    add(own, BACKGROUND, question.description, 0.08, keep_end=True)  # it ends with the newest state of things
    named = [f"{host(s.url)}: {excerpt(s.text, words, int(0.42 * limit))}" for s in sources if s.kind == NAMED]
    add(web, "FROM THE PAGE THE QUESTION NAMES", "\n".join(named[:2]), 0.14)
    add(own, "A FIRST GUESS AT THE BASE RATE, MADE BEFORE ANY NEWS WAS READ", outside_view, 0.05)
    markets = [f"{s.title} -> {s.text}" for s in sources if s.kind == MARKET]
    add(web, "MARKET PRICES (found by key words; check that they ask the same thing)", "\n".join(markets), 0.07)
    series = [f"{s.title}: {s.text}" for s in sources if s.kind == SERIES]
    add(web, "ECONOMIC SERIES", "\n".join(series), 0.07)
    headlines = [f"{s.date or 'undated'}: {s.title}" for s in sources if s.kind in (HEADLINE, NEWS)]
    add(web, "HEADLINES", "\n".join(sorted(headlines, reverse=True)[:15]), 0.12)
    if BACKGROUND in own:  # the room that nobody else needed
        left += tokens(own[BACKGROUND]) + 1
        add(own, BACKGROUND, question.description, 1.0, keep_end=True)

    fenced = prompts.fence("\n\n".join(web.values()), "web") if web else ""
    brief = _clean("\n\n".join(filter(None, [head, *own.values(), fenced, tail])))
    if tokens(prompts.RULES) + tokens(brief) > limit:
        raise BriefTooLong("the brief came out too long")
    return brief


def _clean(text: str) -> str:
    """The text without broken characters, which could not be sent, and without runs of blank lines."""
    return re.sub(r"\n{3,}", "\n\n", text.encode("utf-8", "replace").decode("utf-8")).strip()


def _fact_line(fact: Fact, today: datetime) -> str:
    """A fact without the free model's own forecast. A verified quote can stand without its claim."""
    if not _OWN_FORECAST.search(fact.claim):
        return fact.line(today)
    return replace(fact, claim="").line(today) if fact.quote else ""


def _found(sources: list[Source], words: str) -> str:
    kinds = (PAGE, NEWS, RESULT, ENCYCLOPEDIA)
    chosen = sorted((s for s in sources if s.kind in kinds), key=lambda s: kinds.index(s.kind))
    lines = (f"- {s.date or 'undated'}: {s.title} ({host(s.url)}) {excerpt(s.text, words, 700)}" for s in chosen)
    return "\n".join(lines)
