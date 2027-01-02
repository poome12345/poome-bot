import json
import shutil
import subprocess
from datetime import date

import pytest

from forecast_bot import cli, harness
from forecast_bot.harness import DROPPED, KEPT, PLANNED, REPAIR, TESTING, UPGRADE

BRAIN = "0123456789ab"
PAGE = "Score: 1\nTesting now: x\nNext: y\nWaiting for you: z"


def line(version, status=TESTING, against=1, **changes):
    fields = {"version": version, "brain": BRAIN, "change": "one thing", "why": "a miss", "status": status, "runs": {}}
    return fields | ({"against": against} if version > 1 else {}) | changes


def test_the_project_keeps_its_own_rules():
    assert harness.problems() == []


@pytest.fixture
def project(tmp_path):
    """A small copy of the project whose files a test may break."""
    (tmp_path / "forecast_bot").mkdir()
    for name in harness.BRAIN:
        shutil.copy(harness.ROOT / "forecast_bot" / f"{name}.py", tmp_path / "forecast_bot")
    (tmp_path / "harness").mkdir()
    (tmp_path / "CLAUDE.md").write_text("Rules.")
    (tmp_path / "harness" / "exam.json").write_text('{"study": {"2026-11-24": [1, 2]}, "closed": {"2026-12-15": [3]}}')
    shutil.copy(harness.ROOT / "harness" / "team.json", tmp_path / "harness")

    def write(*lines):
        text = "".join(json.dumps(entry) + "\n" for entry in lines)
        (tmp_path / "harness" / "versions.jsonl").write_text(text)
        return tmp_path

    write(line(1, KEPT, brain=harness.fingerprint(tmp_path)))
    return tmp_path, write


def test_a_word_in_a_prompt_changes_the_brain_but_a_comment_does_not(project):
    root, _ = project
    before, prompts = harness.fingerprint(root), root / "forecast_bot" / "prompts.py"
    prompts.write_text("# a remark\n" + prompts.read_text().replace('"""Prompt text.', '"""The prompts.'))
    assert harness.fingerprint(root) == before and harness.problems(root) == []
    prompts.write_text(prompts.read_text().replace("careful calibration wins", "calibration wins"))
    assert harness.fingerprint(root) != before
    (broken,) = harness.problems(root)
    assert "thinks differently than version 1" in broken and harness.fingerprint(root) in broken


@pytest.mark.parametrize(
    ("lines", "said"),
    [
        ([line(1, KEPT), line(3)], "must count 1, 2, 3"),
        ([line(1, KEPT), line(2, change="")], '"change" takes 1 to 160 characters'),
        ([line(1, KEPT), line(2, why="x" * 161)], '"why" takes 1 to 160 characters'),
        ([line(1, KEPT), line(2, "maybe")], "status or brain is missing"),
        ([line(1, KEPT), line(2), line(3)], "version 2 is still being tested, so only a repair or an upgrade may"),
        ([line(1, KEPT), line(2, DROPPED), line(3, against=2)], "version 3 has to beat version 1"),
        ([line(1, KEPT), line(2, runs={"study-huge": 5})], "unknown runs study-huge"),
    ],
)
def test_the_list_of_versions_keeps_the_order_of_things(lines, said):
    assert any(said in broken for broken in harness._ledger(lines, harness.ROOT))


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda models: models.pop("gemini-3.8-flash"), "gemini-3.8-flash works in the bot, but"),
        (lambda models: models["claude-opus-5-6"].update(jobs=[], decide="2030-01-01"), "claude-opus-5-6 works in the"),
        (lambda models: models.update(x={"jobs": ["reads"], "note": "new"}), "x has a job in harness/team.json, but"),
        (
            lambda models: models.update(x={"jobs": [], "note": "new", "decide": "2027-01-01"}),
            "the day to decide about",
        ),
        (lambda models: models.update(x={"jobs": [], "note": "new"}), "the day to decide about"),
        (lambda models: models.update(x={"jobs": [], "note": "", "decide": "2030-01-01"}), "x: a note is missing"),
        (lambda models: models["gemini-3.8-flash"].update(jobs=["cooks"]), "a job is neither reads nor judges"),
        (
            lambda models: [one.update(jobs=["reads"]) for one in models.values() if "free," in one["note"]],
            "two models",
        ),
    ],
)
def test_no_model_is_forgotten(project, change, said):
    """Gemini Helium was free for two weeks, the owner had asked for it, and nobody had given it a job."""
    root, _ = project
    path = root / "harness" / "team.json"
    paper = json.loads(path.read_text())
    assert harness._team(root, date(2027, 1, 2)) == []
    change(paper["models"])
    path.write_text(json.dumps(paper))
    assert any(said in broken for broken in harness._team(root, date(2027, 1, 2)))


