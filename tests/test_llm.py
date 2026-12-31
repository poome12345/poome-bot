import pytest
import requests

from forecast_bot import llm
from forecast_bot.llm import Gemini, GeminiPool, LlmError, QuotaExhausted, RateLimiter

from .fakes import Response, Session

OK = {"candidates": [{"content": {"parts": [{"text": "fine"}]}}]}


def gemini(answers, limiter=None):
    answers = list(answers)
    session = Session(lambda m, u, kw: _next(answers))
    sleeps = []
    return Gemini("flash", "key", session=session, sleep=sleeps.append, limiter=limiter), session, sleeps


def _next(answers):
    answer = answers.pop(0)
    if isinstance(answer, Exception):
        raise answer
    return answer


def test_a_server_retry_hint_sets_the_wait_and_the_call_then_succeeds():
    hinted = Response(429, text='{"error": {"details": [{"retryDelay": "17s"}]}}')
    model, session, sleeps = gemini([hinted, Response(body=OK)])
    assert model.complete("q", 0.3).text == "fine"
    assert sleeps == [18.0] and len(session.calls) == 2


def test_a_hung_call_is_retried_and_the_total_wait_is_bounded():
    model, session, sleeps = gemini([requests.Timeout("read timed out")] * 6)
    with pytest.raises(LlmError):
        model.complete("q", 0.3)
    assert len(session.calls) <= 4 and sum(sleeps) <= llm.RETRY_BUDGET
    assert session.calls[0][2]["timeout"] == llm.REQUEST_TIMEOUT


def test_a_daily_quota_is_not_retried_and_stops_later_calls_without_a_request():
    spent = Response(429, text='{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}')
    model, session, sleeps = gemini([spent])
    with pytest.raises(QuotaExhausted):
        model.complete("q", 0.3)
    with pytest.raises(QuotaExhausted):
        model.complete("q", 0.3)
    assert len(session.calls) == 1 and sleeps == []


