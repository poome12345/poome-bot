from datetime import UTC, datetime

import pytest
import requests

from forecast_bot.platform import Platform, PlatformError

from .fakes import Response, Session, binary_raw, post, question


def platform(answer, token="tok"):
    session = Session(answer)
    return Platform(token, session=session, sleep=lambda s: None), session


def test_token_header_and_pagination_until_the_last_page():
    pages = [
        {"results": [post(1, binary_raw(11)), post(2, binary_raw(12))], "next": "page-2"},
        {"results": [post(3, binary_raw(13))], "next": None},
    ]
    client, session = platform(lambda m, u, kw: Response(body=pages[kw["params"]["offset"] // 100]))
    questions = client.open_questions("minibench")
    assert [q.question_id for q in questions] == [11, 12, 13]
    assert session.headers["Authorization"] == "Token tok"
    params = session.calls[0][2]["params"]
    assert params["tournaments"] == "minibench" and params["statuses"] == "open" and params["with_cp"] == "true"


def bare(qid, **extra):
    """A closed question as Metaculus sends it to a bot that did not forecast it: without its rules."""
    return {**binary_raw(qid, **extra), "description": None, "resolution_criteria": None, "fine_print": None}


def test_every_list_asks_for_the_rules():
    client, session = platform(lambda m, u, kw: Response(body={"results": [], "next": None}))
    client.open_questions("minibench")
    client.recent_questions("minibench", 5)
    client.resolved_questions("minibench")
    asked = [call[2]["params"] for call in session.calls]
    assert len(asked) == 3 and all(params["include_descriptions"] == "true" for params in asked)


def test_rules_that_are_missing_all_the_same_are_fetched_from_the_question_itself():
    whole = {"id": 3, "title": "Which one?", "group_of_questions": {"questions": [binary_raw(11), binary_raw(12)]}}
    client, session = platform(lambda m, u, kw: Response(body=whole))
    left_out = question(post_id=3, question_id=12, resolution_criteria=" ", tournament="minibench")
    found = client.with_rules(left_out)
    assert found.resolution_criteria == "Resolves per https://example.org/rain." and found.description
    assert (found.title, found.tournament, found.question_id) == ("Test question", "minibench", 12)
    assert [call[1] for call in session.calls] == ["https://www.metaculus.com/api/posts/3/"]
    assert client.with_rules(found) is found and len(session.calls) == 1  # they are here already


def test_a_question_that_has_no_rules_anywhere_stays_as_it_is():
    client, _ = platform(lambda m, u, kw: Response(body=post(1, bare(10))))
    assert client.with_rules(question()).resolution_criteria == ""


def test_an_empty_page_ends_the_walk_even_with_a_next_link():
    client, session = platform(lambda m, u, kw: Response(body={"results": [], "next": "more"}))
    assert client.open_questions("series-2") == []
    assert len(session.calls) == 1


def test_forecast_and_comment_bodies():
    client, session = platform(lambda m, u, kw: Response(body={}))
    client.post_forecast(question(), {"probability_yes": 0.3})
    client.post_comment(1, "why")
    (m1, u1, k1), (m2, u2, k2) = session.calls
    assert (m1, u1) == ("POST", "https://www.metaculus.com/api/questions/forecast/")
    assert k1["json"] == [{"question": 10, "source": "api", "probability_yes": 0.3}]
    assert u2.endswith("/api/comments/create/")
    assert k2["json"] == {"on_post": 1, "text": "why", "is_private": True, "included_forecast": True}


def test_rate_limits_are_retried_and_client_errors_are_not_and_never_repeat_the_forecast():
    answers = iter([Response(429, text="slow"), Response(body={"results": [], "next": None})])
    client, session = platform(lambda m, u, kw: next(answers))
    client.open_questions("x")
    assert len(session.calls) == 2
    client, session = platform(lambda m, u, kw: Response(400, text="probability_yes 0.31 is refused"))
    with pytest.raises(PlatformError) as error:
        client.post_forecast(question(), {"probability_yes": 0.31})
    assert error.value.status == 400 and "0.31" not in str(error.value) and len(session.calls) == 1


def test_a_rehearsal_leaves_out_closed_questions_whose_rules_metaculus_keeps_back(caplog):
    """It shows them only to bots that forecast the question in time. From a title alone there is nothing to learn."""
    raw = binary_raw(11, aggregations={"unweighted": {"latest": {"forecast_values": [0.2, 0.8]}}})
    listed = {"results": [post(1, raw), post(2, bare(12)), post(3, bare(13))], "next": "more"}
    client, session = platform(lambda m, u, kw: Response(body=listed))
    (found,) = client.recent_questions("minibench", 5, skip=20)
    assert found.question_id == 11 and found.crowd == (0.2, 0.8)
    assert "minibench: 2 of 3 left out" in caplog.text
    params = session.calls[0][2]["params"]
    assert len(session.calls) == 1 and params["statuses"] == "closed" and params["with_cp"] == "true"
    assert (params["limit"], params["offset"]) == (5, 20)


def test_a_rehearsal_in_the_practice_area_takes_its_open_questions():
    """They count for nothing and come with their rules, in every type. Members of a group that are over stay out."""
    members = [binary_raw(11), binary_raw(12, resolution="yes")]
    group = {"id": 3, "title": "Which one?", "group_of_questions": {"questions": members}}
    client, session = platform(lambda m, u, kw: Response(body={"results": [group], "next": None}))
    assert [q.question_id for q in client.recent_questions("bot-testing-area", 5)] == [11]
    assert session.calls[0][2]["params"]["statuses"] == "open"


def tournament(slug, name, start, end):
    return {
        "slug": slug,
        "name": name,
        "start_date": f"{start}T00:00:00Z",
        "close_date": f"{end}T00:00:00Z" if end else None,
    }


def test_open_bot_tournaments_are_found_by_name_and_dates():
    now = datetime(2027, 1, 7, tzinfo=UTC)
    listing = {
        "results": [
            tournament("fall", "Fall 2026 FutureEval Bot Tournament", "2026-09-28", "2027-01-06"),
            tournament("spring", "Spring 2027 FutureEval Bot Tournament", "2027-01-05", "2027-05-06"),
            tournament("later", "Summer 2027 FutureEval Bot Tournament", "2027-05-18", None),
            tournament("other", "Epoch AI Robotics", "2026-04-24", None),
        ]
    }
    client, session = platform(lambda m, u, kw: Response(body=listing))
    assert client.active_bot_tournaments(now) == ["spring"]
    assert session.calls[0][1].endswith("/api/projects/tournaments/")


def flaky(first, then):
    """An answer function that raises or returns each item of `first`, then `then`."""
    queue = list(first)

    def answer(method, url, kw):
        item = queue.pop(0) if queue else then
        if isinstance(item, Exception):
            raise item
        return item

    return answer


def test_a_read_timeout_is_retried_on_reads_and_on_the_forecast_post():
    client, session = platform(
        flaky(
            [requests.ReadTimeout("slow"), Response(502, text="gateway")], Response(body={"results": [], "next": None})
        )
    )
    assert client.open_questions("x") == []
    assert len(session.calls) == 3
    client, session = platform(
        flaky([requests.ReadTimeout("slow"), requests.ConnectionError("reset")], Response(body={}))
    )
    client.post_forecast(question(), {"probability_yes": 0.3})
    assert len(session.calls) == 3


def test_timeouts_give_up_after_the_last_try_with_a_platform_error():
    client, session = platform(flaky([], requests.ReadTimeout("slow")))
    with pytest.raises(PlatformError, match="failed after 4 tries"):
        client.open_questions("x")
    assert len(session.calls) == 4


def test_a_comment_is_never_repeated_after_a_read_timeout_or_a_server_error():
    for failure in (requests.ReadTimeout("slow"), Response(500, text="boom"), requests.ConnectionError("reset")):
        client, session = platform(flaky([failure], Response(body={})))
        with pytest.raises(PlatformError):
            client.post_comment(1, "why")
        assert len(session.calls) == 1


def test_a_comment_is_repeated_when_the_server_cannot_have_acted():
    for failure in (requests.ConnectTimeout("no route"), Response(503, text="busy"), Response(429, text="slow")):
        client, session = platform(flaky([failure], Response(body={})))
        client.post_comment(1, "why")
        assert len(session.calls) == 2
