"""The Claude step: with a fake program, with written-out answers, and with the real Claude Code and a local server."""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from forecast_bot import claude_plan
from forecast_bot.claude_plan import ClaudePlan, read_answer, read_meter
from forecast_bot.llm import LlmError
from forecast_bot.plan_guard import ClaudeSkipped, Limits, Memory, PlanGuard, Reading
from forecast_bot.prompts import RULES

RESET = 1798700000
WHEN = datetime.fromtimestamp(RESET, UTC)
WEEK_RESET = datetime.fromtimestamp(1799000000, UTC)


def event(**info):
    return {"type": "rate_limit_event", "rate_limit_info": info}


def windows(session, week, status="allowed", **extra):
    both = {
        "five_hour": {"utilization": session, "resetsAt": RESET, "status": "allowed"},
        "seven_day": {"utilization": week, "resetsAt": 1799000000, "status": status},
    }
    return event(status=status, isUsingOverage=False, unifiedWindows=both, **extra)


# --- the meter


def test_the_format_that_the_stand_in_showed_is_read():
    assert read_meter([windows(0.31, 0.47)]) == Reading(0.47, WEEK_RESET, 0.31, WHEN)


def test_the_last_meter_wins():
    assert read_meter([windows(0.31, 0.47), {"type": "result"}, windows(0.33, 0.48)]).week == 0.48


def test_the_flat_form_is_read_and_its_two_windows_are_joined():
    flat = [
        event(status="allowed", rateLimitType="five_hour", utilization=0.2, resetsAt=RESET),
        event(status="allowed_warning", rateLimitType="seven_day", utilization=0.55, resetsAt=1799000000),
    ]
    assert read_meter(flat) == Reading(0.55, WEEK_RESET, 0.2, WHEN)


@pytest.mark.parametrize(
    ("value", "share"),
    [(0.5, 0.5), (47, 0.47), (100, 1.0), (140, 1.4), (1.4, 1.4), (2, 2.0), ("0.3", 0.3), ("47", 0.47), (0, 0.0),
     (None, None), (True, None), (-0.1, None), ("full", None), (float("nan"), None), ([0.5], None), ({}, None)],
)  # fmt: skip
def test_a_meter_may_be_a_fraction_or_a_percentage_and_nonsense_is_not_a_number(value, share):
    reading = read_meter([windows(0.1, value)])
    assert reading.week == share if share is None else reading.week == pytest.approx(share)


@pytest.mark.parametrize(
    "events",
    [[], [{"type": "result"}], [event(status="allowed", isUsingOverage=False)], [event(unifiedWindows="x")],
     [event(unifiedWindows={"seven_day": "x", "five_hour": None})], [{"type": "rate_limit_event"}],
     [{"type": "rate_limit_event", "rate_limit_info": [1]}], [event(status="allowed", rateLimitType=5, utilization=1)],
     [event(unifiedWindows={"some_new_window": {"utilization": 0.9}})]],
)  # fmt: skip
def test_no_meter_or_an_unknown_one_is_none(events):
    assert read_meter(events) is None


def test_a_broken_later_meter_does_not_erase_a_good_one():
    assert read_meter([windows(0.31, 0.47), windows(None, "x")]).week == 0.47


def test_of_two_weekly_windows_the_fuller_one_counts():
    both = {"seven_day": {"utilization": 0.2}, "seven_day_opus": {"utilization": 0.7, "resetsAt": RESET}}
    assert read_meter([event(status="allowed", unifiedWindows=both)]) == Reading(week=0.7, week_reset=WHEN)


def test_refusals_and_paid_credits_are_seen():
    assert read_meter([windows(0.3, 1.0, "rejected", rateLimitType="seven_day")]).refused == "week"
    flat = event(status="rejected", rateLimitType="five_hour", resetsAt=RESET)
    assert read_meter([flat]) == Reading(session_reset=WHEN, refused="session")
    assert read_meter([event(status="rejected")]).refused == "unknown"
    assert read_meter([event(status="allowed", isUsingOverage=True)]).credits
    assert read_meter([event(isUsingOverage="yes"), windows(0.1, 0.1)]).credits  # one line is enough


