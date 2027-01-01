"""A look at what Kalshi and FRED could give the bootcamps. Counts and a few titles, no results."""
import collections
import concurrent.futures as cf
import statistics as st
import time
from datetime import UTC, datetime, timedelta

import requests

API = "https://external-api.kalshi.com/trade-api/v2"
CATEGORIES = [
    "Economics", "Financials", "Companies", "Commodities", "Politics", "Elections", "World", "Science and Technology",
    "Health", "Climate and Weather", "Entertainment", "Social", "Transportation",
]
DAYS = [datetime(2026, 11, d, 15, tzinfo=UTC) for d in (3, 10, 17, 24)]
FIRST = int(datetime(2026, 11, 5, tzinfo=UTC).timestamp())
http = requests.Session()
http.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=16))
busy = collections.Counter()


def get(path, **params):
    for wait in (1, 2, 4, 8, 16, 30, None):
        r = http.get(API + path, params=params, timeout=60)
        if r.status_code in (429, 502, 503, 504) and wait:
            busy[r.status_code] += 1
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def events(series):
    found, cursor = [], ""
    while True:
        page = get("/events", series_ticker=series, status="settled", with_nested_markets="true", min_close_ts=FIRST, limit=200, cursor=cursor)
        found += page.get("events") or []
        cursor = page.get("cursor") or ""
        if not cursor:
            return found


for name, args in (("/historical/cutoff", {}), ("/search/tags_by_categories", {})):
    try:
        said = get(name, **args)
        print(name, str(said)[:1500] if "cutoff" in name else list((said.get("tags_by_categories") or said).keys()))
    except requests.RequestException as error:
        print(name, error)

started = time.time()
for category in CATEGORIES:
    try:
        series = get("/series", category=category).get("series") or []
    except requests.RequestException as error:
        print(category, error)
        continue
    with cf.ThreadPoolExecutor(8) as pool:
        listed = [e for es in pool.map(lambda s: events(s["ticker"]), series) for e in es]
    fits, kinds, early, results, volumes, shown = 0, collections.Counter(), collections.Counter(), collections.Counter(), [], []
    for e in listed:
        markets = [m for m in e.get("markets") or [] if m.get("result") in ("yes", "no")]
        ok = []
        for day in DAYS:
            ok = [m for m in markets if when(m["open_time"]) <= day - timedelta(days=1) and day + timedelta(days=2) <= when(m["close_time"]) <= day + timedelta(days=18)]
            if ok:
                break
        if not ok:
            continue
        fits += 1
        kind = "one market" if len(markets) == 1 else "choice" if e.get("mutually_exclusive") else "thresholds or several"
        kinds[kind] += 1
        volume = sum(float(m.get("volume_fp") or 0) for m in ok)
        volumes.append(volume)
        kinds[kind + ", over 5,000 contracts"] += volume >= 5000
        for m in ok:
            gap = (when(m.get("expected_expiration_time")) - when(m["close_time"])).days if m.get("expected_expiration_time") else None
            early["no date" if gap is None else "closed 2+ days before expected" if gap >= 2 else "on time"] += 1
            if gap is not None and gap >= 2:
                results[f"early {m['result']}"] += 1
            else:
                results[f"on time {m['result']}"] += 1
        shown.append((volume, e, ok))
    print(f"\n== {category}: {len(series)} series, {len(listed)} settled events since November 5, {fits} fit a study day; {dict(kinds)}")
    print(f"   {dict(early)} {dict(results)} median volume {st.median(volumes) if volumes else 0:.0f}; {time.time() - started:.0f}s, busy {dict(busy)}")
    for volume, e, ok in sorted(shown, key=lambda t: -t[0])[:12]:
        m = ok[0]
        print(f"   {volume:>12,.0f} {'ME' if e.get('mutually_exclusive') else '--'} {len(e['markets']):3} {e['title'][:80]} | {e.get('sub_title', '')[:30]} | {m.get('yes_sub_title', '')[:30]} | {m['open_time'][:10]} {m['close_time'][:10]} exp {str(m.get('expected_expiration_time'))[:10]} latest {str(m.get('latest_expiration_time'))[:10]}")
    if shown:
        m = shown[0][2][0]
        print("   SAMPLE", {k: (str(v)[:160]) for k, v in m.items() if v not in (None, "", []) and k != "result"})

print("\n== FRED, as it stood on a day")
for args in ({"id": "PAYEMS", "transformation": "chg"}, {"id": "UNRATE"}, {"id": "CPIAUCSL", "transformation": "pch"}, {"id": "ICSA"}):
    for vintage in ("2026-11-24", "2026-12-12", None):
        ask = {**args, "cosd": "2026-08-01", **({"vintage_date": vintage} if vintage else {})}
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params=ask, timeout=40)
        print(args["id"], vintage, r.status_code, r.text.strip().splitlines()[:1], r.text.strip().splitlines()[-3:])
