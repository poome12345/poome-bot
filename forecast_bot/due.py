"""Which questions still need a forecast. Kept apart from the forecasting code so that this check starts fast."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from forecast_bot.config import LIVE, Settings
from forecast_bot.logs import describe
from forecast_bot.platform import Platform
from forecast_bot.questions import Question

log = logging.getLogger(__name__)

MINIBENCH = "minibench"  # this slug always points at the current round


def write_atomically(path: Path, content: dict) -> None:
    """Write JSON so that a crash leaves either the old file or the new one, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(content, handle, indent=1)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class Posted:
    """The ids of the questions the bot has forecast. Metaculus also tells us; this is the second lock on the door."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        try:
            self.ids = {int(number) for number in json.loads(path.read_text(encoding="utf-8"))["posted"]}
        except FileNotFoundError:
            self.ids = set()
        except Exception as error:
            log.warning("the list of posted forecasts can't be read (%s); relying on Metaculus", describe(error))
            self.ids = set()

    def __contains__(self, question_id: int) -> bool:
        return question_id in self.ids

    def add(self, question_id: int) -> None:
        with self._lock:
            self.ids.add(question_id)
            write_atomically(self.path, {"posted": sorted(self.ids)})


def tournaments(platform: Platform, settings: Settings, now: datetime) -> list[str]:
    """The tournaments to read, with the word `live` replaced by MiniBench and the open FutureEval seasons."""
    names = list(settings.tournaments)
    if LIVE in names:
        try:
            seasons = platform.active_bot_tournaments(now)
        except Exception as error:  # MiniBench needs no lookup
            log.error("the open seasons can't be listed: %s", describe(error))
            seasons = []
        at = names.index(LIVE)
        names[at : at + 1] = [MINIBENCH, *seasons]
    return list(dict.fromkeys(names))


def due_questions(platform: Platform, settings: Settings, now: datetime, posted=frozenset()) -> tuple[list, int]:
    """Open questions without our forecast, soonest to close first, and how many tournaments couldn't be read."""
    found: dict[int, Question] = {}
    failures = 0
    for tournament in tournaments(platform, settings, now):
        try:
            listed = platform.open_questions(tournament)
            known = sum(bool(question.resolution_criteria.strip()) for question in listed)
            log.info("%s: %d open, %d with their rules", tournament, len(listed), known)
            for question in listed:
                found.setdefault(question.question_id, question)
        except Exception as error:
            log.error("tournament %s can't be read: %s", tournament, describe(error))
            failures += 1
    soonest = now + timedelta(minutes=settings.min_minutes_before_close)
    due = [
        q
        for q in found.values()
        if not q.already_forecast
        and q.question_id not in posted
        and q.resolution is None
        and (q.open_time is None or q.open_time <= now)
        and (q.close_time is None or q.close_time > soonest)
    ]
    far = datetime.max.replace(tzinfo=UTC)
    return sorted(due, key=lambda q: q.close_time or far), failures
