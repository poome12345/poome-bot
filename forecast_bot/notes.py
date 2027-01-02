"""Private notes in a public place.

To learn from a miss, somebody has to see what the bot read and thought. The logs and files of a public repository are
open to everyone, so these notes are encrypted for one certificate, notes.crt. Only the owner's key opens them, and that
key is not in this repository. Notes about a question that is still open stay hidden even then: reading them and
changing the bot would break the rule that no human helps it.
"""

from __future__ import annotations

import gzip
import json
import subprocess
from datetime import datetime
from pathlib import Path

from forecast_bot import numeric
from forecast_bot.logs import SafeError, scrub
from forecast_bot.pipeline import Forecast
from forecast_bot.questions import BINARY, MULTIPLE_CHOICE, Question, parse_time
from forecast_bot.research import SERIES, Source

CERTIFICATE = Path(__file__).with_name("notes.crt")
SOURCES = 60
SOURCE_CHARS = 1500
SAID_CHARS = 4000
RULES_CHARS = 2500
NOT_KEPT = "(values from FRED, which may not be stored)"


class SealError(SafeError):
    """The notes could not be encrypted or opened."""


def compact(question: Question, value) -> float | dict | None:
    """A forecast in a form that a person can read."""
    if value is None:
        return None
    if question.type == BINARY:
        return round(float(value), 4)
    if question.type == MULTIPLE_CHOICE:
        return {option: round(float(share), 4) for option, share in value.items()}
    levels = (0.05, 0.25, 0.5, 0.75, 0.95)
    return {f"{level:.0%}": question.format_value(numeric.quantile(value, level, question)) for level in levels}


def crowd_value(question: Question):
    """What the crowd said, in the form of a forecast of this bot, or None."""
    said = question.crowd
    if not said:
        return None
    if question.type == BINARY:
        return min(max(said[-1], 0.001), 0.999)
    if question.type == MULTIPLE_CHOICE:
        shares = dict(zip(question.options, said, strict=False)) if len(said) == len(question.options) else None
        return shares and {option: max(share, 0.001) for option, share in shares.items()}
    return list(said) if len(said) == question.cdf_size else None


def exact(question: Question, forecast: Forecast) -> dict:
    """The forecasts to the last digit, with all that is needed to give points once the answer is known."""
    asked = ("type", "unit", "lower", "upper", "zero_point", "open_lower", "open_upper", "cdf_size")
    return {
        "question": {name: getattr(question, name) for name in asked} | {"options": list(question.options)},
        "answer": forecast.value,
        "members": [member.value for member in forecast.members],
        "crowd": list(question.crowd) if question.crowd else None,
    }


def note(question: Question, forecast: Forecast, secrets: tuple[str, ...] = ()) -> dict:
    """Everything worth knowing about one forecast."""
    study = forecast.study
    sources = study.sources if study else []

    def noted(name: str, empty):
        """A part of the study. An older version of the bot, back for a comparison, may not have it."""
        return getattr(study, name, empty) or empty

    today, draft = noted("today", None), noted("draft", None)
    return {
        "question": question.question_id,
        "url": question.url,
        "title": question.title,
        "type": question.type,
        "round": question.tournament,
        "opened": question.open_time.isoformat() if question.open_time else None,
        "closed": question.close_time.isoformat() if question.close_time else None,
        "rules": f"{question.resolution_criteria}\n{question.fine_print}".strip()[:RULES_CHARS],
        "outcomes": question.outcomes_text(),
        "outside_view": forecast.outside_view,
        "yes_means": noted("yes_means", ""),
        "facts": [_kept(fact.line(today) if today else fact.line()) for fact in noted("facts", [])],
        "checks": dict(noted("checks", {})),
        "sums": noted("sums", ""),
        "looked_up": list(noted("looked_up", [])),
        "draft": compact(question, draft.value) if draft else None,
        "sources": [
            {"kind": s.kind, "title": s.title, "url": s.url, "date": s.date, "text": _kept(s.text[:SOURCE_CHARS], s)}
            for s in sources[:SOURCES]
        ],
        "members": [
            {"model": m.model, "value": compact(question, m.value), "said": scrub(m.text, secrets)[:SAID_CHARS]}
            for m in forecast.members
        ],
        "claude": forecast.claude,
        "answer": compact(question, forecast.value),
        "crowd": compact(question, crowd_value(question)),
        "exact": exact(question, forecast),
    }


