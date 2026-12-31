"""Reading a model's JSON, and checking by code that every quote really is on a page the bot fetched."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import zip_longest

from forecast_bot.prompts import MAX_FACTS
from forecast_bot.research import Source, age, host, outlet

SHORTEST_QUOTE = 10  # characters; anything shorter could be on any page
SHORTEST_TITLE = 20  # the same for a headline that a model names as another source
SAME_STORY = 0.5  # the share of a claim's words that a page must have to count as another source for it
MAX_OUTLETS = 4
NEAR = 400  # characters around a quote in which the day of a fact may stand
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_SAME = str.maketrans(
    {**dict.fromkeys("‘’‚‛′´`", "'"), **dict.fromkeys("“”„‟″«»", '"'), **dict.fromkeys("‐‑‒–—―−", "-"),
     **dict.fromkeys("\u00ad\u200b\u200c\u200d\u2060\ufeff", "")}
)  # fmt: skip


@dataclass(frozen=True)
class Fact:
    claim: str
    quote: str = ""  # empty if the quote was not found, which leaves the claim unverified
    date: str = ""
    url: str = ""
    outlets: tuple[str, ...] = ()  # the sites that report it, as far as the bot read; the one with the quote is first
    doubtful: bool = False  # a second look did not bear it out
    unsure: str = ""  # why nothing but the model's word stands behind its day

    def line(self, today: datetime | None = None) -> str:
        """The fact in one line. With `today` it also says how old the fact is and who else reports it."""
        if not self.quote:
            return f"- (not verified) {self.claim}"
        day, site = self.date or "undated", host(self.url)
        if today is not None:
            how_old = age(self.date, today)
            unsure = f", not confirmed: {self.unsure}" if self.unsure else ""
            day += f" ({how_old}{unsure})" if how_old else ""
            site = self.reported()
        mark = "(doubtful) " if self.doubtful else ""
        parts = [f"- {mark}{day}:", self.claim, f'"{self.quote}"', f"({site})" if site else ""]
        return " ".join(part for part in parts if part)

    def reported(self) -> str:
        if len(self.outlets) == 1:
            return f"found only on {self.outlets[0]}"
        return f"found on {', '.join(self.outlets)}" if self.outlets else host(self.url)


def read_json(text: str) -> dict:
    """The JSON object in a model's answer, with or without a code fence or words around it."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object")
    body = text[start : end + 1]
    for attempt in (body, re.sub(r",\s*([}\]])", r"\1", body)):  # a comma too many is the most common slip
        try:
            found = json.loads(attempt, strict=False)
        except ValueError:
            continue
        if isinstance(found, dict):
            return found
    raise ValueError("unreadable JSON")


def strings(value: object, most: int) -> list[str]:
    """A list of short texts from a model's JSON, without blanks and repeats."""
    items = value if isinstance(value, list) else [value]
    texts = [" ".join(item.split())[:300] for item in items if isinstance(item, str) and item.strip()]
    return list(dict.fromkeys(texts))[:most]


def plain(text: str) -> str:
    """Text in the form used to compare quotes: one kind of space, quote mark and dash, and no capitals."""
    return " ".join(unicodedata.normalize("NFKC", text).translate(_SAME).casefold().split())


