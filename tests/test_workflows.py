"""The workflows: what they may do, and what their scripts do when GitHub answers in different ways."""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from forecast_bot.claude_plan import VERSION

ROOT = Path(__file__).parent.parent
FILES = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
TEXTS = {path.stem: path.read_text() for path in FILES}
FLOWS = {name: yaml.safe_load(text) for name, text in TEXTS.items()}


def steps(flow):
    return [(job, step) for job in flow["jobs"].values() for step in job["steps"]]


def triggers(flow):
    return flow[True]  # YAML reads the word `on` as true


def test_there_are_exactly_the_five_agreed_workflows():
    assert set(FLOWS) == {"forecast", "watchdog", "plan-test", "replay", "ci"}
    assert set(triggers(FLOWS["replay"])) == {"workflow_dispatch"}
    assert set(triggers(FLOWS["forecast"])) == {"workflow_dispatch"}
    assert set(triggers(FLOWS["plan-test"])) == {"workflow_dispatch"}
    assert set(triggers(FLOWS["watchdog"])) == {"schedule", "workflow_dispatch"}
    assert set(triggers(FLOWS["ci"])) == {"push"}
    assert not any("pull_request" in text for text in TEXTS.values())


def test_rights_start_at_nothing_and_each_job_gets_the_least():
    assert all(flow["permissions"] == {} for flow in FLOWS.values())
    rights = {name: {job: body["permissions"] for job, body in flow["jobs"].items()} for name, flow in FLOWS.items()}
    assert rights == {
        "forecast": {"forecast": {"contents": "write"}, "next": {"actions": "write"}},
        "watchdog": {"check": {"actions": "write"}, "bootcamp": {"actions": "write"}},
        "plan-test": {"test": {"contents": "write"}},
        "replay": {"replay": {"contents": "write"}},
        "ci": {"test": {"contents": "read"}},
    }


def test_actions_are_pinned_to_commits_and_packages_to_checksums():
    for name, flow in FLOWS.items():
        for _, step in steps(flow):
            if "uses" in step:
                assert re.fullmatch(r"actions/[a-z-]+(/[a-z]+)?@[0-9a-f]{40}", step["uses"]), (name, step["uses"])
            for line in step.get("run", "").splitlines():
                assert "pip install" not in line or "--require-hashes" in line, line
                assert "npm" not in line or "npm ci" in line, line
    pinned = json.loads((ROOT / "claude-code" / "package-lock.json").read_text())["packages"]
    assert pinned["node_modules/@anthropic-ai/claude-code"]["version"] == VERSION
    assert all("integrity" in package for path, package in pinned.items() if path)
    for path in ROOT.glob("requirements*.txt"):
        lines = path.read_text().splitlines()
        assert sum("==" in line for line in lines) > 4 and any("--hash=sha256:" in line for line in lines), path


def test_secrets_go_only_where_they_are_needed():
    where = {}
    for name, flow in FLOWS.items():
        for job, step in steps(flow):
            for value in (step.get("env") or {}).values():
                for secret in re.findall(r"secrets\.(\w+)", str(value)):
                    where.setdefault(secret, set()).add((name, step["name"]))
                    assert job["environment"]["name"] == "bot"
    live, replay = ("forecast", "Forecast"), ("replay", "Replay")
    assert where.pop("CLAUDE_CODE_OAUTH_TOKEN") == {live, replay, ("plan-test", "Plan test")}
    assert where.pop("METACULUS_TOKEN") == {live, replay, ("forecast", "Count the questions that are due")}
    assert where.pop("FRED_API_KEY") == {replay}  # for its check alone, until the owner has read FRED's terms
    assert all(places == {live, replay} for places in where.values()) and len(where) == 4
    for name, text in TEXTS.items():  # and never outside a step's own settings
        assert text.count("secrets.") == sum(str(step.get("env")).count("secrets.") for _, step in steps(FLOWS[name]))


def test_the_step_that_reads_web_pages_can_not_write_to_the_repository():
    for name, flow in FLOWS.items():
        for _, step in steps(flow):
            if any(name in step.get("run", "") for name in ("forecast_bot run", "forecast_bot replay", "plan-test")):
                assert "GH_TOKEN" not in step["env"], name
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert step["with"]["persist-credentials"] is False