def test_the_list_of_models_is_looked_through_every_month(project):
    root, _ = project
    (late,) = [broken for broken in harness._team(root, date(2027, 2, 20)) if "look" in broken]
    assert "since 2027-01-02" in late
    assert any(words.startswith("Judges: claude-opus-5-6, gemini-3.8-flash") for words in harness.state(root))


def test_a_version_is_kept_only_after_the_whole_exam_and_a_check():
    first = line(1, KEPT, runs={"study-small": 1, "closed-small": 2})
    proof = {"study-small": 3, "closed-small": 4, "study-real": 5}
    good = line(2, KEPT, runs=proof, grounds="score", supervisor=f"go {BRAIN}")
    assert harness._ledger([first, good, line(3, against=2)], harness.ROOT) == []
    for change, said in (
        ({"runs": {"study-small": 3, "study-real": 5}}, "without a comparison on the closed half"),
        ({"runs": {"study-small": 3, "closed-small": 4}}, "only the small models took the exam"),
        ({"grounds": "a feeling"}, "on what grounds"),
        ({"grounds": "evidence"}, "evidence needs a source"),
        ({"supervisor": f"stop {BRAIN}"}, "without a go from the supervisor"),
        ({"supervisor": f"go {'c' * 12}"}, "without a go from the supervisor"),  # it saw another state of the bot
    ):
        (broken,) = harness._ledger([first, good | change], harness.ROOT)
        assert said in broken
    assert harness._ledger([first | {"runs": {}}, good], harness.ROOT) == [
        "version 2 was kept without a comparison on the closed half"
    ]


def test_a_repair_may_come_in_between_with_its_test_and_a_go(project):
    root, _ = project
    (root / "tests").mkdir()
    (root / "tests" / "test_x.py").write_text("def test_the_crash_is_gone():\n    pass\n")
    first, trial = line(1, KEPT), line(2)
    good = line(3, REPAIR, test="test_the_crash_is_gone", supervisor=f"go {BRAIN}")
    assert harness._ledger([first, trial, good], root) == []
    (missing,) = harness._ledger([first, trial, good | {"test": "test_nothing"}], root)
    assert "without the test that failed before it" in missing
    for said in ("", "go", f"go {'c' * 12}"):  # a go is for one state of the bot, and for nothing that came later
        (unseen,) = harness._ledger([first, trial, good | {"supervisor": said}], root)
        assert "without a go" in unseen


HOPE = {"expect": "3 points closer to the price", "look": "2027-01-14"}
DAY, AFTER = date(2027, 1, 7), date(2027, 1, 14)


def upgrade(version, status=PLANNED, against=1, **changes):
    """One line of an upgrade at each of its steps: written down, live, and kept or taken back."""
    live = {} if status == PLANNED else {"trial": 7, "supervisor": f"go {BRAIN}"}
    done = {"saw": "4 points closer"} if status in (KEPT, DROPPED) else {}
    return line(version, status, against, **HOPE, **live, **done) | changes


def test_an_upgrade_goes_from_a_plan_to_a_trial_to_the_live_bot_to_a_decision():
    """The owner's rule of January 2, 2027. It may overtake a version that waits for its exam."""
    before = [line(1, KEPT), line(2), line(3, REPAIR, test="test_the_project_keeps_its_own_rules")]
    before[2]["supervisor"] = f"go {BRAIN}"
    for status, today in ((PLANNED, DAY), (UPGRADE, DAY), (DROPPED, DAY), (KEPT, AFTER)):
        one = upgrade(4, status, against=3)  # it takes the place of the newest version, and not of the last kept one
        assert harness._ledger([*before, one], harness.ROOT) == [], status
        assert harness._upgrades([*before, one], today) == [], status
    repair = before[2] | {"version": 5}
    assert harness._ledger([*before, upgrade(4, KEPT, against=3), repair], harness.ROOT) == []
    (broken,) = harness._ledger([*before, upgrade(4)], harness.ROOT)
    assert "has to beat version 3, the one it takes the place of" in broken
    taken_back = [*before, upgrade(4, DROPPED, against=3), upgrade(5, against=3)]
    assert harness._ledger(taken_back, harness.ROOT) == harness._upgrades(taken_back, DAY) == []


