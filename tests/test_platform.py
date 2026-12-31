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


def test_recent_questions_reads_one_page_of_closed_posts_and_what_the_others_said():
    raw = binary_raw(11, aggregations={"unweighted": {"latest": {"forecast_values": [0.2, 0.8]}}})
    client, session = platform(lambda m, u, kw: Response(body={"results": [post(1, raw)], "next": "more"}))
    (found,) = client.recent_questions("minibench", 5, skip=20)
    assert found.question_id == 11 and found.crowd == (0.2, 0.8)
    params = session.calls[0][2]["params"]
    assert len(session.calls) == 1 and params["statuses"] == "closed" and params["with_cp"] == "true"
    assert (params["limit"], params["offset"]) == (5, 20)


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
