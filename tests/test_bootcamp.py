import json
import random
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from forecast_bot import bootcamp, cli, figures, kalshi, numeric, replay
from forecast_bot.polymarket import moment_of

from .fakes import Response, Session

DAY = date(2026, 11, 24)
MOMENT = moment_of(DAY)


def market(ticker, **changes):
    return {
        "ticker": ticker, "title": f"Will {ticker} be it?", "yes_sub_title": ticker.rsplit("-")[-1],
        "rules_primary": f"If {ticker} is it, then the market resolves to Yes.", "rules_secondary": "Fine print.",
        "open_time": "2026-11-20T10:00:00Z", "close_time": "2026-12-04T13:29:00Z",
        "expected_expiration_time": "2026-12-04T15:00:00Z", "result": "no", "volume_fp": "900.00", **changes,
    }  # fmt: skip


def event(ticker, *markets, series="KXA", **changes):
    return {
        "event_ticker": ticker, "series_ticker": series, "title": f"Title of {ticker}", "sub_title": "On Dec 4, 2026",
        "mutually_exclusive": False, "markets": list(markets), **changes,
    }  # fmt: skip


def candle(bid, ask, hours=1, name="close_dollars"):
    sides = {"yes_bid": {name: f"{bid:.4f}"}, "yes_ask": {name: f"{ask:.4f}"}}
    return {"end_period_ts": int((MOMENT - timedelta(hours=hours)).timestamp()), **sides}


def service(events, prices=None, archive=None, topics=None):
    """Kalshi, with a price of 30 cents for every market unless `prices` says otherwise."""
    prices, archive = prices or {}, archive or {}

    def hours(ticker, name="close_dollars"):
        bid, ask = prices.get(ticker, (0.29, 0.31))
        return [candle(0.9, 0.9, 30, name), candle(bid, ask, name=name)] if bid is not None else []

    def answer(method, url, kw):
        path, params = url.removeprefix(kalshi.API), kw["params"]
        if path == "/series":
            fitting = [ticker for ticker, category in (topics or {}).items() if category == params["category"]]
            return Response(body={"series": [{"ticker": ticker} for ticker in fitting]})
        if path == "/historical/markets":
            return Response(body={"markets": archive.get(params["event_ticker"], [])})
        if path == "/markets/candlesticks":
            asked = params["market_tickers"].split(",")
            return Response(body={"markets": [{"market_ticker": t, "candlesticks": hours(t)} for t in asked]})
        if path.endswith("/candlesticks"):
            return Response(body={"candlesticks": hours(path.split("/")[3], "close")})  # another name in the archive
        if path == "/events":
            wanted = params["tickers"].split(",") if params.get("tickers") else None
            return Response(body={"events": [e for e in events if wanted is None or e["event_ticker"] in wanted]})
        return Response(body={"event": next(e for e in events if e["event_ticker"] == path.rsplit("/")[-1])})

    return Session(answer)


def test_a_yes_no_question_looks_like_a_live_one_and_has_the_price_of_its_day():
    session = service([event("E-1", market("E-1-T3"), market("E-1-T4", result="yes"))])
    q = kalshi.yes_no(session, "E-1", "E-1-T4", MOMENT)
    assert (q.type, q.title, q.resolution) == ("binary", "Will E-1-T4 be it?", "yes")
    assert q.resolution_criteria == "If E-1-T4 is it, then the market resolves to Yes.\n\nFine print."
    assert q.crowd == pytest.approx((0.7, 0.3)) and q.open_time == MOMENT
    assert q.close_time == datetime(2026, 12, 4, 15, tzinfo=UTC)
    short = kalshi.yes_no(service([event("E-1", market("E-1-CEL", title="Celta wins"))]), "E-1", "E-1-CEL", MOMENT)
    assert short.title == "Title of E-1 (On Dec 4, 2026): CEL?"


