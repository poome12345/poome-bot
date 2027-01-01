"""Try each way of reading once: archive, prices, statistics."""
import time
from datetime import date, datetime

import requests

from forecast_bot import bootcamp, figures, kalshi, series
from forecast_bot.polymarket import moment_of

s = requests.Session()
r = s.get(kalshi.API + "/historical/markets", params={"limit": 3}, timeout=60)
print("archive", r.status_code, r.text[:900])
old = (r.json().get("markets") or [{}])[0]
if old.get("event_ticker"):
    print("by event:", [m["ticker"] for m in kalshi._archived(s, old["event_ticker"])][:5])
    end = int(datetime.fromisoformat(old["close_time"].replace("Z", "+00:00")).timestamp())
    r = s.get(f"{kalshi.API}/historical/markets/{old['ticker']}/candlesticks", params={"start_ts": end - 200000, "end_ts": end, "period_interval": 60}, timeout=60)
    print("archived candles", r.status_code, r.text[:600])
moment = moment_of(bootcamp.DAY)
event, markets = kalshi._event(s, "KXFEDDECISION-26DEC")
print(len(markets), kalshi._prices(s, markets, moment))
q = kalshi.choice(s, "KXFEDDECISION-26DEC", moment)
print(q and (q.title, q.options, q.crowd, str(q.close_time), q.resolution_criteria[:300]))
for name, day in (("UNRATE", date(2026, 11, 24)), ("PAYEMS", date(2026, 11, 3)), ("ICSA", date(2026, 11, 17)), ("CPIAUCNS", date(2026, 11, 24))):
    q = figures.figure(s, name, day)
    print(q and (q.title, q.lower, q.upper, q.open_lower, q.description[:500], q.resolution_criteria))
started = time.time()
for day in (date(2026, 11, d) for d in (3, 10, 17, 24)):
    got = figures.draw(s, [day])
    print(day, len(got), sorted(name for name, _ in got), round(time.time() - started), "s")
both = figures.draw(s, [date(2026, 11, d) for d in (3, 10, 17, 24)])
print("STATISTICS", len(both), both)
