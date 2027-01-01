"""Draw one topic of the bootcamps and show how each event was read."""

import json
import logging
import sys
import time
from datetime import date

import requests

from forecast_bot import bootcamp, figures, kalshi, numeric
from forecast_bot.polymarket import moment_of

logging.basicConfig(level=logging.INFO, format="%(message)s")
topic, session, started = sys.argv[1], requests.Session(), time.time()
DAYS = [date(2026, 11, d) for d in range(3, 25)]
steps, options = kalshi._steps, kalshi._options


def show_steps(event, able, prices, moment):
    q, sizes = steps(event, able, prices, moment), kalshi._sizes(able)
    one = sizes[0][1]
    middle = q and round(numeric.quantile(q.crowd, 0.5, q), 2)
    print(
        "NUMBER" if q else "no number", event["title"][:70], "|", one.get("yes_sub_title"), sizes[0][0],
        one.get("strike_type"), len(sizes), "| value", {m.get("expiration_value") for _, m in sizes}, "| prices",
        len(prices), "|", q and (q.lower, q.upper, q.unit, middle),
    )  # fmt: skip
    return q


def show_options(event, able, prices, moment):
    q = options(event, able, prices, moment)
    said = q and [f"{name[:20]} {share:.2f}" for name, share in zip(q.options, q.crowd, strict=True)]
    print("CHOICE" if q else "no choice", kalshi._title(event)[:80], "|", len(able), "markets |", said)
    return q


kalshi._steps, kalshi._options = show_steps, show_options
if topic == "statistics":
    found = {bootcamp.STATISTICS: figures.draw(session, [date(2026, 11, d) for d in (3, 10, 17, 24)])}
else:
    sizes = {f"{form}, {topic}": 20 for form in ("number", "choice", "yes/no")}
    found = kalshi.draw(session, [moment_of(day) for day in DAYS], sizes)
print("DRAWN", json.dumps(found))
print({kind: len(entries) for kind, entries in found.items()}, round(time.time() - started), "seconds")