@pytest.mark.parametrize(
    ("status", "change", "today", "said"),
    [
        (PLANNED, {"expect": ""}, DAY, '"expect" takes 1 to 160 characters'),
        (PLANNED, {"expect": "much better"}, DAY, "say with a number what it should do"),
        (PLANNED, {"look": "soon"}, DAY, "set the day on which we look"),
        (PLANNED, {}, date(2027, 1, 15), "the day to look at what it did is over"),
        (UPGRADE, {}, date(2027, 1, 15), "the day to look at what it did is over"),
        (UPGRADE, {"trial": None}, DAY, "went live without a trial"),
        (UPGRADE, {"supervisor": f"go {'c' * 12}"}, DAY, "went live without a go from the supervisor"),
        (KEPT, {}, DAY, "was kept before the day on which we look"),
        (KEPT, {"saw": ""}, AFTER, '"saw" takes 1 to 160 characters'),
        (DROPPED, {"saw": ""}, DAY, '"saw" takes 1 to 160 characters'),
    ],
)
def test_an_upgrade_skips_no_step(status, change, today, said):
    assert any(said in broken for broken in harness._upgrades([line(1, KEPT), upgrade(2, status, **change)], today))


def test_there_is_one_upgrade_at_a_time_and_a_live_one_has_a_brain():
    both = [line(1, KEPT), upgrade(2, UPGRADE), upgrade(3, against=2)]
    assert harness._upgrades(both, DAY) == ["versions 2 and 3 are both open: one upgrade at a time"]
    assert harness._upgrades([line(1, KEPT), line(2, PLANNED)], DAY) != []  # without a word on what it should do
    bare = upgrade(2, brain="")
    assert harness._ledger([line(1, KEPT), bare], harness.ROOT) == []
    (broken,) = harness._ledger([line(1, KEPT), bare | {"status": UPGRADE}], harness.ROOT)
    assert "status or brain is missing" in broken


def test_an_upgrade_goes_live_only_with_the_newest_verdict_over_its_trial(monkeypatch):
    won = {5: ("trial-2", "60", "better"), 7: ("trial-2", "90", "better"), 8: ("trial-3", "90", "worse")}
    found = [line(1, KEPT), upgrade(2, UPGRADE)]
    assert harness._tried(found, won) == []
    for changed, said in (
        ({7: ("trial-3", "90", "better")}, "run 7 is no trial of this version"),
        ({9: ("trial-2", "95", "unclear")}, "run 9 is a newer trial than run 7"),
        ({7: ("trial-2", "90", "unclear")}, "its trial says unclear on 90 questions"),
        ({7: ("trial-2", "49", "better")}, "its trial says better on 49 questions"),
    ):
        (broken,) = harness._tried(found, won | changed)
        assert said in broken
    lost = {7: ("trial-2", "90", "worse")}
    assert harness._tried([line(1, KEPT), upgrade(2, DROPPED)], lost) == []
    assert harness._tried([line(1, KEPT), upgrade(2)], lost) == []  # it is only planned
    monkeypatch.setenv("CI", "true")
    assert harness._tried(found, None) == ["the trials can't be checked without the notes branch"]


def test_a_plan_is_not_in_the_bot_yet_and_a_dropped_upgrade_is_out_of_it_again(project):
    root, write = project
    now = harness.fingerprint(root)
    for status in (PLANNED, DROPPED):
        write(line(1, KEPT, brain=now), upgrade(2, status, brain="d" * 12))
        assert harness._current(harness.versions(root), root) == []
    write(line(1, KEPT, brain=now), upgrade(2, UPGRADE, brain="d" * 12))
    assert "thinks differently than version 2" in harness._current(harness.versions(root), root)[0]