@pytest.mark.parametrize(
    "changes",
    [
        {"open_time": "2026-11-24T10:00:00Z"},  # opened too late
        {"expected_expiration_time": "2026-11-25T10:00:00Z"},  # due too soon
        {"expected_expiration_time": "2027-01-01T10:00:00Z", "close_time": "2026-12-09T10:00:00Z"},  # ended early
        {"close_time": "2026-11-24T09:00:00Z"},  # decided before the moment
        {"expected_expiration_time": None},
        {"result": ""},
        {"result": "scalar"},
    ],
)
def test_a_market_that_was_not_open_or_not_due_in_the_two_weeks_is_left_out(changes):
    session = service([event("E-1", market("E-1-A", **changes))])
    assert kalshi.yes_no(session, "E-1", "E-1-A", MOMENT) is None


@pytest.mark.parametrize("offers", [(None, None), (0.2, 0.5), (0.5, 0.4)])
def test_offers_that_are_missing_or_far_apart_give_no_price(offers):
    session = service([event("E-1", market("E-1-A"))], {"E-1-A": offers})
    assert kalshi.yes_no(session, "E-1", "E-1-A", MOMENT) is None


def options(count, winner, prices, **changes):
    markets = [market(f"E-1-{n}", result="yes" if n == winner else "no") for n in range(count)]
    session = service([event("E-1", *markets, mutually_exclusive=True, **changes)], prices)
    return kalshi.choice(session, "E-1", MOMENT)


def test_an_event_whose_markets_rule_each_other_out_is_one_choice():
    q = options(3, 1, {"E-1-0": (0.5, 0.5), "E-1-1": (0.3, 0.3), "E-1-2": (0.25, 0.25)})
    assert (q.type, q.options, q.resolution) == ("multiple_choice", ("0", "1", "2"), "1")
    assert q.title == "Title of E-1 (On Dec 4, 2026)" and '"0", as an example: If E-1-0 is it' in q.resolution_criteria
    assert q.crowd == pytest.approx((0.5 / 1.05, 0.3 / 1.05, 0.25 / 1.05))
    assert replay.points(q, dict(zip(q.options, q.crowd, strict=True))) == pytest.approx(100 * np.log(0.9 / 1.05))


def test_the_least_likely_options_of_a_long_list_become_one_by_the_price_and_not_by_the_outcome():
    prices = {f"E-1-{n}": ((0.10 + n / 100,) * 2 if n < 7 else (0.02, 0.02)) for n in range(12)}
    q = options(12, 11, prices)
    assert q.options == ("0", "1", "2", "3", "4", "5", "6", "Other") and q.resolution == "Other"
    assert options(12, 3, prices).resolution == "3" and options(12, 3, prices).options == q.options
    assert sum(q.crowd) == pytest.approx(1) and q.crowd[-1] == pytest.approx(0.1 / 1.01)


@pytest.mark.parametrize(
    ("count", "winner", "prices"),
    [
        (2, 0, {}),  # two sides are a yes/no question
        (3, 9, {}),  # nothing on the list came true
        (3, 0, {"E-1-0": (0.97, 0.99), "E-1-1": (0.0, 0.01), "E-1-2": (0.0, 0.01)}),  # as good as settled
        (3, 0, {"E-1-2": (None, None)}),  # no price for an option
        (3, 0, {"E-1-0": (0.1, 0.1), "E-1-1": (0.1, 0.1), "E-1-2": (0.1, 0.1)}),  # prices that don't add up
    ],
)
def test_an_event_that_gives_no_fair_choice_is_left_out(count, winner, prices):
    assert options(count, winner, prices) is None


RAIN = (0.95, 0.80, 0.55, 0.30, 0.10)  # the market's chance of more than 1, 2, 3, 4 and 5 inches


