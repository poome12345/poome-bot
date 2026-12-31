import math
import random
from datetime import UTC, date, datetime, timedelta

import pytest
import requests

from forecast_bot import cli, numeric, replay, series

from .fakes import Response, Session

DAY = date(2026, 11, 24)  # a Tuesday
START = DAY - series.HISTORY


def which(name):
    return next(s for s in series.SERIES if s.id == name.rsplit("/")[-1])


def rows(name):
    """A pretend series that moves by about 1% a step, with a gap here and there, and goes on after the day."""
    dice, one = random.Random(name), which(name)
    value, found = 100.0 if one.ratio else 4.0, []
    for n in range((series.HISTORY + 2 * series.AHEAD).days):
        when = START + timedelta(days=n)
        if when.weekday() == 5 if one.weekly else when.weekday() < 5:
            value *= math.exp(dice.gauss(0, 0.01))
            found.append((when, "." if dice.random() < 0.03 else f"{value:.4f}"))
    return found


def source(broken=(), flat=()):
    def answer(method, url, kw):
        name = kw["params"]["id"]
        if name in broken:
            raise requests.ConnectionError("no answer")
        body = [f"{when},{'5.00' if name in flat else value}" for when, value in rows(name)]
        return Response(text="\n".join([f"observation_date,{name}", *body]))

    return Session(answer)


def test_a_question_tells_what_was_known_on_the_day_and_nothing_newer():
    found = series.round_questions(source(), DAY)
    assert len(found) == len(series.SERIES) and len({q.question_id for q in found}) == len(found)
    for q in found:
        one = which(q.url)
        values = {when: value for when, value in rows(one.id) if value != "."}
        last_known = DAY - timedelta(days=one.lag)
        parts = q.description.split("values: ")[1].split("; ")
        told = [date.fromisoformat(part.split(": ")[0]) for part in parts]
        assert max(told) == max(when for when in values if when <= last_known) and len(told) == series.SHOWN
        due = min(when for when in values if when >= DAY + series.AHEAD - timedelta(days=one.lag))
        assert float(q.resolution) == float(values[due]) and str(due) in q.resolution_criteria
        assert f"{due.day}, {due.year}" in q.title and q.resolve_time.date() == due + timedelta(days=one.lag)
        assert values[due] not in q.text or values[due] in {values[when] for when in told}
        assert q.open_time == datetime(2026, 11, 24, 15, tzinfo=UTC) < q.close_time < q.resolve_time


def test_plain_statistics_are_a_fair_and_legal_forecast():
    for q in series.round_questions(source(), DAY):
        cdf = list(q.crowd)
        numeric.check(cdf, q)
        last = float(q.description.split(" was ")[1].split(", for")[0].replace(",", ""))
        assert q.lower < last < q.upper
        assert numeric.quantile(cdf, 0.5, q) == pytest.approx(last, rel=0.01)  # as likely up as down
        steps = 2 if which(q.url).weekly else 8
        assert 0.5 < (numeric.quantile(cdf, 0.84, q) / last - 1) / (0.01 * math.sqrt(steps)) < 1.6
        assert math.isfinite(replay.points(q, cdf))


def test_a_series_that_is_missing_or_never_moves_is_left_out():
    found = series.round_questions(source(broken=("SOFR",), flat=("DGS10",)), DAY)
    assert len(found) == len(series.SERIES) - 2
    assert not any(q.url.endswith(("/SOFR", "/DGS10")) for q in found)


def test_the_order_is_mixed_and_always_the_same():
    first, again = series.round_questions(source(), DAY), series.round_questions(source(), DAY)
    assert first == again and [q.url.rsplit("/")[-1] for q in first] != [s.id for s in series.SERIES]


@pytest.mark.parametrize(("day", "code"), [("2026-11-24", 0), ("2026-12-08", 1), ("2026-09-01", 1)])
def test_a_round_of_numbers_is_listed_unless_its_day_is_closed_or_too_old(monkeypatch, day, code):
    session = source()
    monkeypatch.setattr("requests.Session", lambda: session)
    assert cli.main(["replay", "--rounds", f"numbers-{day}", "--count", "5", "--list"]) == code
    assert bool(session.calls) is (code == 0)
