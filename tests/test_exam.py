import json
from datetime import date

import pytest

from forecast_bot import cli, exam, harness, notes, numeric, polymarket, replay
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

    def write(study, closed, read=None):
        path.write_text(json.dumps({STUDY: study, CLOSED: closed, "read": read or {}}))
        return path

    monkeypatch.setattr(exam, "PAPER", path)
    for function in (exam.paper, exam.is_closed, exam.known, exam.mark_read, exam.questions):
        monkeypatch.setattr(function, "__defaults__", (*function.__defaults__[:-1], path))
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
    # Every later day would show questions of the closed half, not only the days that are in it.
    assert [exam.is_closed(date(2026, 12, day)) for day in (1, 8, 9, 15, 20)] == [False, False, True, True, True]


def test_what_was_read_is_never_used_to_judge_a_later_version(paper):
    events = [event(i, market(10 * i)) for i in range(1, 6)]
    path = paper({"2026-12-08": [10, 20, 30, 40, 50]}, {"2026-12-15": [60]}, {"3": [10]})

    def asked(version):
        return {q.question_id for q in exam.questions(shop(events), STUDY, version)}

    assert asked(2) == {10, 20, 30, 40, 50} and asked(3) == {20, 30, 40, 50}
    assert exam.mark_read([10, 20, 60, 999], 4) == 1  # one was known, one is closed, one is in no exam
    assert json.loads(path.read_text())["read"] == {"3": [10], "4": [20]}
    assert asked(3) == {20, 30, 40, 50} and asked(4) == {30, 40, 50} and exam.mark_read([20], 5) == 0


def test_an_event_is_never_asked_twice_in_the_exam():
    events = [event(i, market(10 * i), market(10 * i + 1)) for i in range(1, 9)]
    asked = [question(question_id=30), question(question_id=41)]  # one of the two markets of an event is enough
    drawn = exam.draw(service(events), [DAY], asked)
    assert list(drawn) == ["2026-12-08"] and {n // 10 for n in drawn["2026-12-08"]} == {1, 2, 5, 6, 7, 8}


@pytest.fixture
def class_room(paper, monkeypatch, tmp_path, keys):  # noqa: F811
    """A whole exam run with stand-ins: 30 questions in each half, and three versions on the list."""
    from .test_replay import bot

    _, certificate = keys
    monkeypatch.setattr(notes.seal, "__defaults__", (certificate,))
    monkeypatch.setattr(notes.unseal, "__defaults__", (certificate,))
    paper({"2026-11-24": list(range(30))}, {"2026-12-15": list(range(100, 130))}, {"2": [0, 1, 2], "3": [3]})
    halves = {
        half: [
            question(question_id=n, resolution="yes", title=f"SECRET-{n}", crowd=(0.4, 0.6))
            for n in range(start, start + 30)
        ]
        for half, start in ((STUDY, 0), (CLOSED, 100))
    }
    listed = [{"version": n, "brain": f"{n}" * 12} | ({"against": 1} if n > 1 else {}) for n in (1, 2, 3)]
    monkeypatch.setattr(exam, "questions", lambda session, half, version: halves[half])
    monkeypatch.setenv("WORKERS", "1")  # the stand-ins answer in turn, so two runs are the same only one at a time
    monkeypatch.setattr(exam, "has_news", lambda session: True)
    monkeypatch.setattr(harness, "versions", lambda: listed)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "small-one")
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "small-two")

    def run(version, half, *answers, **settings):
        monkeypatch.setattr(harness, "fingerprint", lambda: f"{version}" * 12)
        made = bot(*answers)[0] if answers else bot()[0]
        monkeypatch.setattr(cli, "build_forecaster", lambda *a, **kw: settings.update(kw) or made)
        out = tmp_path / f"{version}-{half}.sealed"
        assert (
            cli.main(["replay", "--rounds", half, "--count", "300", "--cache", str(tmp_path), "--notes", str(out)]) == 0
        )
        receipt = out.with_suffix(".receipt")
        return out, receipt.read_text().strip() if receipt.exists() else "", settings

    return run


def test_a_run_compares_itself_and_signs_its_notes(class_room, keys, capfd):  # noqa: F811
    _, first, settings = class_room(1, STUDY)
    assert first == "study-small-111111111111-first" and settings["steady"] is True
    out, second, _ = class_room(2, STUDY)
    assert second == "study-small-222222222222-unclear"  # it said exactly the same as version 1
    said = notes.unseal(out, keys[0])[0]["run"]["report"]
    assert any("on 27 questions" in line for line in said)  # three had been read before version 2 was built
    log = capfd.readouterr().err
    assert "version 2, study half, small team: the verdict is unclear" in log and "before," not in log


def test_the_closed_half_keeps_totals_and_nothing_else(class_room, keys, capfd):  # noqa: F811
    out, receipt, _ = class_room(3, CLOSED)
    assert receipt == "closed-small-333333333333-unclear"  # version 1 has not taken this half yet
    (row,) = [row for row in notes.unseal(out, keys[0]) if "run" not in row]
    assert row["blind"] is True and row["questions"] == 30 and row["points"][0] == 30
    assert "SECRET" not in json.dumps(notes.unseal(out, keys[0]))
    assert cli.main(["notes", str(out), "--key", str(keys[0])]) == 0
    shown = "".join(capfd.readouterr())
    assert "Only totals are kept" in shown and "the market: +18.2 points a question over 30" in shown
    assert "SECRET" not in shown and cli.main(["compare", str(out), str(out), "--key", str(keys[0])]) == 1


