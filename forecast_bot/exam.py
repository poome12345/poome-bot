"""The exam: the same old questions for every version of the bot, in two halves.

The study half may be read, question by question, to learn from the misses. The closed half may not: a run on it keeps
nothing but totals, so a change that only learned the study half by heart shows up there. `harness/exam.json` holds the
numbers of the questions, without titles, and which of them had been read before a version was built.

The run itself compares a version with the one it has to beat, and writes the verdict into the name of its notes. So
nobody can type a verdict in by hand, and nobody has to believe one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import statistics
from collections.abc import Iterable
from datetime import date
from pathlib import Path

import requests

from forecast_bot import polymarket
from forecast_bot.questions import Question

log = logging.getLogger(__name__)

STUDY, CLOSED, READ = "study", "closed", "read"
SMALL, REAL = "small", "real"  # who takes it: the two small free models, or the bot as it runs live, with Claude
PAPER = Path(__file__).resolve().parents[1] / "harness" / "exam.json"
VOLUME = 2_000  # dollars; less than for a round, because the outcome gives the points and not the market
LUCK = 2.0  # a difference counts if it is more than so many times its own give or take
FEWEST = 20  # questions; fewer say nothing
BETTER, WORSE, UNCLEAR, FIRST = "better", "worse", "unclear", "first"
NEWS = "https://news.google.com/rss/search"


def paper(path: Path = PAPER) -> dict:
    """For each half the days, and for each day the numbers of its questions."""
    return json.loads(path.read_text(encoding="utf-8"))


def is_closed(day: date, path: Path = PAPER) -> bool:
    """Whether a day belongs to the closed half, or is so near that it shows the same questions."""
    return day.isoformat() > max(paper(path)[STUDY], default="")


def known(version: int, path: Path = PAPER) -> set[int]:
    """The questions that somebody had read when a version was built. They are not fair to it any more."""
    return {n for built, numbers in paper(path).get(READ, {}).items() if int(built) <= version for n in numbers}


def mark_read(numbers: Iterable[int], version: int, path: Path = PAPER) -> int:
    """Write down that these study questions have been read, so that no version from this one on is judged by them."""
    whole = paper(path)
    study = {number for drawn in whole[STUDY].values() for number in drawn}
    new = {number for number in numbers if number in study} - known(version, path)
    if new:
        whole.setdefault(READ, {})[str(version)] = sorted({*whole.get(READ, {}).get(str(version), []), *new})
        parts = []
        for part, entries in whole.items():
            lines = [f'    "{key}": {json.dumps(values)}' for key, values in entries.items()]
            parts.append(f'  "{part}": {{\n' + ",\n".join(lines) + "\n  }")
        path.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")
    return len(new)


def questions(session: requests.Session, half: str, version: int = 0, path: Path = PAPER) -> list[Question]:
    """The questions of one half that are fair to a version, always in the same mixed order.

    So the first ten are a fair sample too.
    """
    gone = known(version, path)
    drawn = [(str(n), day) for day, numbers in paper(path)[half].items() for n in numbers if n not in gone]
    drawn.sort(key=lambda pair: hashlib.sha256(pair[0].encode()).hexdigest())
    found = [polymarket.by_number(session, number, date.fromisoformat(day)) for number, day in drawn]
    if missing := sum(question is None for question in found):
        log.warning("%d of the %d questions could not be fetched", missing, len(drawn))
    return [question for question in found if question]


def draw(session: requests.Session, days: Iterable[date], before: Iterable[Question] = ()) -> dict[str, list[int]]:
    """More questions for the exam: every fitting one of these days, and none about an event that was asked before."""
    known, drawn = list(before), {}
    for day in days:
        found = polymarket.round_questions(session, day, count=10_000, before=known, volume=VOLUME)
        known += found
        drawn[day.isoformat()] = sorted(question.question_id for question in found)
    return drawn


def has_news(session: requests.Session) -> bool:
    """Whether Google News answers this machine. It refuses some of GitHub's, and a run without news proves nothing."""
    try:
        response = session.get(NEWS, params={"q": "economy", "hl": "en-US", "gl": "US", "ceid": "US:en"}, timeout=20)
        return response.status_code < 400 and "<item>" in response.text
    except requests.RequestException:
        return False


