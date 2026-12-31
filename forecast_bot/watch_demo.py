"""The demo of the live view: the real bot with made-up pages and made-up model answers. No key and no internet."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace

from forecast_bot.config import Settings
from forecast_bot.llm import GeminiPool, Reply
from forecast_bot.loop import FreeLoop
from forecast_bot.pipeline import Forecaster
from forecast_bot.questions import BINARY, Question
from forecast_bot.research import ENCYCLOPEDIA, HEADLINE, MARKET, PAGE, RESULT, Source, gather

TODAY = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
QUESTION = Question(
    0, 0, BINARY, "Will it snow in Montreal on January 3, 2027?", "",
    resolution_criteria="It counts as YES if the airport reports at least 0.2 cm of snow for that day.",
    close_time=datetime(2027, 1, 3, 23, 59, tzinfo=UTC),
)  # fmt: skip

FORECAST_PAGE, CLIMATE_PAGE = "https://weather.example/montreal", "https://climate.example/snow-days"
UPDATE_PAGE = "https://weather.example/evening-update"
FIRST = [
    Source(HEADLINE, "Light snow possible in Montreal on Sunday - Demo Daily", "", "2026-12-31"),
    Source(HEADLINE, "A quiet and cold end of the year in southern Quebec - Demo Herald", "", "2026-12-30"),
    Source(HEADLINE, "City keeps its snow crews ready for the weekend - Demo Daily", "", "2026-12-30"),
    Source(
        PAGE, "Montreal: the next seven days", FORECAST_PAGE, "2026-12-31",
        "Saturday: cloudy, high minus 9. Sunday: a chance of snow in the evening, 1 to 3 cm, probability 60 percent.",
    ),
    Source(
        PAGE, "How many days with snow does Montreal have?", CLIMATE_PAGE, "",
        "In a normal January, Montreal has 16 days with at least 0.2 cm of snow. December has 14.",
    ),
    Source(RESULT, "What the storm could bring this weekend", "https://news.example/storm", "2026-12-30", "A low"),
    Source(ENCYCLOPEDIA, "Climate of Montreal", "https://wiki.example/climate", "", "Winters are cold and snowy."),
    Source(MARKET, "Manifold: Will the first Sunday of 2027 be white in Montreal?", "https://m.example", "", "Yes 57%"),
]  # fmt: skip
PLANNED = [
    Source(PAGE, "Weekend outlook for Quebec", "https://outlook.example/quebec", "2026-12-31", "A low is on its way."),
    Source(RESULT, "Ski hills hope for fresh snow", "https://ski.example/news", "2026-12-29", "Hills are open."),
    Source(RESULT, "Winter road conditions, Montreal area", "https://roads.example/montreal", "", "Roads are clear."),
]
SECOND = [
    Source(HEADLINE, "Sunday storm may miss Montreal - Demo Herald", "", "2026-12-31"),
    Source(
        PAGE, "Evening update: the storm turns south", UPDATE_PAGE, "2026-12-31",
        "The low is now expected to pass south of the city. Montreal may only see a few flurries on Sunday night.",
    ),
]  # fmt: skip

PLAN = {
    "reference_class": "Days in early January in Montreal. At least a little snow falls on about half of them.",
    "base_rate": "50%",
    "searches": ["Montreal weather January 3 2027", "Montreal days with snow in January", "storm Quebec Sunday"],
    "pages": [FORECAST_PAGE],
}
FACTS = [
    {
        "claim": "The forecast for Sunday evening gives snow a 60 percent chance.", "date": "2026-12-31",
        "quote": "a chance of snow in the evening, 1 to 3 cm, probability 60 percent", "url": FORECAST_PAGE,
    },
    {
        "claim": "In a normal January, it snows on 16 of 31 days.",
        "quote": "Montreal has 16 days with at least 0.2 cm of snow", "url": CLIMATE_PAGE,
    },
    {"claim": "A big storm will certainly hit the city.", "quote": "a big storm will certainly hit the city"},
]  # fmt: skip
NEW_FACT = {
    "claim": "The storm is now expected to pass south of the city.", "date": "2026-12-31",
    "quote": "The low is now expected to pass south of the city", "url": UPDATE_PAGE,
}  # fmt: skip
READING = {
    "facts": FACTS,
    "missing": ["latest path of the Sunday storm"],
    "reasoning": "Half of these days have snow, and the forecast is a little above that.",
    "forecast": "Probability: 61%",
}
READING_AGAIN = {
    "facts": [*FACTS, NEW_FACT],
    "missing": [],
    "reasoning": "It snows on about half of these days, and the first forecast gave 60 percent. The evening update "
    "moves the storm south, so only a few flurries are left. They may stay under 0.2 cm.",
    "forecast": "Probability: 46%",
}
SECOND_OPINION = (
    "Early January is a coin flip for snow in Montreal. The newest page speaks of a few flurries, and those often "
    "stay below the 0.2 cm that the rules ask for.\nProbability: 41%"
)


class DemoModel:
    """Gives its answers one after another, each after a little pause."""

    unusable, resting = "", False

    def __init__(self, name: str, answers: list[str], pause: float) -> None:
        self.name, self.answers, self.pause = name, answers, pause

    def complete(self, prompt: str, temperature: float = 0.5, as_json: bool = False) -> Reply:
        time.sleep(3 * self.pause)
        return Reply(self.answers.pop(0), self.name)


class DemoResearch:
    engines = (SimpleNamespace(name="Keenable"),)

    def __init__(self, pause: float) -> None:
        self.pause, self.later = pause, [PLANNED, SECOND]

    def first(self, question, as_of, today) -> list[Source]:
        time.sleep(2 * self.pause)
        gather([("Polymarket", self._fail)], 5)  # one place and one page fail, as they do in real life
        return [*FIRST]  # a copy, because the bot adds to it

    def follow(self, searches, pages, as_of, today) -> list[Source]:
        time.sleep(2 * self.pause)
        if len(self.later) == 2:
            gather([("A page", self._fail)], 5)
        return [*self.later.pop(0)]

    def _fail(self):
        raise TimeoutError


def build(settings: Settings, pause: float) -> tuple[Question, Forecaster]:
    """The demo's question, and a forecaster like the live one. Only its models and its research are made up."""
    flash = DemoModel("gemini-3.8-flash", [json.dumps(answer) for answer in (PLAN, READING, READING_AGAIN)], pause)
    lite = DemoModel("gemini-3.1-flash-lite", [SECOND_OPINION], pause)

    def clock() -> datetime:
        return TODAY

    loop = FreeLoop(GeminiPool([flash, lite]), DemoResearch(pause), settings, clock)
    return QUESTION, Forecaster(loop, GeminiPool([lite, flash]), settings, clock=clock)