def test_no_script_has_an_expression_inside_and_only_encrypted_notes_are_kept():
    for text, flow in zip(TEXTS.values(), FLOWS.values(), strict=True):
        assert not any("${{" in step.get("run", "") for _, step in steps(flow))
        assert "upload-artifact" not in text and "--out" not in text and "set -x" not in text
    for name, path in (("forecast", "notes.sealed"), ("replay", "scores.sealed")):
        assert TEXTS[name].count(path) == TEXTS[name].count(f"--notes {path}") + 1  # written encrypted, or not at all
        assert f"scripts/state.sh keep {path} {name}" in TEXTS[name]


def test_a_replay_never_runs_next_to_a_forecast_and_asks_claude_only_when_told_to():
    job = FLOWS["replay"]["jobs"]["replay"]
    assert job["concurrency"] == FLOWS["forecast"]["jobs"]["forecast"]["concurrency"]
    assert sum(step.get("timeout-minutes", 2) for step in job["steps"]) < job["timeout-minutes"] + 5
    inputs = triggers(FLOWS["replay"])["workflow_dispatch"]["inputs"]
    assert inputs["claude"]["default"] is False
    named = {step.get("name"): step for step in job["steps"]}
    assert named["Mark the bot's memory as in use"]["if"] == "inputs.claude"
    assert named["Save the bot's memory"]["if"] == "always() && steps.begin.outcome == 'success'"
    assert named["Replay"]["env"]["CLAUDE_STATE_READY"] == "${{ steps.begin.outputs.ready }}"
    script = named["Replay"]["run"]
    assert script.count("forecast_bot run") == script.count("python -m forecast_bot run --dry-run") == 2
    assert 'if [ "$ASK_CLAUDE" != "true" ]; then export CLAUDE_LEVEL=0; fi' in script.split("forecast_bot run")[0]
    before, after = script.split("unset ASKNEWS_CLIENT_ID ASKNEWS_SECRET")  # its credits belong to the real rounds
    assert "forecast_bot run --dry-run" in before and "forecast_bot replay" in after and "forecast_bot draw" in after


def test_a_rehearsal_has_the_settings_of_the_live_bot_and_a_firm_number_of_questions():
    live, test = (
        next(step for _, step in steps(FLOWS[flow]) if step.get("name") == name)
        for flow, name in (("forecast", "Forecast"), ("replay", "Replay"))
    )
    wanted = {name: value for name, value in live["env"].items() if name != "TOURNAMENTS"}
    assert {name: test["env"].get(name) for name in wanted} == wanted
    assert '--sample "$COUNT" --limit "$COUNT" --skip "$SKIP"' in test["run"]


def test_the_state_is_saved_after_failures_and_claude_needs_a_confirmed_state():
    named = {step.get("name"): step for _, step in steps(FLOWS["forecast"])}
    save, run, begin = named["Save the bot's memory"], named["Forecast"], named["Mark the bot's memory as in use"]
    assert save["if"].startswith("always()") and "continue-on-error" not in save
    assert run["env"]["CLAUDE_STATE_READY"] == "${{ steps.begin.outputs.ready }}"
    assert "steps.restore.outcome == 'success'" in begin["if"]
    test = {step.get("name"): step for _, step in steps(FLOWS["plan-test"])}
    assert test["Save the bot's memory"]["if"].startswith("always()")


def test_nothing_is_installed_for_a_run_without_questions():
    named = {step.get("name"): step for _, step in steps(FLOWS["forecast"])}
    for name in ("Install what forecasting needs", "Install the pinned Claude Code", "Forecast"):
        assert named[name]["if"] == "steps.due.outputs.any == 'true'"
    light = (ROOT / "requirements-due.txt").read_text()
    assert "numpy" not in light and "requests==" in light


def test_the_chain_is_one_chain_and_survives_a_failed_run():
    flow = FLOWS["forecast"]
    assert flow["concurrency"] == {"group": "forecast", "cancel-in-progress": False}
    follow = flow["jobs"]["next"]
    assert follow["needs"] == "forecast" and follow["if"] == "${{ !cancelled() }}"
    assert follow["environment"]["name"] == "chain-timer"
    job = flow["jobs"]["forecast"]
    assert job["concurrency"] == FLOWS["plan-test"]["jobs"]["test"]["concurrency"]
    assert sum(step.get("timeout-minutes", 0) for step in job["steps"]) < job["timeout-minutes"]
    assert triggers(FLOWS["watchdog"])["schedule"][0]["cron"] == "7,19,37,53 * * * *"


