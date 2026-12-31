import json
from datetime import UTC, date, datetime

import pytest

from forecast_bot import cli, polymarket

from .fakes import Response, Session

DAY = date(2026, 12, 8)
MOMENT = datetime(2026, 12, 8, 15, tzinfo=UTC)


def market(number, **changes):
    return {
        "id": str(number), "question": f"Will  {number} happen by December 20?", "description": f"Rules {number}.",
        "startDate": "2026-12-01T10:00:00Z", "endDate": "2026-12-20T12:00:00Z", "closedTime": "2026-12-20 18:02:11+00",
        "outcomes": '["Yes", "No"]', "outcomePrices": '["0", "1"]', "clobTokenIds": json.dumps([f"y{number}", "n"]),
        "volumeNum": 50_000, **changes,
    }  # fmt: skip


def event(number, *markets, tags=("politics",)):
    return {"id": number, "slug": f"event-{number}", "tags": [{"slug": tag} for tag in tags], "markets": list(markets)}


def service(events, prices=None):
    def answer(method, url, kw):
        if url == polymarket.PRICES:
            price = (prices or {}).get(kw["params"]["token_id"], 0.3)
            point = {"timestamp": int(MOMENT.timestamp()) - 600, "price": price, "resolution_seconds": 1800}
            return Response(body={"data": [point] if price is not None else [], "pagination": {}})
        offset, subject = kw["params"]["offset"], kw["params"]["tag_slug"]
        listed = [e for e in events if any(tag["slug"] == subject for tag in e["tags"])]
        return Response(body=listed[offset : offset + polymarket.PAGE])

    return Session(answer)


def test_a_round_is_a_day_and_its_questions_look_like_live_ones():
    session = service([event(1, market(11, outcomePrices='["1", "0"]'), tags=("politics", "world"))])
    (q,) = polymarket.round_questions(session, DAY, 5)
    assert (q.title, q.resolution) == ("Will 11 happen by December 20?", "yes")
    assert q.resolution_criteria == "Rules 11.\n\nThis question was created on December 1, 2026."
    assert q.open_time == MOMENT and q.close_time == datetime(2026, 12, 20, 12, tzinfo=UTC)
    assert q.crowd == (0.7, 0.3) and q.tournament == "polymarket-2026-12-08" and q.type == "binary"
    window = session.calls[0][2]["params"]
    assert window["end_date_min"] == "2026-12-10T15:00:00Z" and window["end_date_max"] == "2026-12-26T15:00:00Z"
    prices = [call for call in session.calls if call[1] == polymarket.PRICES]
    assert len(prices) == 1 and prices[0][2]["params"]["as_of"] == int(MOMENT.timestamp())


@pytest.mark.parametrize(
    "changes",
    [
        {"startDate": "2026-12-08T10:00:00Z"},  # opened too late
        {"endDate": "2026-12-09T10:00:00Z"},  # due too soon
        {"endDate": "2027-01-20T10:00:00Z"},  # due too late
        {"closedTime": "2026-12-08 09:00:00+00"},  # decided before the moment
        {"closedTime": None},
        {"outcomePrices": '["0.5", "0.5"]'},
        {"outcomes": '["Up", "Down"]'},
        {"volumeNum": 900},
        {"clobTokenIds": None},
        {"id": None},
        {"outcomePrices": "nonsense"},
    ],
)
def test_a_question_that_was_not_open_or_has_no_clear_answer_is_left_out(changes):
    assert polymarket.round_questions(service([event(1, market(11, **changes))]), DAY, 5) == []


def test_kinds_that_tournaments_do_not_ask_and_settled_prices_are_left_out():
    events = [event(1, market(11), tags=("culture", "sports")), event(2, market(21)), event(3, market(31))]
    found = polymarket.round_questions(service(events, {"y21": 0.99, "y31": None}), DAY, 5)
    assert found == []
    two = [event(2, market(21), market(22), market(23))]
    (q,) = polymarket.round_questions(service(two, {"y21": 0.99, "y22": 0.98}), DAY, 5)
    assert q.question_id == 23


def test_there_is_one_question_for_each_event_in_a_fixed_mixed_order_on_every_page():
    events = [event(i, market(10 * i), market(10 * i + 1)) for i in range(1, 151)]
    first = polymarket.round_questions(service(events), DAY, 20)
    again = polymarket.round_questions(service(list(reversed(events))), DAY, 20)
    assert [q.question_id for q in first] == [q.question_id for q in again]
    assert len({q.url for q in first}) == 20 and any(q.question_id > 1000 for q in first)
    rest = polymarket.round_questions(service(events), DAY, 500, skip=20)
    assert len(rest) == 130 and not {q.question_id for q in rest} & {q.question_id for q in first}


def test_an_error_past_the_last_page_ends_the_list_but_an_error_at_the_start_does_not_hide():
    events = [event(i, market(10 * i)) for i in range(1, 101)]
    good = service(events)

    def limited(method, url, kw):
        beyond = url == polymarket.EVENTS and kw["params"]["offset"] >= 100
        return Response(422, body={}) if beyond else good.answer(method, url, kw)

    assert len(polymarket.round_questions(Session(limited), DAY, 500)) == 100
    with pytest.raises(RuntimeError):
        polymarket.round_questions(Session(lambda m, u, kw: Response(500, body={})), DAY, 5)


def test_a_round_that_the_models_may_remember_is_refused(monkeypatch, capfd):
    monkeypatch.setattr(polymarket, "round_questions", lambda *args: 1 / 0)
    assert cli.main(["replay", "--rounds", "polymarket-2026-10-01", "--list"]) == 1
    assert "pick a day after 2026-11-01" in capfd.readouterr().err
    assert polymarket.day_of("polymarket-2026-12-08") == DAY and polymarket.day_of("minibench-2026-11-30") is None


def test_a_price_must_be_from_before_the_moment_and_not_too_old(monkeypatch):
    waits = []
    monkeypatch.setattr(polymarket.time, "sleep", waits.append)
    now = int(MOMENT.timestamp())
    answers = {
        "old": Response(body={"data": [{"timestamp": now - 4 * 86_400, "price": 0.4}]}),
        "late": Response(body={"data": [{"timestamp": now + 60, "price": 0.4}]}),
        "none": Response(404, body={"error": "x"}),
        "good": Response(body={"data": [{"timestamp": now, "price": 0.4}]}),
    }
    session = Session(lambda m, u, kw: answers[kw["params"]["token_id"]])
    assert [polymarket._price(session, name, MOMENT) for name in answers] == [None, None, None, 0.4]
    busy = [Response(429, body={}), answers["good"]]
    assert polymarket._price(Session(lambda m, u, kw: busy.pop(0)), "good", MOMENT) == 0.4 and waits[-1] == 5


def test_at_most_two_questions_are_about_the_same_thing():
    parties = ["Will PP win Cádiz", "Will Vox win Murcia", "Will Sumar win Madrid", "Will PSOE win Seville"]
    events = [
        event(i, market(10 * i, question=f"{party} in the 2026 Spanish general election?"))
        for i, party in enumerate(parties, start=1)
    ]
    events.append(event(9, market(90, question="Will a governor resign over the budget?")))
    found = polymarket.round_questions(service(events), DAY, 9)
    assert sum("Spanish" in q.title for q in found) == 2 and len(found) == 3