def test_what_an_upgrade_should_do_is_written_down_first_and_never_rewritten(project):
    root, write = project

    def commit(*lines):
        write(*lines)
        for words in (("add", "."), ("commit", "-qm", "x")):
            mail = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
            subprocess.run(["git", *mail, *words], cwd=root, check=True, capture_output=True)

    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    plan = {name: value for name, value in upgrade(2).items() if name != "brain"}
    commit(line(1, KEPT), plan)
    commit(line(1, KEPT), upgrade(2, UPGRADE))
    assert harness._unchanged(root) == []
    commit(line(1, KEPT), upgrade(2, UPGRADE, expect="1 point closer to the price"))
    assert harness._unchanged(root) == ["version 2: what it should do was rewritten later"]
    commit(line(1, KEPT), upgrade(2, UPGRADE), upgrade(3, UPGRADE, against=2))
    assert "version 3 was never planned" in harness._unchanged(root)[-1]


def test_the_state_shows_the_upgrade_and_the_quiet_days(project, monkeypatch):
    root, write = project
    write(line(1, KEPT, brain=harness.fingerprint(root)), upgrade(2))
    signed = {3: ("trial-2", "30", "unclear"), 7: ("trial-2", "60", "better")}
    monkeypatch.setattr(harness, "receipts", lambda root: signed)
    shown = harness.state(root, DAY)
    assert shown[1:5] == [
        "Upgrade on trial: version 2, one thing",
        "  it should: 3 points closer to the price",
        "  its trial so far: better on 60 questions; it takes better on 50 to go live",
        "  on 2027-01-14 we look at what it did, and it is kept or taken back",
    ]
    assert shown[5].startswith("Quiet from 2027-01-08 to 2027-01-13: build nothing")
    assert not any("Quiet" in words for words in harness.state(root, AFTER))
    monkeypatch.setattr(harness, "receipts", lambda root: None)
    assert "nothing yet on 0 questions" in harness.state(root, DAY)[3]


def test_a_run_is_believed_only_with_its_own_receipt(monkeypatch):
    first = line(1, KEPT, runs={"closed-small": 1})
    kept = line(2, KEPT, brain="b" * 12, runs={"closed-small": 2}, grounds="score")
    signed = {1: ("closed-small", BRAIN, "first"), 2: ("closed-small", "b" * 12, "better")}
    assert harness._signed([first, kept], signed) == []
    for run, receipt, said in (
        (2, ("study-small", "b" * 12, "better"), "run 2 is no closed-small run of this version"),
        (2, ("closed-small", BRAIN, "better"), "run 2 is no closed-small run of this version"),
        (2, ("closed-small", "b" * 12, "worse"), "says that it is worse"),
        (2, ("closed-small", "b" * 12, "unclear"), "on the closed half says unclear"),
    ):
        (broken,) = harness._signed([first, kept], signed | {run: receipt})
        assert said in broken
    unclear = signed | {2: ("closed-small", "b" * 12, "unclear")}
    assert harness._signed([first, kept | {"grounds": "evidence"}], unclear) == []  # it need not win, but not lose
    assert "run 2 is no" in harness._signed([first, kept], {1: signed[1]})[0]
    monkeypatch.setenv("CI", "true")
    assert harness._signed([first, kept], None) == ["the runs can't be checked without the notes branch"]
    monkeypatch.delenv("CI")
    assert harness._signed([first, kept], None) == []


def test_receipts_are_read_from_the_names_of_the_notes(project):
    root, write = project

    def git(*words):
        command = ["git", "-c", "user.name=x", "-c", "user.email=x@example.com", *words]
        subprocess.run(command, cwd=root, check=True, capture_output=True)

    assert harness.receipts(root) is None
    git("init", "-q", "-b", "notes")
    (root / "2027-01-02-closed-real-0123456789ab-better-77.sealed").write_text("x")
    (root / "2026-12-31-replay-53017377281.sealed").write_text("x")
    (root / "2027-01-05-trial-9-90-better-78.sealed").write_text("x")
    git("add", "."), git("commit", "-qm", "x"), git("update-ref", "refs/remotes/origin/notes", "HEAD")
    assert harness.receipts(root) == {77: ("closed-real", BRAIN, "better"), 78: ("trial-9", "90", "better")}
    # A new brain under the number of an old version shows up in the history of the list.
    assert harness._unchanged(root) == []
    write(line(1, KEPT, brain="c" * 12))
    git("add", "."), git("commit", "-qm", "y")
    assert harness._unchanged(root) == ["version 1 got another brain after it was written down"]


