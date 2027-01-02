import json
import shutil
import subprocess
from datetime import timedelta

import pytest

from forecast_bot import notes
from forecast_bot.facts import Fact
from forecast_bot.loop import Member, Study
from forecast_bot.pipeline import Forecast
from forecast_bot.research import NAMED, PAGE, RESULT, SERIES, Source

from .fakes import NOW, question

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs OpenSSL")


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    """A key and its certificate, made for these tests."""
    box = tmp_path_factory.mktemp("keys")
    key, certificate = box / "k.key", box / "k.crt"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", certificate,
         "-days", "2", "-subj", "/CN=test"], check=True, capture_output=True,
    )  # fmt: skip
    return key, certificate


def forecast(**changes):
    q = question(**changes)
    study = Study(
        "25%",
        [Source(PAGE, "Radar", "https://a.org/", "2026-12-01", "x" * 9000)],
        looked_up=["rain totals"],
        checks={"time": "One day old."},
        yes_means="It rains.",
        sums="From 3 to 4 is a move of +33%.",
    )
    return Forecast(q, 0.4, {}, "", [Member("flash", "Because plain-key.", 0.4)], "25%", "Claude used", study)


def test_notes_open_with_the_key_and_with_nothing_else(tmp_path, keys):
    key, certificate = keys
    row = notes.note(question(), forecast(), ("plain-key",))
    assert row["members"][0]["said"] == "Because [removed]." and len(row["sources"][0]["text"]) == notes.SOURCE_CHARS
    path = tmp_path / "x.sealed"
    notes.seal([row, row], path, certificate)
    assert b"Radar" not in path.read_bytes() and list(tmp_path.iterdir()) == [path]
    assert notes.unseal(path, key, certificate) == [row, row]
    with pytest.raises(notes.SealError):
        notes.unseal(path, tmp_path / "missing.key", certificate)


@pytest.mark.parametrize("kind", [SERIES, NAMED, PAGE, RESULT])
def test_content_of_fred_is_never_stored(kind):
    """Its terms forbid it, and these notes stay for 90 days and longer."""
    told, page = forecast(), "https://fred.stlouisfed.org/series/SOFR"
    told.study.sources.append(Source(kind, "FRED series SOFR", page, "2026-12-04", "Newest first: 2026-12-03 3.97"))
    told.study.facts = [Fact("SOFR is 3.97%.", "2026-12-03 3.97", "2026-12-04", page), Fact("It rains.")]
    row = notes.note(question(), told)
    assert "3.97" not in json.dumps(row) and row["sources"][1]["title"] == "FRED series SOFR"
    assert row["sources"][0]["text"] and "It rains." in row["facts"][1]


def test_without_a_certificate_nothing_is_written(tmp_path):
    with pytest.raises(notes.SealError):
        notes.seal([{"a": 1}], tmp_path / "x.sealed", tmp_path / "missing.crt")
    assert not (tmp_path / "x.sealed").exists() or (tmp_path / "x.sealed").stat().st_size == 0


def test_the_certificate_in_the_package_works_and_its_key_is_not_here(tmp_path):
    notes.seal([{"a": 1}], tmp_path / "x.sealed")
    assert (tmp_path / "x.sealed").stat().st_size > 100
    search = ["git", "grep", "-lE", "BEGIN[ A-Z]* PRIVATE KEY"]
    listed = subprocess.run(search, cwd=notes.CERTIFICATE.parent.parent, capture_output=True, text=True)
    assert set(listed.stdout.split()) <= {"tests/test_logs.py", "tests/test_leaks.py"}


def test_notes_about_open_questions_stay_hidden():
    done, live = question(), question(close_time=NOW + timedelta(hours=1))
    rows = [notes.note(done, forecast()), notes.note(live, forecast())]
    rows.append({**rows[0], "closed": None})
    assert notes.closed_only(rows, NOW + timedelta(hours=4)) == rows[:2]
    assert notes.closed_only(rows, NOW) == []
    assert notes.closed_only(rows[1:], NOW + timedelta(minutes=30)) == []


def test_every_kind_of_forecast_can_be_read_by_a_person():
    assert notes.compact(question(), 0.12345) == 0.1235 and notes.compact(question(), None) is None
    assert notes.compact(question("multiple_choice"), {"Red": 0.5, "Green": 0.25, "Blue": 0.25})["Red"] == 0.5
    shown = notes.compact(question("numeric"), [0.05 + 0.9 * i / 200 for i in range(201)])
    assert list(shown) == ["5%", "25%", "50%", "75%", "95%"] and shown["50%"] == "50"
    text = notes.show(notes.note(question(), forecast()))
    assert "THE BOT SAID: 0.4" in text and "- rain totals" in text and "Because plain-key." in text
    assert "ITS FOUR CHECKS\n- time: One day old." in text and "WORKED OUT BY CODE\nFrom 3 to 4" in text


def test_the_meter_is_kept_with_the_notes_and_shown_only_to_the_owner(tmp_path, keys, capsys):
    key, certificate = keys
    reading = type("Reading", (), {"week": 0.21, "session": None})
    claude = type("Claude", (), {"guard": type("Guard", (), {"last_reading": reading})})
    rows = [notes.about_run(["Web pages: 5 read directly."], claude, NOW), notes.note(question(), forecast())]
    path = tmp_path / "x.sealed"
    notes.seal(rows, path, certificate)
    opened = notes.unseal(path, key, certificate)
    assert notes.runs(opened) == [{"at": NOW.isoformat(), "report": ["Web pages: 5 read directly."],
                                   "meter": {"week": 0.21, "five_hours": None}}]  # fmt: skip
    assert notes.closed_only(opened, NOW + timedelta(days=1)) == [rows[1]]
    assert notes.about_run([], None, NOW)["run"]["meter"] == {}


def test_notes_hold_all_that_points_need_once_the_answer_is_known(tmp_path, keys):
    asked = question("numeric", crowd=tuple(n / 200 for n in range(201)))
    curve = [n / 200 for n in range(201)]
    made = Forecast(asked, curve, {}, "", [Member("flash", "x", curve)])
    path = tmp_path / "x.sealed"
    notes.seal([notes.note(asked, made)], path, keys[1])
    kept = notes.unseal(path, *keys)[0]["exact"]
    assert kept["answer"] == kept["members"][0] == curve and kept["crowd"] == curve
    again = question("numeric", **{name: value for name, value in kept["question"].items() if name != "type"})
    assert (again.lower, again.upper, again.cdf_size, again.open_upper) == (0.0, 100.0, 201, True)
