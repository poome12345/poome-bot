"""Does FRED have the series that forecast_bot/official.py names, and is each one still alive? Needs FRED_API_KEY.

On GitHub: Actions > Replay, with `official` under `rounds` and the boxes `dry_run` and `list_only` ticked. It prints
names and days, nothing else.
"""

import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from forecast_bot import official  # noqa: E402
from forecast_bot.logs import describe  # noqa: E402

PAUSE = 0.6  # seconds: FRED allows 120 requests a minute
OLD = {"D": 21, "W": 30, "M": 110, "Q": 220}  # days after which the newest value means that a series has ended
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
    wrong = 0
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
        wrong += late
        print(f"{name}: {title.split(': ', 1)[1]}, newest {newest}, text {len(text)}{', TOO OLD' if late else ''}")
    print(f"{len(NAMES)} series, {wrong} with a problem")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