def test_the_exam_has_no_question_twice_and_wears_out(project):
    root, write = project
    (root / "harness" / "exam.json").write_text('{"study": {"2026-11-24": [1]}, "closed": {"2026-11-24": [1]}}')
    assert harness._exam(root, []) == ["a question is in the exam twice", "a day is in both halves of the exam"]
    used = [line(n, DROPPED, runs={"closed-small": n, "closed-real": n}) for n in range(1, 7)]
    assert harness.looks(used) == 12 and "worn out" in harness._exam(root, used)[-1]


def test_nothing_that_is_read_every_time_may_grow(project):
    root, _ = project
    (root / "CLAUDE.md").write_text("word " * (harness.RULE_WORDS + 1))
    assert "make a check of a rule" in harness.problems(root)[0]
    (root / "CLAUDE.md").write_text("Rules.")
    assert harness.problems(root, PAGE) == []
    assert harness.problems(root, PAGE.replace("Next", "Then")) == ["the page doesn't say: Next"]
    assert harness.problems(root, PAGE + " word" * 120) == ["the page has 131 words, and 120 is the most"]


def test_an_address_of_a_person_never_gets_into_the_repository(project):
    root, _ = project
    (root / "notes.md").write_text("Write to someone@" + "gmail.com, or see bot@example.com.")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    assert harness.problems(root) == []  # not in the repository yet
    subprocess.run(["git", "add", "notes.md"], cwd=root, check=True)
    assert harness.problems(root) == ["notes.md holds an e-mail address"]


def test_the_state_is_worked_out_and_the_command_fails_when_a_rule_is_broken(project, monkeypatch, capsys, tmp_path):
    root, write = project
    brain = harness.fingerprint(root)
    write(line(1, KEPT), line(2, DROPPED), line(3, brain=brain, runs={"study-small": 7}))
    models = {"a": {"jobs": ["reads"]}, "b": {"jobs": ["reads", "judges"]}, "c": {}}
    (root / "harness" / "team.json").write_text(json.dumps({"models": models}))
    assert harness.state(root, date(2027, 2, 1)) == [
        "Kept: version 1, one thing",
        "Being tested: version 3, one thing",
        "  still to take: study-real, closed-small, closed-real",
        "Judges: b",
        "Readers: a, b",
        "On the bench: c",
        "Exam: 2 questions to study, 0 of them read; 1 closed, used 0 times",
        "Dropped so far: 2",
    ]
    assert cli.main(["harness"]) == 0
    shown = capsys.readouterr().out
    assert "ok     One change at a time" in shown and "BROKEN" not in shown
    page = tmp_path / "page.txt"
    page.write_text("word " * 200)
    assert cli.main(["harness", "--page", str(page)]) == 1
    shown = capsys.readouterr().out
    assert "BROKEN The owner's page fits on one screen\n         the page has 200 words" in shown


def test_the_harness_can_be_seen_on_a_page(project):
    root, _ = project
    page = harness.shown(root, markdown=True)
    assert page.startswith("## Where the project stands\n\n- Kept: version 1, one thing") and "❌" not in page
    assert page.count("- ✅ ") == len(harness.rules(root)) == 9
    (root / "CLAUDE.md").write_text("word " * 999)
    assert "- ❌ The rule book stays short\n  - CLAUDE.md has 999 words" in harness.shown(root, markdown=True)


def test_an_older_brain_is_taken_only_from_this_branch(tmp_path):
    script = harness.ROOT / "scripts" / "older_brain.sh"
    for version in ("main", "abc", "0" * 40, "HEAD; id"):
        done = subprocess.run(["bash", script, version], cwd=tmp_path, capture_output=True, text=True, check=False)
        assert done.returncode != 0 and "thinks as it did" not in done.stdout