def test_the_limiter_spaces_request_starts():
    now = [0.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(rpm=12, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        limiter.wait()
    assert waits == [5.0, 5.0]


def pool(*answer_lists):
    models = [gemini(answers)[0] for answers in answer_lists]
    for index, model in enumerate(models):
        model.name = f"m{index}"
    return GeminiPool(models), models


def test_the_pool_moves_on_when_a_model_has_no_daily_quota_and_remembers_it():
    spent = Response(429, text="Requests per day limit: PerDay")
    group, models = pool([spent], [Response(body=OK), Response(body=OK)])
    first = group.complete("q", 0.3)
    second = group.complete("q", 0.3)
    assert (first.text, first.model, second.model) == ("fine", "m1", "m1")
    assert models[0].unusable and len(models[0].session.calls) == 1  # asked once, then skipped
    assert group.usable()


def test_the_pool_can_leave_a_model_out():
    group, models = pool([Response(body=OK)], [Response(body=OK)])
    assert group.complete("q", 0.3, skip={"m0"}).model == "m1"
    assert models[0].session.calls == []
    with pytest.raises(QuotaExhausted):
        group.complete("q", 0.3, skip={"m0", "m1"})


def test_a_model_that_does_not_exist_is_asked_once():
    group, models = pool([Response(404, text="not found")], [Response(body=OK), Response(body=OK)])
    assert [group.complete("q").model, group.complete("q").model] == ["m1", "m1"]
    assert len(models[0].session.calls) == 1


def test_json_is_asked_for_only_when_wanted():
    model, session, _ = gemini([Response(body=OK), Response(body=OK)])
    model.complete("q", 0.3, as_json=True)
    model.complete("q", 0.3)
    first, second = (call[2]["json"]["generationConfig"] for call in session.calls)
    assert first == {"temperature": 0.3, "responseMimeType": "application/json"} and second == {"temperature": 0.3}


@pytest.mark.parametrize("answer", [Response(text="<html>"), Response(body={}), Response(body={"candidates": []})])
def test_an_unreadable_answer_is_an_error_the_pool_can_handle(answer):
    model, _, _ = gemini([answer])
    with pytest.raises(LlmError):
        model.complete("q")


def test_errors_never_repeat_what_the_server_said():
    group, _ = pool([Response(400, text="PRIVATE-DETAIL")], [Response(503, text="PRIVATE-DETAIL")] * 2)
    with pytest.raises(LlmError) as error:
        group.complete("PRIVATE-PROMPT")
    assert "PRIVATE" not in str(error.value) and "HTTP 400" in str(error.value)


def test_the_pool_tries_the_next_model_when_one_stays_overloaded():
    overloaded = Response(503, text="high demand")
    group, _ = pool([overloaded] * 4, [Response(body=OK)])
    assert group.complete("q", 0.3).model == "m1"


def test_an_overloaded_model_goes_to_the_back_for_a_while():
    busy = [Response(503, text="high demand")] * 2
    group, models = pool([*busy, Response(body=OK)], [Response(body=OK), Response(body=OK)])
    now = [0.0]
    for model in models:
        model.clock = lambda: now[0]
    assert [group.complete("q").model, group.complete("q").model] == ["m1", "m1"]
    assert len(models[0].session.calls) == 2  # not asked again for the second call
    now[0] = llm.REST + 1
    assert group.complete("q").model == "m0"


def test_a_resting_model_is_still_asked_when_no_other_is_left():
    group, _ = pool(
        [Response(503, text="busy"), Response(503, text="busy"), Response(body=OK)], [Response(429, text="PerDay")]
    )
    with pytest.raises(QuotaExhausted):
        group.complete("q")
    assert group.complete("q").model == "m0"


def test_a_pool_with_nothing_left_raises_so_the_question_can_wait_or_fall_back():
    spent = Response(429, text="PerDay")
    group, _ = pool([spent], [spent])
    with pytest.raises(QuotaExhausted):
        group.complete("q", 0.3)


def test_a_client_error_is_not_retried():
    model, session, sleeps = gemini([Response(400, text="bad")])
    with pytest.raises(LlmError) as error:
        model.complete("q", 0.3)
    assert error.value.status == 400 and sleeps == [] and len(session.calls) == 1


def test_the_report_says_what_a_run_took_from_each_quota():
    spent = Response(429, text='{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}')
    fast = Response(429, text='{"error": {"details": [{"retryDelay": "1s"}]}}')
    first, _, _ = gemini([Response(body=OK), fast, Response(body=OK), spent])
    second, _, _ = gemini([Response(body=OK)] * 2)
    second.name = "lite"
    models = GeminiPool([first, second])
    assert models.report() == []
    for _ in range(4):
        models.complete("q")
    (line,) = models.report()
    assert "flash answered 2 of 4 requests (2 x HTTP 429, no daily quota left)" in line
    assert "lite answered 2 of 2 requests." in line and "key" not in line
    slow, _, _ = gemini([requests.Timeout("x"), Response(503, text="overloaded")])
    with pytest.raises(LlmError):
        slow.complete("q")
    assert slow.usage() == "flash answered 0 of 2 requests (1 x Timeout, 1 x HTTP 503)"


def test_in_the_exam_a_model_keeps_its_job_and_waits_for_better_times():
    from forecast_bot.llm import Reply, Steady

    class Busy:
        name, unusable, resting = "one", "", True

        def __init__(self, failures):
            self.left = failures

        def complete(self, prompt, temperature=0.5, as_json=False):
            self.left -= 1
            if self.left >= 0:
                raise LlmError("one: HTTP 503", 503)
            return Reply("yes", "one")

    waits = []
    assert Steady(Busy(3), waits.append).complete("x").model == "one" and waits == [60.0] * 3
    with pytest.raises(QuotaExhausted):
        Steady(Busy(99), waits.append).complete("x")
    assert len(waits) == 3 + Steady.TURNS - 1
    spent = Busy(99)
    spent.unusable = "no daily quota left"
    with pytest.raises(QuotaExhausted):
        Steady(spent, lambda seconds: 1 / 0).complete("x")