def rain(value="3.4", chances=RAIN, kind="greater", label="Above {} inches", **changes):
    markets = [
        market(
            f"E-1-{n}", strike_type=kind, floor_strike=n, yes_sub_title=label.format(n), expiration_value=value,
            result="yes" if kalshi._figure(value) is not None and kalshi._figure(value) > n else "no",
        )
        for n in range(1, len(chances) + 1)
    ]  # fmt: skip
    prices = {f"E-1-{n}": (chance, chance) for n, chance in enumerate(chances, 1)}
    return event("E-1", *(one | changes for one in markets), title="Rain in Houston in Nov 2026?"), prices


def test_a_row_of_sizes_is_one_question_for_the_number():
    q = kalshi.number(service([rain()[0]], rain()[1]), "E-1", MOMENT)
    assert (q.type, q.unit, q.resolution) == ("numeric", "inches", "3.4")
    assert q.title == "Rain in Houston in Nov 2026? (On Dec 4, 2026) What will the number be?"
    assert (q.lower, q.upper, q.open_lower, q.open_upper) == (0.0, 7.0, False, True) and "E-1-1 is it" in q.text
    cdf = list(q.crowd)
    numeric.check(cdf, q)
    assert numeric.quantile(cdf, 0.45, q) == pytest.approx(3, abs=0.1)  # 55% for more than 3 inches
    assert numeric.quantile(cdf, 0.90, q) == pytest.approx(5, abs=0.2) and replay.points(q, cdf) > 0
    costs = kalshi.number(service([rain(label="At least ${}")[0]], rain()[1]), "E-1", MOMENT)
    assert costs.unit == "dollars"


@pytest.mark.parametrize(
    "changes",
    [
        {"value": "No"},
        {"value": "3.4 million"},
        {"chances": RAIN[:3]},  # too few sizes
        {"chances": (0.3, 0.2, 0.1, 0.05)},  # the middle lies below the first size
        {"kind": "between"},
        {"result": "no"},  # the sizes are in another unit than the value
    ],
)
def test_sizes_that_do_not_give_the_number_are_left_out(changes):
    found, prices = rain(**changes)
    assert kalshi.number(service([found], prices), "E-1", MOMENT) is None


def test_a_draw_makes_numbers_of_rows_first_and_yes_no_of_the_rest():
    events = []
    for n, name in enumerate(("apple", "berry", "cherry", "lemon")):
        one, _ = rain()
        markets = [m | {"ticker": m["ticker"].replace("E-1", f"R-{n}")} for m in one["markets"]]
        events.append(one | {"event_ticker": f"R-{n}", "series_ticker": "KXR", "title": name, "markets": markets})
    prices = {f"R-{n}-{k}": (chance, chance) for n in range(4) for k, chance in enumerate(RAIN, 1)}
    session = service(events, prices, topics={"KXR": "Health"})
    sizes = {"number, science": 3, "yes/no, science": 3, "choice, science": 3}
    drawn = kalshi.draw(session, [MOMENT, moment_of(date(2026, 11, 3))], sizes)
    assert [len(drawn[f"{form}, science"]) for form in ("number", "yes/no", "choice")] == [3, 1, 0]
    asked = {(day, ticker) for found in drawn.values() for day, ticker, *_ in found}
    assert asked == {("2026-11-24", f"R-{n}") for n in range(4)}


@pytest.mark.parametrize(("opened", "day"), [("2026-11-01", "2026-11-10"), ("2026-11-12", "2026-11-14")])
def test_an_event_is_asked_about_ten_days_ahead_or_as_soon_as_it_was_open(opened, day):
    dates = {"open_time": f"{opened}T20:00:00Z", "close_time": "2026-11-20T10:00:00Z"}
    dates |= {"expected_expiration_time": "2026-11-20T10:00:00Z", "volume_fp": "2000.00"}
    early = event("X-1", market("X-1-A", **dates), series="KXX")
    session = service([early | {"markets": []}], topics={"KXX": "World"}, archive={"X-1": early["markets"]})
    days = [moment_of(date(2026, 11, number)) for number in range(3, 25)]
    assert kalshi.draw(session, days, {"yes/no, politics": 5}) == {"yes/no, politics": [[day, "X-1", "X-1-A"]]}