def gain(old: list[dict], new: list[dict], name: str = "points") -> dict | None:
    """What a version gains over another on the questions that both answered, and how much of that may be luck."""
    before = {row["question"]: row[name] for row in old if row.get(name) is not None}
    pairs = [(before[r["question"]], r[name]) for r in new if r.get(name) is not None and r["question"] in before]
    if len(pairs) < FEWEST:
        return None
    gains = [after - was for was, after in pairs]
    return {
        "questions": len(pairs),
        "old": statistics.fmean(was for was, _ in pairs),
        "new": statistics.fmean(after for _, after in pairs),
        "gain": statistics.fmean(gains),
        "luck": LUCK * statistics.stdev(gains) / math.sqrt(len(gains)),
    }


def judge(old: list[dict], new: list[dict]) -> tuple[str, list[str]]:
    """The verdict by rule and not by feeling, and the numbers behind it.

    What happened gives the points, but luck moves them a lot. What the points should have been if the market's price
    was right is far calmer, so a small gain can show there. It never wins against what happened: a version that lost
    points for certain is worse, whatever the market thought.
    """
    real, calm = gain(old, new), gain(old, new, "expected")
    if real is None:
        return UNCLEAR, ["Too few questions in both to say anything."]
    lines = [_said("What happened", real)] + ([_said("If the market is right", calm)] if calm else [])
    signs = [(part["gain"] > part["luck"]) - (part["gain"] < -part["luck"]) for part in (real, calm) if part]
    verdict = WORSE if min(signs) < 0 else BETTER if max(signs) > 0 else UNCLEAR
    return verdict, [*lines, f"Verdict: {verdict}."]


def pooled(path: Path, version: int, pairs: list[dict]) -> tuple[int, str, list[str]]:
    """The verdict on a planned upgrade over all its trials: how many questions, which verdict, and the numbers.

    The answers of this run join those of the earlier ones. A question that comes again keeps its first answer, so
    nobody can ask until the result is right.
    """
    with path.open("a", encoding="utf-8") as handle:
        for pair in pairs:
            handle.write(json.dumps({"version": version, **pair}) + "\n")
    first: dict[int, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        pair = json.loads(line)
        if pair["version"] == version:
            first.setdefault(pair["question"], pair)
    old, new = ([{"question": n, **pair[side]} for n, pair in first.items()] for side in ("old", "new"))
    return len(first), *judge(old, new)


def _said(name: str, part: dict) -> str:
    return (
        f"{name}: {part['old']:+.1f} before, {part['new']:+.1f} now on {part['questions']} questions. "
        f"The gain is {part['gain']:+.1f}, and up to {part['luck']:.1f} could be luck."
    )


def totals(rows: list[dict]) -> dict:
    """What a run on the closed half may keep: means over all questions, and nothing about a single one."""
    kept = {"blind": True, "questions": len(rows)}
    for name in ("points", "free_points", "claude_points", "crowd_points", "expected"):
        values = [row[name] for row in rows if row.get(name) is not None]
        kept[name] = [len(values), statistics.fmean(values)] if len(values) >= FEWEST else None
    return kept


class Record:
    """The points of every version, kept next to the replay's other files on GitHub, so that a run can compare."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, half: str, team: str, brain: str, rows: list[dict]) -> None:
        kept = [{name: row.get(name) for name in ("question", "points", "expected")} for row in rows]
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"half": half, "team": team, "brain": brain, "rows": kept}) + "\n")

    def read(self, half: str, team: str, brain: str) -> list[dict] | None:
        """The newest run of a version, or None if it has not taken this part."""
        found = None
        for line in self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []:
            entry = json.loads(line)
            if (entry["half"], entry["team"], entry["brain"]) == (half, team, brain):
                found = entry["rows"]
        return found
