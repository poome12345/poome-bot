"""Reading a model's JSON, and checking by code that every quote really is on a page the bot fetched."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass

from forecast_bot.prompts import MAX_FACTS
from forecast_bot.research import Source, host

SHORTEST_QUOTE = 10  # characters; anything shorter could be on any page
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

    def line(self) -> str:
        if not self.quote:
            return f"- (not verified) {self.claim}"
        parts = [
            f"- {self.date or 'undated'}:",
            self.claim,
            f'"{self.quote}"',
            f"({host(self.url)})" if self.url else "",
        ]
        return " ".join(part for part in parts if part)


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
            facts.setdefault(words, Fact(claim, quote, day, holder.url))
        elif claim:
            facts.setdefault(claim.lower(), Fact(claim))
    return sorted(facts.values(), key=lambda fact: not fact.quote)[:MAX_FACTS]
