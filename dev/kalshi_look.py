"""Try the archive, then draw the bootcamps' questions. Prints tickers, a few questions without their outcome, and counts."""
import json
import logging
import time
from datetime import UTC, date, datetime

import requests

from forecast_bot import bootcamp, figures, kalshi, series
from forecast_bot.polymarket import moment_of

logging.basicConfig(level=logging.INFO, format="%(message)s")
s = requests.Session()
for path, params in (
    ("/historical/markets", {"event_ticker": "KXAAAGASW-26NOV23", "limit": 3}),
    ("/historical/markets", {"limit": 2}),
):
    r = s.get(kalshi.API + path, params=params, timeout=60)
    print(path, params, r.status_code, r.text[:1500])
old = (r.json().get("markets") or [{}])[0]
if old.get("ticker"):
    end = int(datetime.fromisoformat(old["close_time"].replace("Z", "+00:00")).timestamp())
    r = s.get(f"{kalshi.API}/historical/markets/{old['ticker']}/candlesticks", params={"start_ts": end - 200000, "end_ts": end, "period_interval": 60}, timeout=60)
    print("archived candles", r.status_code, r.text[:700])
moment = moment_of(bootcamp.DAY)
event, markets = kalshi._event(s, "KXFEDDECISION-26DEC")
print(len(markets), kalshi._prices(s, markets, moment))
q = kalshi.choice(s, "KXFEDDECISION-26DEC", moment)
print(q and (q.title, q.options, q.crowd, q.close_time, q.resolution_criteria[:200]))
for name, day in (("UNRATE", date(2026, 11, 24)), ("PAYEMS", date(2026, 11, 3)), ("ICSA", date(2026, 11, 17))):
    q = figures.figure(s, name, day)
    print(q and (q.title, q.lower, q.upper, q.open_lower, q.description[:420], q.resolution_criteria))
started = time.time()
drawn = bootcamp.draw(s, [date(2026, 11, d) for d in (3, 10, 17, 24)])
print("DRAWN", json.dumps(drawn))
print({k: len(v) for k, v in drawn.items()}, round(time.time() - started), "s")