@pytest.mark.parametrize("reset", [1799000000, 1799000000000, "1799000000", "2027-01-03T18:13:20Z"])
def test_reset_times_come_in_several_forms(reset):
    assert (
        read_meter([event(unifiedWindows={"seven_day": {"utilization": 0.1, "resetsAt": reset}})]).week_reset
        == WEEK_RESET
    )


@pytest.mark.parametrize("reset", [None, True, "soon", 1e40, float("nan"), [], -1e18])
def test_an_unreadable_reset_time_is_none(reset):
    assert read_meter([event(unifiedWindows={"seven_day": {"utilization": 0.1, "resetsAt": reset}})]).week_reset is None


# --- the answer


def test_the_answer_and_its_failures():
    good = {"type": "result", "is_error": False, "result": "Probability: 42%"}
    assert read_answer([windows(0.1, 0.2), good]).text == "Probability: 42%"
    assert read_answer([]).error == "no answer"
    assert read_answer([{**good, "result": ""}]).error and read_answer([{**good, "result": None}]).error
    assert read_answer([{"type": "result", "result": "Probability: 42%"}]).error  # is_error must say false


def test_a_failure_is_named_without_repeating_what_claude_code_said():
    for status, words in ((401, "sign-in"), (429, "plan refused"), (529, "HTTP 529"), (None, "error")):
        answer = read_answer(
            [{"type": "result", "is_error": True, "result": "PRIVATE 31%", "api_error_status": status}]
        )
        assert words in answer.error and "PRIVATE" not in answer.error and answer.text == ""


def test_a_refusal_without_a_meter_still_counts_as_a_refusal():
    refused = {"type": "result", "is_error": True, "api_error_status": 429}
    assert read_answer([refused]).reading == Reading(refused="unknown")
    assert read_answer([windows(0.1, 1.0, "rejected", rateLimitType="seven_day"), refused]).reading.refused == "week"


# --- running a program


FAKE = """#!{python}
import json, os, subprocess, sys, time
prompt = sys.stdin.read()
seen = {{"args": sys.argv[1:], "env": dict(os.environ), "prompt": prompt}}
seen.update(cwd=os.getcwd(), files=os.listdir("."))
with open({log!r}, "w") as log:
    json.dump(seen, log)
def say(**event):
    print(json.dumps(event), flush=True)
{body}
"""
METER = (
    "say(type='rate_limit_event', rate_limit_info="
    "dict(status='allowed', unifiedWindows=dict(seven_day=dict(utilization=0.2))))"
)
RESULT = "say(type='result', is_error=False, result='Probability: 42%')"


@pytest.fixture
def fake(tmp_path):
    """A ClaudePlan whose program is a small script; returns it with the file where the script writes what it saw."""

    def build(body, timeout=20.0, **limits):
        program, log = tmp_path / "claude", tmp_path / "seen.json"
        program.write_text(FAKE.format(python=sys.executable, log=str(log), body=body))
        program.chmod(0o755)
        guard = PlanGuard(tmp_path / "state" / "claude.json", Limits(**limits), True, True)
        return ClaudePlan(guard, "plan-token", timeout=timeout, binary=str(program)), log

    return build


def test_the_program_gets_the_agreed_arguments_and_the_prompt_on_standard_input(fake):
    claude, log = fake(f"{METER}\n{RESULT}")
    assert claude.complete("The brief: ünïcode", question=3).text == "Probability: 42%"
    seen = json.loads(log.read_text())
    assert seen["prompt"] == "The brief: ünïcode"
    assert seen["args"] == [
        "-p", "--model", "claude-opus-5-6", "--effort", "medium", "--tools", "", "--system-prompt", RULES,
        "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "", "--no-session-persistence",
        "--output-format", "stream-json", "--verbose",
    ]  # fmt: skip
    assert "--bare" not in seen["args"]