@pytest.mark.parametrize(
    ("kind", "title", "answer"),
    [
        ("greater", "How many orders?", "4.0"),
        ("greater_or_equal", "How many orders?", "3.0"),
        ("greater", "Rate?", None),
    ],
)
def test_a_count_follows_from_its_steps_when_the_service_gives_only_words(kind, title, answer):
    found, prices = rain(kind=kind)
    for n, one in enumerate(found["markets"], 1):
        one["expiration_value"] = one["result"] = "yes" if n <= 3 else "no"
    q = kalshi.number(service([found | {"title": title}], prices), "E-1", MOMENT)
    assert (q and q.resolution) == answer


@pytest.mark.parametrize(
    ("size", "label", "unit"),
    [
        (3.0, "Above 3 inches", "inches"), (64.0, "At least $64", "dollars"), (16.4, "Above 16.4%", "percent"),
        (20000.0, "Above 20K", ""), (500.0, "Above 500T tokens", "T tokens"), (2.5, "At least 3 dates cancelled",
        "dates cancelled"), (1.4e11, "Above $140 billion", "dollars"), (45.0, "Above 45", ""),
    ],
)  # fmt: skip
def test_the_unit_comes_from_the_label_and_fits_the_size(size, label, unit):
    assert kalshi._unit(size, {"yes_sub_title": label}) == unit


def test_markets_that_moved_to_the_archive_are_still_found():
    old = {"E-1": [market("E-1-A", result="yes")]}
    session = service([event("E-1", market("E-1-B"))], archive=old)
    assert kalshi.yes_no(session, "E-1", "E-1-A", MOMENT).resolution == "yes"
    assert any(url.endswith("/historical/markets/E-1-A/candlesticks") for _, url, _ in session.calls)


def test_a_draw_takes_each_event_once_by_lot_and_stops_when_it_has_enough():
    events = [event(f"W-{n}", *(market(f"W-{n}-{c}") for c in "ABCDE"), series="KXW") for n in range(200)]
    events += [event(f"M-{n}", *(market(f"M-{n}-{c}") for c in "AB"), series="KXM") for n in range(5)]
    events += [event("N-1", market("N-1-A"), series="KXN"), event("S-1", market("S-1-A"), series="KXS")]
    topics = {"KXW": "Climate and Weather", "KXM": "Politics", "KXN": "Crypto", "KXS": "Sports"}
    for n, one in enumerate(events):
        one["title"] = f"{'abcdefghij'[n % 10] * 5} {'klmnopqrst'[n // 10 % 10] * 5} {'uvw'[n // 100] * 5}"
    sizes = {"yes/no, weather": 20, "yes/no, politics": 20, "yes/no, sports": 10, "choice, politics": 10}
    settled = {"M-1-A": (0.99, 0.99), "M-1-B": (0.01, 0.01)}
    session = service(events, settled, topics=topics)
    drawn = kalshi.draw(session, [MOMENT], sizes)
    assert {kind: len(found) for kind, found in drawn.items()} == {
        "yes/no, weather": 20, "yes/no, politics": 4, "yes/no, sports": 0, "choice, politics": 0,
    }  # fmt: skip
    assert {day for day, *_ in drawn["yes/no, weather"]} == {"2026-11-24"}
    assert len({ticker for _, ticker, _ in drawn["yes/no, weather"]}) == 7  # three from each event
    assert len([call for call in session.calls if call[2]["params"].get("tickers")]) == 3  # not all of the weather
    assert drawn == kalshi.draw(service(events[::-1], settled, topics=topics), [MOMENT], sizes)