# --- the scripts, with a stand-in for GitHub's own command


GH = """#!{python}
import json, os, pathlib, sys
box = pathlib.Path({box!r})
world = json.loads((box / "world.json").read_text())
args = sys.argv[1:]
with open(box / "calls", "a") as log:
    log.write(" ".join(args) + "\\n")
if world["down"] > 0:
    world["down"] -= 1
    (box / "world.json").write_text(json.dumps(world))
    sys.exit("HTTP 502")
path = next(a for a in args if a.startswith("repos/"))
if path.endswith("/dispatches"):
    sys.exit(0)
if "/runs?" in path:
    print(json.dumps(world["runs"] if "--jq" in args else dict(workflow_runs=world["runs"])))
elif "/actions/runs/" in path:
    print(world["started"])
else:
    print(world["state"])
"""


@pytest.fixture
def github(tmp_path):
    """Runs the script of one step and returns its exit code, what it said, and how many runs it started."""
    for name, text in (("gh", GH.format(python=sys.executable, box=str(tmp_path))), ("sleep", "#!/bin/sh\n")):
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)

    def play(flow, job, state="active", started=26, runs=(), down=0, start=None, **settings):
        ago = lambda minutes: f"{datetime.now(UTC) - timedelta(minutes=minutes):%Y-%m-%dT%H:%M:%SZ}"  # noqa: E731
        listed = [run if isinstance(run, dict) else {"status": run[0], "run_started_at": ago(run[1])} for run in runs]
        world = {"state": state, "started": ago(started), "runs": listed, "down": down}
        (tmp_path / "world.json").write_text(json.dumps(world))
        (tmp_path / "calls").write_text("")
        (step,) = FLOWS[flow]["jobs"][job]["steps"]
        env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "REPO": "o/r", "RUN": "5", "GH_TOKEN": "x", **settings}
        done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
        calls = (tmp_path / "calls").read_text().splitlines()
        start = start or "api -X POST repos/o/r/actions/workflows/forecast.yml/dispatches -f ref=main"
        return done.returncode, done.stdout + done.stderr, calls.count(start)

    return play


needs_tools = pytest.mark.skipif(shutil.which("jq") is None or shutil.which("bash") is None, reason="needs jq and bash")


@needs_tools
def test_the_chain_starts_the_next_run_once(github):
    code, said, starts = github("forecast", "next")
    assert (code, starts) == (0, 1) and "next run is started" in said


@needs_tools
def test_the_chain_wakes_the_watchdog_because_timed_runs_are_rare(github):
    wake = "api -X POST repos/o/r/actions/workflows/watchdog.yml/dispatches -f ref=main"
    assert github("forecast", "next", start=wake)[::2] == (0, 1)
    assert github("forecast", "next", state="disabled_manually", start=wake)[::2] == (0, 0)


@needs_tools
def test_without_a_wait_timer_the_chain_stops_instead_of_racing(github):
    code, said, starts = github("forecast", "next", started=3)
    assert (code, starts) == (1, 0) and "no wait timer" in said


@needs_tools
def test_a_switched_off_bot_stays_off(github):
    assert github("forecast", "next", state="disabled_manually")[::2] == (0, 0)
    assert github("watchdog", "check", state="disabled_manually", runs=[("completed", 90)])[::2] == (0, 0)


@needs_tools
def test_the_chain_tries_again_when_github_is_down_for_a_moment(github):
    code, _, starts = github("forecast", "next", down=2)
    assert (code, starts) == (0, 1)
    assert github("forecast", "next", down=99)[0] != 0


@needs_tools
@pytest.mark.parametrize(
    ("runs", "starts"),
    [
        ([], 0),  # never started: that is up to the owner
        ([("completed", 39)], 0),
        ([("completed", 42)], 1),
        ([("completed", 300), ("completed", 42)], 1),
        ([("in_progress", 90)], 0),
        ([("waiting", 50), ("completed", 80)], 0),
        ([("queued", 0), ("completed", 80)], 0),
        ([("pending", 70)], 0),
    ],
)
def test_the_watchdog_restarts_a_broken_chain_and_leaves_a_working_one_alone(github, runs, starts):
    code, _, started = github("watchdog", "check", runs=runs)
    assert (code, started) == (0, starts)