def _kept(text: str, source: Source | None = None) -> str:
    """The text, unless it comes from FRED, whose terms forbid to store its content. A model may still cite a figure."""
    there = f"{source.kind} {source.url}" if source else text
    return NOT_KEPT if SERIES in there or "stlouisfed.org" in there else text


def about_run(report: list[str], claude, now: datetime) -> dict:
    """What the run itself was like. The plan's meter may stand here, because nobody else can read it."""
    reading = claude.guard.last_reading if claude else None
    meter = {"week": reading.week, "five_hours": reading.session} if reading else {}
    return {"run": {"at": now.isoformat(), "report": report, "meter": meter}}


def seal(notes: list[dict], path: Path, certificate: Path = CERTIFICATE) -> None:
    """Write the notes so that only the holder of the key can read them. They never touch the disk in the clear."""
    data = gzip.compress("".join(json.dumps(row) + "\n" for row in notes).encode())
    _openssl(
        ["-encrypt", "-aes256", "-outform", "DER", "-out", str(path), "-recip", str(certificate),
         "-keyopt", "rsa_padding_mode:oaep"], data,
    )  # fmt: skip


def unseal(path: Path, key: Path, certificate: Path = CERTIFICATE) -> list[dict]:
    data = _openssl(
        ["-decrypt", "-inform", "DER", "-in", str(path), "-recip", str(certificate), "-inkey", str(key)], b""
    )
    return [json.loads(line) for line in gzip.decompress(data).decode().splitlines() if line.strip()]


def _openssl(options: list[str], data: bytes) -> bytes:
    try:
        done = subprocess.run(["openssl", "cms", "-binary", *options], input=data, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise SealError("OpenSSL did not run, so there are no notes") from None
    if done.returncode:
        raise SealError("the notes could not be sealed or opened")
    return done.stdout


def runs(notes: list[dict]) -> list[dict]:
    """The notes about runs, which are not about a question."""
    return [row["run"] for row in notes if "run" in row]


def closed_only(notes: list[dict], now: datetime) -> list[dict]:
    """The notes that a person may read: those about questions that no longer take forecasts."""
    ends = ((row, parse_time(row.get("closed"))) for row in notes)
    return [row for row, end in ends if end is not None and end <= now]


def show(row: dict) -> str:
    """One question as plain text."""
    lines = [row["title"], row["url"], f"Opened {str(row['opened'])[:16]}, round {row['round'] or '?'}"]
    if row.get("outcomes"):
        lines.append(row["outcomes"])
    if row.get("result") is not None:
        lines.append(f"WHAT HAPPENED: {row['result']}")
    lines.append(f"THE BOT SAID: {row['answer']}" + _points(row, "points"))
    if row.get("crowd") is not None:
        lines.append(f"The yardstick said: {row['crowd']}" + _points(row, "crowd_points"))
    lines += [f"  {m['model']}: {m['value']}" + _points(m, "points") for m in row["members"]]
    lines += [f"Claude: {row['claude']}" if row.get("claude") else "", "", "RULES", row["rules"], ""]
    if row.get("yes_means"):
        lines += ["YES MEANS", row["yes_means"], ""]
    lines += ["OUTSIDE VIEW", row["outside_view"] or "(none)", "", "FACTS", *(row["facts"] or ["(none)"]), ""]
    if row.get("checks"):
        lines += ["ITS FOUR CHECKS", *[f"- {name}: {said}" for name, said in row["checks"].items()], ""]
    if row.get("sums"):
        lines += ["WORKED OUT BY CODE", row["sums"], ""]
    if row.get("looked_up"):
        before = f" (its forecast until then: {row['draft']})" if row.get("draft") is not None else ""
        lines += [f"SECOND SEARCH{before}", *[f"- {item}" for item in row["looked_up"]], ""]
    lines += ["SOURCES", *[f"- [{s['kind']}] {s['date'] or 'undated'} {s['title']} {s['url']}" for s in row["sources"]]]
    for m in row["members"]:
        lines += ["", f"--- {m['model']} ---", m["said"]]
    return "\n".join(lines)


def _points(row: dict, name: str) -> str:
    return f"  [{row[name]:+.0f} points]" if row.get(name) is not None else ""
