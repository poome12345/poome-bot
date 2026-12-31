from forecast_bot.questions import DISCRETE, parse_post, parse_time

from .fakes import binary_raw, post, question

SITE = "https://www.metaculus.com"


def test_plain_binary_post():
    raw = binary_raw(my_forecasts={"latest": {"forecast_values": [0.4, 0.6]}})
    (question,) = parse_post(post(7, raw), SITE, "minibench")
    assert question.post_id == 7 and question.question_id == 10
    assert question.url == "https://www.metaculus.com/questions/7/"
    assert question.already_forecast is True
    assert question.tournament == "minibench"
    assert question.close_time.isoformat() == "2026-12-06T15:00:00+00:00"
    assert "Resolution criteria:" in question.text


def test_group_unpacks_each_subquestion_with_shared_text():
    group = {
        "description": "Shared background.",
        "resolution_criteria": "Shared criteria.",
        "questions": [binary_raw(1, label="A", description=""), binary_raw(2, label="B", description="")],
    }
    questions = parse_post({"id": 3, "title": "Which one?", "group_of_questions": group}, SITE)
    assert [q.title for q in questions] == ["Which one? (A)", "Which one? (B)"]
    assert questions[0].description == "Shared background."


def test_a_discrete_question_keeps_its_grid_and_shows_the_bounds_its_writer_set():
    scaling = {"range_min": -0.5, "range_max": 9.5, "nominal_min": 0, "nominal_max": 9, "inbound_outcome_count": 10}
    (question,) = parse_post(post(question=binary_raw(type="discrete", scaling=scaling)), SITE)
    assert question.type == DISCRETE and question.cdf_size == 11
    assert "Range: 0 to 9." in question.text


def test_a_time_without_a_zone_is_read_as_utc():
    assert parse_time("2027-01-11T10:00:00").utcoffset().total_seconds() == 0


def test_unsupported_types_are_skipped():
    assert parse_post(post(question=binary_raw(type="conditional")), SITE) == []
    assert parse_post({"id": 5, "title": "Notebook"}, SITE) == []


def test_continuous_range_text_names_open_bounds():
    raw = binary_raw(
        type="numeric",
        unit="GW",
        scaling={
            "range_min": 0,
            "range_max": 50,
            "zero_point": None,
            "open_lower_bound": False,
            "open_upper_bound": True,
            "inbound_outcome_count": 200,
        },
    )
    (question,) = parse_post(post(question=raw), SITE)
    assert question.cdf_size == 201
    assert "cannot fall below 0 and can fall above 50" in question.text


def test_a_range_is_shown_in_plain_digits_because_models_copy_how_it_is_written():
    big = question("numeric", lower=150e6, upper=800e6, unit="$")
    assert "Range: 150,000,000 to 800,000,000 $." in big.text
    assert "Range: 1,234,567 to 2,500,000,000,000 " in question("numeric", lower=1234567, upper=2.5e12).text
    assert "Range: -0.5 to 0.00002 " in question("numeric", lower=-0.5, upper=0.00002).text
    assert question("numeric").format_value(188.23456789) == "188.235"


def test_the_day_the_answer_is_due_is_read_from_the_question_or_its_post():
    due = "2026-12-17T22:00:00Z"
    (own,) = parse_post(post(question=binary_raw(scheduled_resolve_time=due)), SITE)
    (shared,) = parse_post(post(question=binary_raw(), scheduled_resolve_time=due), SITE)
    (unknown,) = parse_post(post(question=binary_raw()), SITE)
    assert own.resolve_time == shared.resolve_time == parse_time(due) and unknown.resolve_time is None
