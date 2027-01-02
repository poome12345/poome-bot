"""Does FRED have the series that forecast_bot/official.py names, is each one still alive, and does an old question get
nothing newer than the day before it opened? Needs FRED_API_KEY.

On GitHub: Actions > Replay, with `official` under `rounds` and the boxes `dry_run` and `list_only` ticked. It prints
names and days, nothing else.
"""

import os
import re
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from forecast_bot import official  # noqa: E402
from forecast_bot.logs import describe  # noqa: E402

PAUSE = 0.6  # seconds: FRED allows 120 requests a minute
OLD = {"D": 21, "W": 30, "M": 110, "Q": 220}  # days after which the newest value means that a series has ended
PAST = datetime(2026, 11, 10, 15, tzinfo=UTC)  # a moment for which an old question could ask
NAMES = sorted(
    {name for _, name, _, _ in official.RULES}
    | set(official._BILLS)
    | {f"DGS{years}" for years in re.findall(r"\d+", official._YEARS.split("[")[0])}
    | {"CPILFESL", "CPILFENS", "CPIAUCSL", "CPIAUCNS", "PCEPILFE", "PCEPI", "PPIFIS"}
)


def main() -> int:
    session, key = requests.Session(), os.environ.get("FRED_API_KEY", "")
    if not key:
        print("There is no FRED_API_KEY.")
        return 1
    wrong = silent = 0
    for name in NAMES:
        time.sleep(PAUSE)
        try:
            title, _, newest, text = official._figure(session, key, name, "lin")
        except Exception as error:  # the message could show the key
            print(f"{name}: {describe(error)}")
            wrong += 1
            continue
        beat = next((b for b, words in (("D", "daily"), ("W", "weekly"), ("Q", "quarterly")) if words in title), "M")
        late = (date.today() - date.fromisoformat(newest)).days > OLD[beat]
        time.sleep(PAUSE)
        try:
            then = official._figure(session, key, name, "lin", PAST)[2]
        except Exception as error:
            then = describe(error)  # a series without old states gives an old question nothing
            silent += 1
        too_new = f"{PAST:%Y-%m-01}" if beat == "M" else f"{PAST:%Y-%m-%d}"  # a month has no value before it is over
        leak = then[:2] == "20" and then >= too_new
        wrong += late or leak
        told = f"newest {newest}, text {len(text)}{', TOO OLD' if late else ''}"
        print(f"{name}: {title.split(': ', 1)[1]}, {told}; on {PAST:%B %-d}: {then}{', TOO NEW' if leak else ''}")
    print(f"{len(NAMES)} series, {wrong} with a problem, {silent} without old values")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