def test_a_part_of_a_half_or_an_unknown_version_gets_no_verdict(class_room, tmp_path, monkeypatch, capfd):
    halves = {STUDY: {"2026-11-24": list(range(90))}, CLOSED: {}, "read": {}}
    monkeypatch.setattr(exam, "paper", lambda path=None: halves)
    assert class_room(2, STUDY)[1] == "" and "too few of the questions" in capfd.readouterr().err
    assert class_room(9, STUDY)[1] == "" and "no version on the list" in capfd.readouterr().err
    assert not (tmp_path / "points.jsonl").exists()
    assert cli.main(["replay", "--rounds", "closed,study", "--notes", str(tmp_path / "x.sealed")]) == 2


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


def rows(points, expected=None):
    return [
        {"question": n, "points": value, "expected": None if expected is None else expected[n]}
        for n, value in enumerate(points)
    ]


def test_a_gain_counts_only_if_it_is_more_than_luck_could_do():
    old = [(-1) ** n * 20.0 for n in range(40)]
    steady, wild = (
        [value + 10 + n % 3 for n, value in enumerate(old)],
        [value + 500 * (n == 7) for n, value in enumerate(old)],
    )
    assert exam.judge(rows(old), rows(steady))[0] == "better" and exam.judge(rows(steady), rows(old))[0] == "worse"
    verdict, said = exam.judge(rows(old), rows(wild))
    assert verdict == "unclear" and "The gain is +12.5, and up to 25.0 could be luck." in said[0]
    assert exam.judge(rows(old[:19]), rows(steady[:19])) == ("unclear", ["Too few questions in both to say anything."])


def test_the_calmer_yardstick_can_show_a_small_gain_but_never_hides_a_loss():
    lucky, calm = [(-1) ** n * 60.0 for n in range(40)], [float(n % 5) for n in range(40)]
    up = [value + 3 + n % 2 for n, value in enumerate(calm)]
    noisy = [value + (-1) ** (n // 2) * 50 for n, value in enumerate(lucky)]
    assert exam.judge(rows(lucky, calm), rows(noisy, up))[0] == "better"
    lost = [value - 30 - n % 3 for n, value in enumerate(lucky)]
    assert exam.judge(rows(lucky, calm), rows(lost, up))[0] == "worse"


def test_the_points_to_expect_are_best_at_the_price_of_the_market():
    asked = question()
    assert replay.expected(asked, 0.5, 0.2) == 0
    assert max(range(1, 100), key=lambda share: replay.expected(asked, share / 100, 0.2)) == 20
    asked, market = question("multiple_choice"), {"Red": 0.6, "Green": 0.3, "Blue": 0.1}
    even, swapped = dict.fromkeys(market, 1 / 3), {"Red": 0.1, "Green": 0.3, "Blue": 0.6}
    assert replay.expected(asked, even, market) == pytest.approx(0)
    assert replay.expected(asked, market, market) > 0 > replay.expected(asked, swapped, market)
    asked = question("numeric")
    near, off = (numeric.from_percentiles({0.1: m - 9, 0.5: m, 0.9: m + 9}, asked) for m in (50, 70))
    assert replay.expected(asked, near, near) > replay.expected(asked, off, near)


@pytest.mark.parametrize(("kind", "value", "resolution"), [
    ("binary", 0.8, "no"),
    ("multiple_choice", {"Red": 0.5, "Green": 0.3, "Blue": 0.2}, "Green"),
])  # fmt: skip
def test_the_points_to_expect_are_the_points_if_the_answer_is_certain(kind, value, resolution):
    asked = question(kind, resolution=resolution)
    sure = 0.0 if kind == "binary" else {option: float(option == resolution) for option in value}
    assert replay.expected(asked, value, sure) == pytest.approx(replay.points(asked, value))


def test_the_trials_of_an_upgrade_are_judged_together_and_no_question_gets_a_second_try(tmp_path):
    path = tmp_path / "trials.jsonl"

    def pairs(numbers, gain):
        old = {"points": None, "expected": -10.0}
        return [{"question": n, "old": old, "new": old | {"expected": gain + n % 3 - 10.0}} for n in numbers]

    count, verdict, _ = exam.pooled(path, 9, pairs(range(30), 4))
    assert (count, verdict) == (30, "unclear")  # without a single outcome nothing is certain
    with_points = [pair | {side: pair[side] | {"points": float(pair["question"] % 7)} for side in ("old", "new")}
                   for pair in pairs(range(30, 60), 4)]  # fmt: skip
    count, verdict, said = exam.pooled(path, 9, with_points)
    assert (count, verdict) == (60, "better") and "on 60 questions" in said[1]
    assert exam.pooled(path, 9, pairs(range(60), -500))[:2] == (60, "better")
    assert exam.pooled(path, 10, pairs(range(5), 4))[:2] == (5, "unclear")  # another upgrade starts from nothing


def test_a_run_without_news_does_not_start():
    good, refused = Response(text="<rss><item></item></rss>"), Response(503, text="")
    assert exam.has_news(Session(lambda *a: good)) and not exam.has_news(Session(lambda *a: refused))
    assert not exam.has_news(Session(lambda *a: Response(text="<html>Before you continue</html>")))