def test_a_bootcamp_is_known_by_the_name_of_its_run():
    assert FLOWS["replay"]["run-name"].startswith(
        "${{ inputs.rounds }}, pass ${{ inputs.pass }}, at most ${{ inputs.count }}, ${{ inputs.models }}"
    )


@needs_tools
def test_two_bootcamps_start_a_day_one_after_the_other_until_all_are_done(github):
    lite = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    plan = [
        (f"bootcamp-{(at % 3) + 1}", 1 + at // 3, ",".join(lite if at % 2 == 0 else lite[::-1])) for at in range(6)
    ]  # fmt: skip

    def run(at, when, conclusion="success", status="completed"):
        rounds, turn, models = plan[at]
        title = f"{rounds}, pass {turn}, at most 90, {models}"
        return {"display_title": title, "created_at": when, "status": status, "conclusion": conclusion}

    def starts(now, *runs):
        said = {}
        for at, (rounds, turn, models) in enumerate(plan):
            start = (
                f"api -X POST repos/o/r/actions/workflows/replay.yml/dispatches -f ref=main -f inputs[rounds]={rounds} "
                f"-f inputs[pass]={turn} -f inputs[models]={models} -f inputs[count]=90"
            )
            code, _, said[at] = github("watchdog", "bootcamp", runs=runs, start=start, NOW=now)
            assert code == 0
        return [at for at, count in said.items() if count]

    first, second = "2027-01-02T08:07:00Z", "2027-01-02T09:37:00Z"
    assert starts("2027-01-02 07:50 UTC") == [] and starts("2027-01-02 08:07 UTC") == [0]
    assert starts("2027-01-02 08:37 UTC", run(0, first, None, "in_progress")) == []
    assert starts("2027-01-02 09:37 UTC", run(0, first)) == [1]
    assert starts("2027-01-02 09:37 UTC", run(0, first, "failure")) == [0]
    assert starts("2027-01-02 12:00 UTC", run(0, first), run(1, second)) == []  # this day's requests are used
    assert starts("2027-01-03 07:50 UTC", run(0, first), run(1, second)) == []  # still the same day for the free models
    assert starts("2027-01-03 08:10 UTC", run(0, first), run(1, second)) == [2]
    strong = ("gemini-3.8-flash", "gemini-helium", "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3-flash-preview")
    judges = f"team:{'+'.join(strong)}"  # as the planned upgrade would live

    def trial(now, *runs, rounds="fresh", count=30, skip=0, models=None, dry="true"):
        models = models or ",".join(lite)
        start = (
            f"api -X POST repos/o/r/actions/workflows/replay.yml/dispatches -f ref=main -f inputs[rounds]={rounds} -f "
            f"inputs[count]={count} -f inputs[skip]={skip} -f inputs[models]={models};{judges} -F inputs[dry_run]={dry}"
        )
        return github("watchdog", "bootcamp", runs=runs, start=start, NOW=now)[2]

    both = [run(2, "2027-01-03T08:07:00Z"), run(3, "2027-01-03T09:37:00Z")]
    once = {**run(0, "2027-01-03T10:30:00Z"), "display_title": f"fresh, pass 1, at most 30, a,b;{judges}"}
    assert trial("2027-01-02 12:00 UTC", run(0, first), run(1, second)) == 0
    assert trial("2027-01-03 10:30 UTC", both[0]) == 0
    assert trial("2027-01-03 10:30 UTC", *both) == 1  # the whole bot on questions of today, after the day's bootcamps
    assert trial("2027-01-03 12:00 UTC", *both, once) == 0
    night, old = [run(4, "2027-01-04T08:07:00Z"), run(5, "2027-01-04T09:37:00Z")], {"count": 30, "dry": "false"}
    assert trial("2027-01-04 11:00 UTC", *night, rounds="bootcamp-1", skip=21, **old) == 1
    done = [run(at, first) for at in range(6)]
    assert trial("2027-01-05 08:10 UTC", *done, rounds="bootcamp-2", models=",".join(lite[::-1]), **old) == 1
    by_hand = {**run(0, second), "display_title": "bootcamp-1, pass 1, at most 30, own"}
    assert starts("2027-01-02 17:00 UTC", run(0, first), by_hand) == [1]  # a test by hand is no bootcamp
    assert starts("2027-01-06 08:10 UTC", *(run(at, first) for at in range(6))) == []
    assert starts("2027-01-03 08:10 UTC", *(run(0, "2027-01-03T08:01:00Z", "failure") for _ in range(8))) == []
