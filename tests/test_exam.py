import json
from datetime import date

import pytest

from forecast_bot import cli, exam, notes, polymarket, replay
from forecast_bot.exam import CLOSED, STUDY

from .fakes import Response, Session, question
from .test_notes import keys  # noqa: F401
from .test_polymarket import DAY, MOMENT, event, market, service


def shop(events):
    """The service, which also knows single questions by their number."""
    listed = service(events)
    single = {m["id"]: m | {"slug": e["slug"]} for e in events for m in e["markets"]}  # it does not name the event

    def answer(method, url, kw):
        if url.startswith(f"{polymarket.MARKETS}/"):
            number = url.rpartition("/")[2]
            return Response(body=single[number]) if number in single else Response(404, body={})
        return listed.answer(method, url, kw)

    return Session(answer)


@pytest.fixture
def paper(tmp_path, monkeypatch):
    path = tmp_path / "exam.json"

    def write(study, closed):
        path.write_text(json.dumps({STUDY: study, CLOSED: closed}))
        return path

    monkeypatch.setattr(exam, "PAPER", path)
    for function in (exam.paper, exam.is_closed, exam.questions):
        monkeypatch.setattr(function, "__defaults__", (path,))
    return write


def test_a_question_comes_back_by_its_number_as_it_stood_on_that_day():
    events = [event(1, market(11, outcomePrices='["1", "0"]'))]
    (drawn,) = polymarket.round_questions(service(events), DAY, 5)
    assert polymarket.by_number(shop(events), "11", DAY) == drawn and drawn.open_time == MOMENT
    assert polymarket.by_number(shop(events), "12", DAY) is None
    assert polymarket.by_number(shop([event(1, market(11, closedTime=None))]), "11", DAY) is None


def test_the_exam_is_always_the_same_and_says_what_is_missing(paper, caplog):
    events = [event(i, market(10 * i)) for i in range(1, 9)]
    paper({"2026-12-08": [10, 20, 30, 40, 50, 990]}, {"2026-12-15": []})
    first = exam.questions(shop(events), STUDY)
    assert [q.question_id for q in first] == [q.question_id for q in exam.questions(shop(events[::-1]), STUDY)]
    assert {q.question_id for q in first} == {10, 20, 30, 40, 50} and "1 of the 6 questions" in caplog.text
    assert exam.is_closed(date(2026, 12, 15)) and not exam.is_closed(DAY)


def test_an_event_is_never_asked_twice_in_the_exam():
    events = [event(i, market(10 * i), market(10 * i + 1)) for i in range(1, 9)]
    asked = [question(question_id=30), question(question_id=41)]  # one of the two markets of an event is enough
    drawn = exam.draw(service(events), [DAY], asked)
    assert list(drawn) == ["2026-12-08"] and {n // 10 for n in drawn["2026-12-08"]} == {1, 2, 5, 6, 7, 8}


def test_the_closed_half_keeps_points_and_nothing_else(paper, monkeypatch, tmp_path, capfd, keys):  # noqa: F811
    from .test_replay import bot

    key, certificate = keys
    monkeypatch.setattr(notes.seal, "__defaults__", (certificate,))
    monkeypatch.setattr(notes.unseal, "__defaults__", (certificate,))
    paper({"2026-12-08": [10]}, {"2026-12-15": [20, 30]})
    asked = [question(question_id=n, resolution="yes", title=f"SECRET-{n}", crowd=(0.4, 0.6)) for n in (20, 30)]
    monkeypatch.setattr(exam, "questions", lambda session, half: asked if half == CLOSED else [])
    monkeypatch.setattr(cli, "build_forecaster", lambda settings, claude=None, cache_dir=None: bot()[0])
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    out = tmp_path / "scores.sealed"
    assert cli.main(["replay", "--rounds", "closed", "--notes", str(out)]) == 0
    rows = [row for row in notes.unseal(out, key) if "run" not in row]
    assert len(rows) == 2 and all(set(row) == {"question", "blind", *exam.KEPT} for row in rows)
    assert "SECRET" not in json.dumps(rows) and not {20, 30} & {row["question"] for row in rows}
    assert cli.main(["notes", str(out), "--key", str(key)]) == 0
    shown = "".join(capfd.readouterr())
    assert "only the totals can be read" in shown and "The bot: +" in shown and "SECRET" not in shown
    assert cli.main(["compare", str(out), str(out), "--key", str(key)]) == 0
    said = capfd.readouterr().out
    assert "2 questions in both" in said and "Difference +0.0, give or take 0.0: unclear." in said
    assert cli.main(["replay", "--rounds", "closed,study", "--notes", str(out)]) == 2


def test_code_names_match_between_runs_and_need_the_secret():
    mine = [{"question": n, "points": float(n), "title": "x"} for n in (3, 1, 2)]
    first, again = exam.blind(mine, "key"), exam.blind(mine[::-1], "key")
    assert first == again and first == sorted(first, key=lambda row: row["question"])
    assert not {row["question"] for row in first} & {row["question"] for row in exam.blind(mine, "other")}


def test_a_closed_day_can_not_be_opened_by_its_name(paper, monkeypatch, capfd):
    paper({}, {"2026-12-15": []})
    monkeypatch.setattr(polymarket, "round_questions", lambda *args, **kw: 1 / 0)
    assert cli.main(["replay", "--rounds", "polymarket-2026-12-15", "--list"]) == 1
    assert "belongs to the closed half" in capfd.readouterr().err


def test_a_draw_prints_numbers_and_no_title(paper, monkeypatch, capfd):
    paper({"2026-12-08": [40]}, {"2026-12-15": []})
    # The fourth is in the exam already, and the fifth was hardly traded.
    events = [event(i, market(10 * i, volumeNum=2_500 if i < 5 else 900)) for i in range(1, 6)]
    monkeypatch.setattr("requests.Session", lambda: shop(events))
    assert cli.main(["draw", "--half", "study", "--days", "2026-12-08"]) == 0
    said = capfd.readouterr().err
    assert 'DRAWN study {"2026-12-08": [10, 20, 30]}' in said and "happen by" not in said
    assert cli.main(["draw", "--half", "study", "--days", "2026-10-08"]) == 1


def rows(*values, name="points"):
    return [{"question": n, name: value} for n, value in enumerate(values)]


def test_a_difference_counts_only_if_it_is_over_twice_its_luck():
    old = rows(0, 10, -20, 30, 5, 5)
    assert replay.compare(old, rows(20, 31, 1, 49, 26, 24))["verdict"] == "better"
    assert replay.compare(old, rows(-20, -11, -41, 9, -16, -14))["verdict"] == "worse"
    lucky = replay.compare(old, rows(200, 10, -20, 30, 5, 5))
    assert lucky["verdict"] == "unclear" and lucky["gain"] == pytest.approx(200 / 6)
    assert replay.compare(old, rows(1, name="free_points")) == {"questions": 0, "verdict": "unclear"}
