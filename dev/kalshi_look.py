"""A look at what Kalshi and FRED could give the bootcamps. Counts and a few titles, no results."""
import collections
import random
import time
from datetime import UTC, datetime, timedelta

import requests

print("== FRED, as it stood on a day", flush=True)
for args in ({"id": "PAYEMS", "transformation": "chg"}, {"id": "UNRATE"}, {"id": "CPIAUCSL", "transformation": "pch"}, {"id": "ICSA"}, {"id": "RSAFS", "transformation": "pch"}):
    for vintage in ("2026-11-24", "2026-12-12", None):
        ask = {**args, "cosd": "2026-08-01", **({"vintage_date": vintage} if vintage else {})}
        for host in ("https://fred.stlouisfed.org/graph/fredgraph.csv", "https://alfred.stlouisfed.org/graph/alfredgraph.csv"):
            try:
                r = requests.get(host, params=ask, timeout=40)
                lines = r.text.strip().splitlines()
                print(host[8:14], args["id"], vintage, r.status_code, lines[:1], lines[-3:], flush=True)
            except requests.RequestException as error:
                print(host, type(error).__name__, flush=True)

API = "https://external-api.kalshi.com/trade-api/v2"
CATEGORIES = [
    "Economics", "Financials", "Companies", "Commodities", "Politics", "Elections", "World", "Science and Technology",
    "Health", "Climate and Weather", "Entertainment", "Social", "Transportation", "Business", "Education", "AI", "Sports", "Crypto", "Mentions",
]
DAY = datetime(2026, 11, 24, 15, tzinfo=UTC)
http = requests.Session()
busy = collections.Counter()
last = [0.0]


def get(path, **params):
    for wait in (1, 2, 4, 8, 16, 30, 60, None):
        time.sleep(max(0.0, last[0] + 0.12 - time.time()))
        last[0] = time.time()
        r = http.get(API + path, params=params, timeout=60)
        if r.status_code in (429, 502, 503, 504) and wait:
            busy[r.status_code] += 1
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


group = {}
for category in reversed(CATEGORIES):  # the first ones win
    for s in get("/series", category=category).get("series") or []:
        group[s["ticker"]] = s.get("category") or category
print(f"\n{len(group)} series", collections.Counter(group.values()).most_common(), flush=True)

started, listed, cursor, pages = time.time(), collections.defaultdict(list), "", 0
while True:
    page = get("/events", status="settled", min_close_ts=int((DAY + timedelta(days=2)).timestamp()), limit=200, cursor=cursor)
    for e in page.get("events") or []:
        listed[group.get(e["series_ticker"], e.get("category") or "?")].append(e)
    cursor, pages = page.get("cursor") or "", pages + 1
    if pages % 100 == 0:
        print(pages, "pages", round(time.time() - started), "s", dict(busy), flush=True)
    if not cursor or pages >= 2500:
        break
print(pages, "pages", round(time.time() - started), "s", dict(busy), {k: len(v) for k, v in listed.items()}, flush=True)

random.seed(1)
for category, es in sorted(listed.items(), key=lambda kv: -len(kv[1])):
    if category in ("Crypto", "Mentions"):
        continue
    es = random.sample(es, 1500) if len(es) > 1500 else es
    kinds, shown, started = collections.Counter(), [], time.time()
    for at in range(0, len(es), 40):
        batch = get("/events", tickers=",".join(e["event_ticker"] for e in es[at : at + 40]), with_nested_markets="true", limit=200).get("events") or []
        for e in batch:
            markets = [m for m in e.get("markets") or [] if m.get("result") in ("yes", "no") and m.get("close_time") and m.get("open_time")]
            if not markets:
                kinds["no markets (archived)"] += 1
                continue
            ok = [m for m in markets if when(m["open_time"]) <= DAY - timedelta(days=1)]
            closes = [when(m["close_time"]) for m in ok]
            if not ok or not DAY + timedelta(days=2) <= min(closes) <= max(closes) <= DAY + timedelta(days=18):
                kinds["not open then, or due at another time"] += 1
                continue
            if len(ok) < 2:
                kinds["one market"] += 1
                continue
            if max(closes) - min(closes) > timedelta(days=1):
                kinds["closing at different times"] += 1
                continue
            volume = sum(float(m.get("volume_fp") or 0) for m in ok)
            yes = sum(m["result"] == "yes" for m in ok)
            kind = ("choice" if e.get("mutually_exclusive") and yes == 1 and len(ok) >= 3 else "two sides" if len(ok) == 2 and e.get("mutually_exclusive") else "mutually exclusive, no winner" if e.get("mutually_exclusive") else "thresholds or several")
            kinds[kind] += 1
            kinds[kind + " over 2,000"] += volume >= 2000
            shown.append((volume, kind, e, ok))
    print(f"\n== {category}: {len(es)} looked at, {len(shown)} fit; {dict(kinds)}; {time.time() - started:.0f}s {dict(busy)}", flush=True)
    picks = sorted(shown, key=lambda t: -t[0])
    picks = picks[:6] + random.sample(picks[6:], min(10, len(picks[6:])))
    for volume, kind, e, ok in picks:
        names = "; ".join((m.get("yes_sub_title") or "")[:24] for m in ok[:5])
        print(f"   {volume:>11,.0f} {kind[:10]:10} {len(ok):3} {e['title'][:90]} | {e.get('sub_title', '')[:30]} | {names} | close {ok[0]['close_time'][:10]}")
    for volume, kind, e, ok in picks[:2]:
        m = ok[0]
        print("   SAMPLE", {k: str(m.get(k))[:420] for k in ("title", "subtitle", "yes_sub_title", "rules_primary", "rules_secondary", "open_time", "close_time", "volume_fp", "strike_type")})
