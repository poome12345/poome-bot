"""The script that carries the bot's memory from run to run, with a folder on this machine in the place of GitHub."""

import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from forecast_bot.due import Posted
from forecast_bot.plan_guard import Limits, Memory, PlanGuard

ROOT = Path(__file__).parent.parent
pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("bash") is None, reason="needs git and bash"
)


@pytest.fixture
def machine(tmp_path):
    """`machine()` is a new, empty runner. Its result runs one step of the workflow and returns the exit code."""
    remote = tmp_path / "github.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "python").symlink_to(sys.executable)
    count = iter(range(100))

    def new(remote=remote):
        folder = tmp_path / f"runner{next(count)}"
        folder.mkdir()
        output = folder / "output"
        output.touch()
        env = {
            "PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(folder), "PYTHONPATH": str(ROOT),
            "STATE_REMOTE": str(remote), "STATE_WAITS": "0 0", "GITHUB_OUTPUT": str(output),
        }  # fmt: skip

        def step(name):
            command = ["bash", str(ROOT / "scripts" / "state.sh"), name]
            done = subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True)
            step.said = done.stdout + done.stderr
            return done.returncode

        step.state = folder / "state"
        step.ready = lambda: "ready=1" in output.read_text()
        step.guard = lambda: PlanGuard(step.state / "claude.json", Limits(), True, step.ready())
        return step

    new.remote = remote
    return new


def now():
    return datetime.now(UTC)


def test_the_first_run_starts_empty_and_the_next_one_remembers(machine):
    first = machine()
    assert first("restore") == 0 and "no state branch yet" in first.said and not first.ready()
    assert first("begin") == 0 and first.ready()
    first.guard().reserve(now(), 41)
    Posted(first.state / "posted.json").add(41)
    assert first("save") == 0

    second = machine()
    assert second("restore") == 0 and "restored" in second.said
    assert [question for _, question in Memory.load(second.state / "claude.json").calls] == [41]
    assert 41 in Posted(second.state / "posted.json")
    assert second("begin") == 0 and second.guard().allow(now(), 42).ok
    assert second.guard().allow(now(), 41).reason == "already asked about this question"


def test_a_run_that_dies_before_it_saves_keeps_claude_quiet_for_a_day(machine):
    lost = machine()
    assert lost("restore") == 0 and lost("begin") == 0
    lost.guard().reserve(now(), 1)  # and then the machine is gone

    after = machine()
    assert after("restore") == 0 and after("begin") == 0 and after.ready()
    assert "24 hours" in after.guard().allow(now()).reason
    assert after.guard().allow(now() + timedelta(days=1, minutes=1)).ok
    assert after("save") == 0
    third = machine()
    assert third("restore") == 0 and third("begin") == 0
    assert len(Memory.load(third.state / "claude.json").calls) == 30  # charged once, not again


def test_a_branch_that_can_not_be_looked_up_is_not_taken_for_an_empty_one(machine, tmp_path):
    step = machine(remote=tmp_path / "nowhere.git")
    assert step("restore") != 0 and "could not be looked up" in step.said and not step.ready()
    assert "not restored" in step.guard().allow(now()).reason


def test_a_mark_that_can_not_be_pushed_means_no_claude(machine):
    hook = machine.remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    step = machine()
    assert step("restore") == 0 and step("begin") != 0 and "could not be pushed" in step.said
    assert not step.ready() and not step.guard().allow(now()).ok


def test_two_runs_can_not_both_hold_the_memory(machine):
    one, two = machine(), machine()
    assert one("restore") == 0 and two("restore") == 0
    assert one("begin") == 0 and one.ready()
    assert two("begin") != 0 and not two.ready()


@pytest.mark.parametrize("damage", ["{broken", "[]", '{"calls": []}'])
def test_a_damaged_record_on_the_branch_means_no_claude_until_the_owner_deletes_it(machine, damage):
    first = machine()
    first("restore")
    (first.state / "claude.json").write_text(damage)
    commit = ["git", "-C", str(first.state), "-c", "user.name=x", "-c", "user.email=x@localhost", "commit", "-qm", "x"]
    subprocess.run(["git", "-C", str(first.state), "add", "-A"], check=True)
    subprocess.run(commit, check=True)
    subprocess.run(
        ["git", "-C", str(first.state), "push", "-q", str(machine.remote), "HEAD:refs/heads/state"], check=True
    )
    step = machine()
    assert step("restore") == 0 and step("begin") != 0 and "can't be read" in step.said and not step.ready()


def test_the_branch_holds_only_times_and_ids(machine):
    step = machine()
    step("restore")
    step("begin")
    step.guard().reserve(now(), 7)
    Posted(step.state / "posted.json").add(7)
    step("save")
    listed = subprocess.run(
        ["git", "-C", str(machine.remote), "ls-tree", "--name-only", "state"], capture_output=True, text=True
    )
    assert listed.stdout.split() == ["claude.json", "posted.json"]
    assert set(json.loads((step.state / "claude.json").read_text())) == {"calls", "paused_until", "off", "open_since"}