def test_the_environment_is_built_from_nothing(fake, monkeypatch):
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "GEMINI_API_KEY",
        "METACULUS_TOKEN",
    ):
        monkeypatch.setenv(name, "http://PARENT-VALUE")
    claude, log = fake(RESULT)
    claude.complete("x")
    seen = json.loads(log.read_text())
    env = {name: value for name, value in seen["env"].items() if name not in ("LC_CTYPE", "PWD", "SHLVL", "_")}
    home = env["HOME"]
    assert env == {
        "PATH": os.environ["PATH"],
        "HOME": home,
        "CLAUDE_CONFIG_DIR": f"{home}/config",
        "CLAUDE_CODE_OAUTH_TOKEN": "plan-token",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_MAX_RETRIES": "0",
        "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "16000",
        "DISABLE_PROMPT_CACHING": "1",
    }
    assert seen["files"] == [] and seen["cwd"].startswith(home) and not Path(home).exists()


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except FileNotFoundError:
        return False


def test_a_program_that_hangs_is_killed_with_its_children_and_its_meter_still_counts(fake, tmp_path):
    child = f"open({str(tmp_path / 'pid')!r}, 'w').write(str(subprocess.Popen(['sleep', '60']).pid))"
    meter = METER.replace("0.2", "0.9")
    claude, _ = fake(f"{meter}\n{child}\ntime.sleep(60)", timeout=3.0)
    started = time.monotonic()
    with pytest.raises(LlmError, match="no answer in"):
        claude.complete("x", question=1)
    assert time.monotonic() - started < 10
    time.sleep(0.2)
    assert not alive(int((tmp_path / "pid").read_text()))
    with pytest.raises(ClaudeSkipped, match="paused"):
        claude.complete("x", question=2)


def test_a_program_that_answers_and_then_hangs_still_gives_its_answer(fake):
    claude, _ = fake(f"{RESULT}\ntime.sleep(60)", timeout=3.0)
    assert claude.complete("x").text == "Probability: 42%"


@pytest.mark.parametrize("body", ["sys.exit(3)", "print('not json')", "os.close(0)", "say(type='assistant')"])
def test_a_program_that_fails_costs_one_counted_call_and_is_not_tried_again(fake, body):
    claude, _ = fake(body, daily_calls=1)
    with pytest.raises(LlmError):
        claude.complete("x", question=1)
    with pytest.raises(ClaudeSkipped, match="24 hours"):
        claude.complete("x", question=2)


def test_a_missing_program_is_noticed_before_anything_is_counted(tmp_path):
    guard = PlanGuard(tmp_path / "claude.json", Limits(), True, True)
    with pytest.raises(ClaudeSkipped, match="not installed"):
        ClaudePlan(guard, "t", binary="claude-that-does-not-exist").complete("x")
    assert not (tmp_path / "claude.json").exists()


def test_nothing_runs_when_the_guard_says_no(fake):
    claude, log = fake(RESULT, level=0)
    with pytest.raises(ClaudeSkipped, match="CLAUDE_LEVEL"):
        claude.complete("x")
    assert not log.exists()


# --- the real Claude Code against the local stand-in


real = pytest.mark.skipif(shutil.which("claude") is None, reason="Claude Code is not installed")


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log = tmp_path_factory.mktemp("stand-in") / "requests.jsonl"
    log.touch()
    script = Path(__file__).parent.parent / "dev" / "standin_api.py"
    server = subprocess.Popen([sys.executable, str(script), str(log), str(port)])
    for _ in range(100):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", log
    server.kill()
    server.wait()


