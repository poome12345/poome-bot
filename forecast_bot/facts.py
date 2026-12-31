"""Reading a model's JSON, and checking by code that every quote really is on a page the bot fetched."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime

from forecast_bot.prompts import MAX_FACTS
from forecast_bot.research import Source, age, host, outlet

SHORTEST_QUOTE = 10  # characters; anything shorter could be on any page
SHORTEST_TITLE = 20  # the same for a headline that a model names as another source
SAME_STORY = 0.5  # the share of a claim's words that a page must have to count as another source for it
MAX_OUTLETS = 4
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

    def line(self, today: datetime | None = None) -> str:
        """The fact in one line. With `today` it also says how old the fact is and who else reports it."""
        if not self.quote:
            return f"- (not verified) {self.claim}"
        day, site = self.date or "undated", host(self.url)
        if today is not None:
            how_old = age(self.date, today)
            day += f" ({how_old})" if how_old else ""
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

    A quote is kept only if it is in a source the bot holds, and the address is then that source's own.
    """
    pages = [(source, plain(f"{source.title} {source.text}")) for source in sources]
    facts = {}
    for item in (raw if isinstance(raw, list) else [])[: 2 * MAX_FACTS]:
        if not isinstance(item, dict):
            continue
        claim, quote, date, url = (
            " ".join(str(item.get(key) or "").split())[:size]
            for key, size in (("claim", 400), ("quote", 400), ("date", 10), ("url", 500))
        )
        words = plain(quote).strip(" \"'.,;:")
        named = [page for page in pages if url and page[0].url.split("#")[0] == url.split("#")[0]]
        holder = next((s for s, body in named + pages if len(words) >= SHORTEST_QUOTE and words in body), None)
        if holder:
            day = date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else holder.date
            outlets = _outlets(item.get("others"), holder, words, claim, day, pages)
            facts.setdefault(words, Fact(claim, quote, day, holder.url, outlets))
        elif claim:
            facts.setdefault(claim.lower(), Fact(claim))
    return sorted(facts.values(), key=lambda fact: not fact.quote)[:MAX_FACTS]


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
    """The facts of a second look together with the earlier ones, so that none is lost. `doubtful` holds the numbers,
    counted from 1, of the earlier ones that it did not bear out."""
    numbers = {str(number).strip() for number in (doubtful if isinstance(doubtful, list) else [doubtful])}
    earlier = [replace(fact, doubtful=str(n) in numbers) for n, fact in enumerate(so_far, start=1)]
    unique: dict[str, Fact] = {}
    for fact in [*new, *earlier]:
        unique.setdefault(plain(fact.quote or fact.claim), fact)
    return sorted(unique.values(), key=lambda fact: (fact.doubtful, not fact.quote))[:MAX_FACTS]