def test_a_fresh_round_asks_what_is_open_today_with_the_price_of_this_moment():
    rows, prices = rain()
    rows = rows | {"event_ticker": "R-1", "series_ticker": "KXR", "title": "How much rain?"}
    rows["markets"] = [m | {"ticker": m["ticker"].replace("E-1", "R-1"), "result": ""} for m in rows["markets"]]
    which = [market(f"C-1-{n}", result="") for n in "ABC"]
    events = [
        rows,
        event("C-1", *which, series="KXR", title="Which one?", mutually_exclusive=True),
        event("Y-1", market("Y-1-A", result="", volume_fp="2000"), series="KXR", title="Something else"),
        event("Z-1", market("Z-1-A", result="yes", volume_fp="2000"), series="KXR", title="Decided already"),
    ]
    prices = {ticker.replace("E-1", "R-1"): price for ticker, price in prices.items()}
    prices |= {f"C-1-{n}": (price, price) for n, price in zip("ABC", (0.5, 0.3, 0.2), strict=True)}
    found = kalshi.fresh(service(events, prices, topics={"KXR": "Health"}), MOMENT, 30)
    assert [(q.type, q.tournament) for q in found] == [
        ("numeric", "fresh: number, science, round 2026-11-24"),
        ("binary", "fresh: yes/no, science, round 2026-11-24"),
        ("multiple_choice", "fresh: choice, science, round 2026-11-24"),
    ]
    assert all(q.resolution is None and q.crowd and q.open_time == MOMENT for q in found)
    assert all(q.resolve_time == datetime(2026, 12, 4, 15, tzinfo=UTC) for q in found)
    assert found[1].url.endswith("/Y-1") and found[2].crowd == pytest.approx((0.5, 0.3, 0.2))
    assert len(kalshi.fresh(service(events, prices, topics={"KXR": "Health"}), MOMENT, 2)) == 2


def test_the_service_is_asked_again_when_it_is_busy(monkeypatch):
    waits, answers = [], [Response(429, body={}), Response(503, body={}), Response(body={"series": [1]})]
    monkeypatch.setattr(kalshi.time, "sleep", waits.append)
    assert kalshi._series(Session(lambda *args: answers.pop(0)), "Health") == [1] and waits == [1, 2]
    with pytest.raises(RuntimeError):
        kalshi._series(Session(lambda *args: Response(500, body={})), "Health")


def archive(first_out=date(2026, 12, 4)):
    """ALFRED with pretend values: the one for November comes out on `first_out` and is corrected five days later."""

    def answer(method, url, kw):
        asked, dice = kw["params"], random.Random(kw["params"]["id"])
        then, rows, when = date.fromisoformat(asked["vintage_date"]), [], date(2021, 1, 1)
        while when <= date(2026, 10, 1):
            rows.append((when, dice.gauss(0, 100) if asked.get("transformation") else dice.gauss(5, 0.1)))
            when = (when + timedelta(days=32)).replace(day=1)
        if then >= first_out:
            rows.append((when, 777.0 if then < first_out + timedelta(days=5) else 778.0))
        return Response(text="\n".join(["observation_date,X", *(f"{when},{value:.4f}" for when, value in rows)]))

    return Session(answer)


def test_a_statistic_is_asked_as_it_stood_on_the_day():
    q = figures.figure(archive(), "PAYEMS", date(2026, 11, 24))
    assert q.title.endswith("from the month before be for November 2026?") and float(q.resolution) in (777.0, 778.0)
    assert "October 2026" in q.description and "November 2026:" not in q.description and "77" + "7" not in q.description
    assert q.open_lower and q.lower < 0 < q.upper and q.unit == "thousand jobs"
    numeric.check(list(q.crowd), q)
    assert abs(numeric.quantile(q.crowd, 0.5, q)) < 60 < numeric.quantile(q.crowd, 0.84, q) < 150  # its usual spread
    level = figures.figure(archive(), "UNRATE", date(2026, 11, 24))
    last = float(level.description.split(" was ")[1].split(",")[0])
    assert numeric.quantile(level.crowd, 0.5, level) == pytest.approx(last, abs=0.02) and level.lower > 0