@pytest.fixture
def real_claude(stand_in, tmp_path):
    """`real_claude(mode)` gives a ClaudePlan that talks to the stand-in, and a function that lists its requests."""
    address, log = stand_in
    start = len(log.read_text().splitlines())

    def build(mode, timeout=60.0, **limits):
        guard = PlanGuard(tmp_path / "claude.json", Limits(**limits), True, True)
        claude = ClaudePlan(guard, "dummy-token", timeout=timeout, base_url=f"{address}/{mode}")
        return claude, lambda: [json.loads(line) for line in log.read_text().splitlines()[start:]]

    return build


@real
def test_real_request_is_small_has_no_tools_and_uses_the_sign_in(real_claude, stand_in, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" "api03-FAKE-PARENT-KEY")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "FAKE-PARENT-KEY")
    claude, requests = real_claude("normal")
    brief = "Will it rain in Vancouver on January 11, 2027? " * 80
    assert claude.complete(brief, question=1).text.endswith("Probability: 42%")
    (request,) = requests()
    ours = len(json.dumps(brief)) + len(json.dumps(RULES))
    assert request["tools"] == 0
    assert request["system_chars"] + request["message_chars"] - ours < 3000
    assert request["model"] == "claude-opus-5-6" and request["effort"] == "medium"
    assert request["max_tokens"] == claude_plan.MAX_OUTPUT_TOKENS
    assert request["signed_in_with"] == "token" and "x-api-key" not in request["headers"]
    log = stand_in[1]
    assert "FAKE-PARENT-KEY" not in log.read_text() + Path(f"{log}.last").read_text()


@real
def test_real_request_never_pays_to_fill_a_cache(real_claude, stand_in):
    claude, requests = real_claude("normal")
    assert claude.complete("x", question=1).text.endswith("Probability: 42%")
    whole_request = Path(f"{stand_in[1]}.last").read_text()
    assert len(requests()) == 1 and '"messages"' in whole_request
    assert "cache_control" not in whole_request


@real
def test_real_meter_is_read_and_stops_the_next_call(real_claude, tmp_path):
    claude, requests = real_claude("normal", week_stop=0.47)
    claude.complete("x", question=1)
    memory = Memory.load(tmp_path / "claude.json")
    assert timedelta(days=3, hours=23) < memory.paused_until - datetime.now(UTC) <= timedelta(days=4)
    with pytest.raises(ClaudeSkipped, match="paused"):
        claude.complete("x", question=2)
    assert len(requests()) == 1


@real
def test_real_answer_without_a_meter_works_and_leaves_a_note(real_claude):
    claude, _ = real_claude("nometer")
    assert "42%" in claude.complete("x").text
    assert any("not readable" in note for note in claude.guard.notes)


@real
def test_real_paid_credits_switch_claude_off(real_claude):
    claude, requests = real_claude("credits")
    claude.complete("x", question=1)
    with pytest.raises(ClaudeSkipped, match="for good"):
        claude.complete("x", question=2)
    assert len(requests()) == 1


@real
@pytest.mark.parametrize(
    ("mode", "words", "most"),
    [("rejected", "plan refused", 1), ("overloaded", "HTTP 529", 1), ("badtoken", "sign-in", 2)],
)
def test_real_refusals_are_not_repeated(real_claude, mode, words, most):
    claude, requests = real_claude(mode)
    with pytest.raises(LlmError, match=words):
        claude.complete("x", question=1)
    assert len(requests()) <= most
    if mode == "rejected":
        with pytest.raises(ClaudeSkipped, match="paused"):
            claude.complete("x", question=2)


@real
def test_real_cut_off_answer_does_not_lead_to_a_string_of_requests(real_claude):
    claude, requests = real_claude("cutoff")
    with pytest.raises(LlmError, match="cut off"):
        claude.complete("x")
    time.sleep(0.5)
    assert len(requests()) <= 2  # left alone it sends four


@real
def test_real_hang_ends_at_the_time_limit(real_claude):
    claude, requests = real_claude("hang", timeout=8.0)
    started = time.monotonic()
    with pytest.raises(LlmError, match="no answer in 8 seconds"):
        claude.complete("x")
    assert time.monotonic() - started < 14 and len(requests()) <= 1
