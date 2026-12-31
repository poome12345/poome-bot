"""The private comment with the reasoning, posted after each forecast."""

from __future__ import annotations

from collections import Counter

from forecast_bot import numeric
from forecast_bot.config import Settings
from forecast_bot.logs import scrub
from forecast_bot.loop import Member, Study
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question

REASONING_CHARS = 1800
COMMENT_CHARS = 9000


def summary(question: Question, value) -> str:
    if question.type == BINARY:
        return f"{value:.1%}"
    if question.type == MULTIPLE_CHOICE:
        return ", ".join(f"{option}: {p:.0%}" for option, p in value.items())
    low, mid, high = (question.format_value(numeric.quantile(value, q, question)) for q in (0.05, 0.5, 0.95))
    return f"median {mid}, 90% interval {low} to {high}"


def render_comment(question: Question, value, members: list[Member], study: Study, settings: Settings) -> str:
    kinds = Counter(source.kind.lower() for source in study.sources)
    lines = [
        f"**Forecast:** {summary(question, value)}",
        "",
        f"Plain mean of {len(members)} forecasts ({', '.join(m.model for m in members)}){_limits(question, settings)}.",
        "Research read: " + (", ".join(f"{count} x {kind}" for kind, count in kinds.items()) or "none") + ".",
        "",
        "**Outside view, written before the research:**",
        study.outside_view or "(not available)",
    ]
    for number, member in enumerate(members, start=1):
        heading = f"**Forecast {number} ({member.model}): {summary(question, member.value)}**"
        lines += ["", heading, _trim(member.text, REASONING_CHARS)]
    if study.facts:  # last, because a long list may be cut
        lines += ["", "**Facts (each quote was checked against its page):**"]
        lines += [f"{fact.line()} {fact.url}".rstrip() for fact in study.facts]
    return _trim(scrub("\n".join(lines), settings.secrets), COMMENT_CHARS)


def _limits(question: Question, settings: Settings) -> str:
    if question.type == BINARY:
        low, high = settings.binary_clamp
        pull = f", pulled toward 50% (weight {settings.binary_shrink:.2f})" if settings.binary_shrink < 1 else ""
        return f"{pull}, kept within {low:.0%} to {high:.0%}"
    if question.type == MULTIPLE_CHOICE:
        return f", with at least {settings.mc_floor:.0%} on every option"
    return ", with a little weight on every part of the range"


def _trim(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 15].rstrip() + " [shortened]"
