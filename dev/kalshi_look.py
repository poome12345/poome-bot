import time
from datetime import UTC, datetime

import requests

from forecast_bot import kalshi

s = requests.Session()
for event, day in (("KXCPIYOY-26OCT", 10), ("KXCPIYOY-26OCT", 3), ("KXCPIYOY-26NOV", 24)):
    markets = kalshi._archived(s, event) or kalshi._event(s, event)[1]
    print(event, len(markets), [m["ticker"] for m in markets][:3], "archived", markets and markets[0].get("archived"))
    for one in markets[len(markets) // 2 : len(markets) // 2 + 2]:
        end = int(datetime(2026, 11, day, 15, tzinfo=UTC).timestamp())
        series = event.split("-")[0]
        for path in (f"/historical/markets/{one['ticker']}/candlesticks", f"/series/{series}/markets/{one['ticker']}/candlesticks"):
            for minutes, back in ((60, 3), (60, 10), (1440, 5), (1440, 30), (1, 1)):
                r = s.get(kalshi.API + path, params={"start_ts": end - back * 86400, "end_ts": end, "period_interval": minutes}, timeout=60)
                found = r.json().get("candlesticks") if r.ok else None
                print(one["ticker"], day, path.split("/")[1], minutes, back, r.status_code, len(found or []), str((found or [r.text[:150]])[-1])[:420])
                time.sleep(0.4)