def test_each_value_is_asked_once_on_the_day_nearest_to_it_and_not_in_its_last_two_days():
    days = [date(2026, 11, day) for day in (3, 10, 17, 24)]
    drawn = figures.draw(archive(), days)
    assert {day for day, _ in drawn} == {"2026-11-24"} and len(drawn) == len(figures.FIGURES)
    assert {day for day, _ in figures.draw(archive(date(2026, 11, 25)), days)} == {"2026-11-17"}
    assert figures.draw(archive(date(2026, 12, 20)), days) == []
    assert figures.figure(archive(date(2026, 12, 20)), "UNRATE", days[-1]) is None


@pytest.fixture
def paper(tmp_path):
    path = tmp_path / "bootcamp.json"
    whole = {kind: [[f"{kind}-{n}", "x"] for n in range(10 * rounds)] for kind, rounds in bootcamp.ROUNDS.items()}
    path.write_text(json.dumps(whole), encoding="utf-8")
    return path


def test_a_night_has_nine_rounds_of_ten_and_any_start_of_it_is_a_fair_sample(paper, monkeypatch):
    from .fakes import question

    monkeypatch.setattr(bootcamp, "_question", lambda s, kind, entry: question(title=entry[0]) if entry else None)
    nights = [bootcamp.questions(None, night, path=paper) for night in (1, 2, 3)]
    assert [len(found) for found in nights] == [90, 90, 90]
    assert len({q.title for found in nights for q in found}) == 270
    assert len({q.tournament for q in nights[0]}) == 9
    assert nights[0][0].tournament == "bootcamp: number, statistics, round 1"
    assert len({q.tournament for q in nights[0][:9]}) == 9
    assert bootcamp.questions(None, 1, count=5, skip=9, path=paper) == nights[0][9:14]
    assert bootcamp.questions(None, 4, path=paper) == [] and bootcamp.night_of("bootcamp-2") == 2
    assert bootcamp.night_of("numbers-2026-11-24") is None


def test_the_last_round_of_a_kind_may_be_short(tmp_path, monkeypatch):
    from .fakes import question

    path = tmp_path / "bootcamp.json"
    path.write_text(json.dumps({"number, science": [["day", n] for n in range(17)], "yes/no, weather": [["day", "w"]]}))
    monkeypatch.setattr(bootcamp, "_question", lambda s, kind, entry: question(title=f"{kind} {entry[1]}"))
    found = bootcamp.questions(None, 1, path=path)
    first = {q.title for q in found[:3]}
    assert len(found) == 18 and first == {"yes/no, weather w", "number, science 0", "number, science 10"}
    assert sum(q.tournament.endswith("science, round 2") for q in found) == 7


def test_the_paper_has_every_kind_and_no_question_twice():
    paper = json.loads(bootcamp.PAPER.read_text(encoding="utf-8"))
    assert list(paper) == list(bootcamp.ROUNDS) and len(bootcamp.nights(paper)) == 3
    entries = [tuple(entry) for found in paper.values() for entry in found]
    assert len(entries) == len(set(entries))
    assert all(10 * (bootcamp.ROUNDS[kind] - 1) + 7 <= len(found) for kind, found in paper.items())
    assert all("2026-11-03" <= day <= "2026-11-24" for day, *_ in entries)  # later ones belong to the closed half


def test_a_bootcamp_is_started_by_its_name(monkeypatch):
    asked = []
    monkeypatch.setattr(bootcamp, "questions", lambda session, *args: asked.append(args) or [])
    assert cli.main(["replay", "--rounds", "bootcamp-2", "--count", "30", "--list"]) == 1 and asked == [(2, 30, 0)]
    monkeypatch.setattr(bootcamp, "draw", lambda session, days: {"yes/no, weather": [["A", "B"]]})
    assert cli.main(["draw", "--half", "bootcamp", "--days", "2026-11-24"]) == 0
    assert cli.main(["draw", "--half", "bootcamp", "--days", "2026-10-24"]) == 1