def check_facts(raw: object, sources: list[Source]) -> list[Fact]:
    """The model's facts, the verified ones first.

    A quote is kept only if it is in a source the bot holds, and the address is then that source's own. The day has to
    fit that source, too.
    """
    pages = [(source, plain(f"{source.title} {source.text}")) for source in sources]
    facts = {}
    for item in (raw if isinstance(raw, list) else [])[: 2 * MAX_FACTS]:
        if not isinstance(item, dict):
            continue
        claim, quote, typed, url = (
            " ".join(str(item.get(key) or "").split())[:size]
            for key, size in (("claim", 400), ("quote", 400), ("date", 10), ("url", 500))
        )
        words = plain(quote).strip(" \"'.,;:")
        named = [page for page in pages if url and page[0].url.split("#")[0] == url.split("#")[0]]
        holder = next((page for page in named + pages if len(words) >= SHORTEST_QUOTE and words in page[1]), None)
        if holder:
            source, body = holder
            day, unsure = _day(typed, source.date, body, words)
            outlets = _outlets(item.get("others"), source, words, claim, day, pages)
            facts.setdefault(words, Fact(claim, quote, day, source.url, outlets, unsure=unsure))
        elif claim:
            facts.setdefault(claim.lower(), Fact(claim))
    return sorted(facts.values(), key=lambda fact: not fact.quote)[:MAX_FACTS]


def _day(typed: str, published: str, body: str, words: str) -> tuple[str, str]:
    """The day of a fact, and why it is not confirmed, if it isn't. Models like to give old news a fresh date.

    A fact that is newer than its page needs the day right where the quote is. That happens on pages that are kept up to
    date. Without the page's own date, any mention of the day will do.
    """
    try:
        day = date.fromisoformat(typed) if len(typed) == 10 else None
    except ValueError:
        day = None
    if day is None:
        return published, ""
    if not published:
        return typed, "" if _names(body, day) else "the page has no date"
    at = body.find(words)
    near = body[max(0, at - NEAR) : at + len(words) + NEAR]
    return typed, "" if typed <= published or _names(near, day) else f"the page is from {published}"


def _names(body: str, day: date) -> bool:
    """Whether a page names this very day, with its year."""
    month, number = rf"{_MONTHS[day.month - 1]}[a-z]*\.?", rf"0?{day.day}(?:st|nd|rd|th)?"
    ways = (
        day.isoformat(),
        rf"{month} {number},? {day.year}",
        rf"{number} (?:of )?{month},? {day.year}",
        rf"0?{day.month}/0?{day.day}/{day.year}",
        rf"0?{day.day}[./]0?{day.month}[./]{day.year}",
    )
    return re.search(rf"\b(?:{'|'.join(ways)})\b", body) is not None


def _outlets(others: object, holder: Source, words: str, claim: str, day: str, pages: list) -> tuple[str, ...]:
    """Every site that reports a fact: those with the same quote, and those the model names if they fit the claim."""
    named = [plain(name).split("#")[0] for name in strings(others, 6)]
    key = {word for word in re.findall(r"[\w.%-]+", plain(claim)) if len(word) > 3 or word.isdigit()}
    found = [outlet(holder)]
    for source, body in pages:
        if day and source.date and source.date < day:
            continue  # a page from before that day can't report it
        address, title = plain(source.url).split("#")[0], plain(source.title)
        is_named = any(name == address or (len(name) >= SHORTEST_TITLE and name in title) for name in named if name)
        if words in body or (is_named and sum(word in body for word in key) >= SAME_STORY * len(key)):
            found.append(outlet(source))
    return tuple(dict.fromkeys(filter(None, found)))[:MAX_OUTLETS]


def added(new: list[Fact], so_far: list[Fact], doubtful: object) -> list[Fact]:
    """The facts of a second look together with the earlier ones, so that none is lost. They take turns, because the
    last ones may not fit into a brief. `doubtful` holds the numbers, counted from 1, of the earlier ones that the
    second look did not bear out."""
    numbers = {str(number).strip() for number in (doubtful if isinstance(doubtful, list) else [doubtful])}
    earlier = [replace(fact, doubtful=str(n) in numbers) for n, fact in enumerate(so_far, start=1)]
    told = {plain(fact.quote or fact.claim) for fact in new}
    earlier = [fact for fact in earlier if plain(fact.quote or fact.claim) not in told]
    turns = [fact for pair in zip_longest(new, earlier) for fact in pair if fact is not None]
    return sorted(turns, key=lambda fact: (fact.doubtful, not fact.quote))
