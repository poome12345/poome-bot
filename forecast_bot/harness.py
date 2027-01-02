"""The project's own rules, as checks that run by themselves.

A rule that is only written down gets forgotten. When something goes wrong, a check is added here, and no paragraph
anywhere. `python -m forecast_bot harness` says where the project stands and what is broken. The tests run the same
checks on every push.

`harness/versions.jsonl` has one line for each way of thinking the bot has had: what changed, why, which version it has
to beat, and which runs of the exam it took. It holds no score, because this repository is public.

What a line says about a run is checked against the run's own receipt: the name of its notes on the `notes` branch,
which the run wrote itself. Nothing that a person or an AI typed in is believed.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
from datetime import date
from pathlib import Path

from forecast_bot.config import Settings
from forecast_bot.exam import BETTER, CLOSED, READ, REAL, SMALL, STUDY, WORSE

ROOT = Path(__file__).resolve().parents[1]
# The files that decide what the bot thinks, and the settings that do.
BRAIN = (
    "prompts", "loop", "facts", "moves", "brief", "pipeline", "research", "websearch", "aggregate", "numeric",
    "extract",
)  # fmt: skip
HABITS = ("models", "claude_model", "claude_effort", "binary_clamp", "binary_shrink", "mc_floor", "tail_widening")

TESTING, KEPT, DROPPED, REPAIR = "testing", "kept", "dropped", "repair"
RUNS = tuple(f"{half}-{team}" for half in (STUDY, CLOSED) for team in (SMALL, REAL))
RECEIPT = re.compile(r"\d{4}-\d\d-\d\d-(study|closed)-(small|real)-([0-9a-f]{12})-([a-z]+)-(\d+)\.sealed")
GROUNDS = (
    "score",
    "bug",
    "evidence",
)  # why a version was kept: it won, it repaired a plain mistake, or others showed it
LINE_CHARS = 160
RULE_WORDS = 350  # CLAUDE.md
PAGE_WORDS = 120  # the owner's page: one phone screen
PAGE_PARTS = ("Score", "Testing now", "Next", "Waiting for you")
LOOKS = 10  # runs on the closed half before it is worn out and a new one has to be drawn
TEAM_DAYS = 35  # new free models come every month, so after this many days somebody has to look again
READS, JUDGES = "reads", "judges"
_MAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_KNOWN_MAIL = re.compile(
    r"@(?:example\.|anthropic\.com|users\.noreply\.github\.com|asknews\.app|[ab]\.)", re.IGNORECASE
)


def fingerprint(root: Path = ROOT) -> str:
    """A short code for the way the bot thinks. Comments and layout don't change it, a single word in a prompt does."""
    digest = hashlib.sha256()
    for name in BRAIN:
        path = root / "forecast_bot" / f"{name}.py"
        if path.exists():
            digest.update(f"{name}\n{_bare(path.read_text(encoding='utf-8'))}\n".encode())
    habits = Settings()
    digest.update(repr([(name, getattr(habits, name)) for name in HABITS]).encode())
    return digest.hexdigest()[:12]


def _bare(source: str) -> str:
    """The code without comments, layout and docstrings."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and body:
            first = body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                node.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree)


def versions(root: Path = ROOT) -> list[dict]:
    lines = (root / "harness" / "versions.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _git(root: Path, *words: str) -> str | None:
    done = subprocess.run(["git", *words], cwd=root, capture_output=True, text=True, check=False)
    return None if done.returncode else done.stdout


def receipts(root: Path = ROOT) -> dict[int, tuple[str, str, str]] | None:
    """For each run of the exam: the part it took, the brain and the verdict. None if the notes branch is not here."""
    listed = _git(root, "ls-tree", "--name-only", "origin/notes")
    if listed is None:
        return None
    found = filter(None, map(RECEIPT.fullmatch, listed.splitlines()))
    return {int(m[5]): (f"{m[1]}-{m[2]}", m[3], m[4]) for m in found}


def rules(root: Path = ROOT, page: str | None = None) -> dict[str, list[str]]:
    """Each rule in plain words, with everything that breaks it right now."""
    found = versions(root)
    checked = {
        "One change at a time, and it has to beat the last version that was kept": _ledger(found, root),
        "The bot thinks like its newest version on the list": _current(found, root),
        "A version is never changed after it was written down": _unchanged(root),
        "Every result is signed by the run itself": _signed(found, receipts(root)),
        "No question is in the exam twice, and the closed half is not worn out": _exam(root, found),
        "No model that we could use is forgotten, and two can judge without Claude": _team(root),
        "The rule book stays short": _rule_book(root),
        "No address of a person gets out": _private(root),
    }
    if page is not None:
        checked["The owner's page fits on one screen"] = _page(page)
    return checked


def problems(root: Path = ROOT, page: str | None = None) -> list[str]:
    return [line for broken in rules(root, page).values() for line in broken]


def _current(found: list[dict], root: Path) -> list[str]:
    if not found or found[-1]["brain"] == fingerprint(root):
        return []
    return [
        f"the bot thinks differently than version {found[-1]['version']}. One change, one new line in "
        f'harness/versions.jsonl, with "brain": "{fingerprint(root)}"'
    ]


def _ledger(found: list[dict], root: Path) -> list[str]:
    broken = []
    if [line.get("version") for line in found] != list(range(1, len(found) + 1)):
        return ["the versions in harness/versions.jsonl must count 1, 2, 3 ..."]
    kept = 1
    for line in found:
        name, status = f"version {line['version']}", line.get("status")
        for field in ("change", "why"):
            if not 0 < len(line.get(field) or "") <= LINE_CHARS:
                broken.append(f'{name}: "{field}" takes 1 to {LINE_CHARS} characters')
        if status not in (TESTING, KEPT, DROPPED, REPAIR) or not re.fullmatch(r"[0-9a-f]{12}", line.get("brain", "")):
            broken.append(f"{name}: status or brain is missing")
        if line["version"] > 1 and line.get("against") != kept:
            broken.append(f"{name} has to beat version {kept}, the last one that was kept")
        if status == TESTING and any(later.get("status") != REPAIR for later in found[line["version"] :]):
            broken.append(f"{name} is still being tested, so only a repair may come in between")
        if unknown := set(line.get("runs") or {}) - set(RUNS):
            broken.append(f"{name}: unknown runs {', '.join(sorted(unknown))}")
        if status == REPAIR:
            broken += _repaired(line, root)
        if status == KEPT:
            broken += _earned(line, found) if line["version"] > 1 else []
            kept = line["version"]
    return broken


def _repaired(line: dict, root: Path) -> list[str]:
    """A plain mistake may be repaired at any time, with a test that failed before and the supervisor's go."""
    name, test = f"version {line['version']}", str(line.get("test") or "")
    tests = "".join(path.read_text(encoding="utf-8") for path in (root / "tests").glob("test_*.py"))
    broken = [] if test and f"def {test}(" in tests else [f"{name} is a repair without the test that failed before it"]
    return broken + ([] if _checked(line) else [f"{name} is a repair without a go from the supervisor for this brain"])


def _checked(line: dict) -> bool:
    """A go is for one state of the bot. If the bot changed after the supervisor saw it, the go is worth nothing."""
    return line.get("supervisor") == f"go {line['brain']}"


def _earned(line: dict, found: list[dict]) -> list[str]:
    """A version is kept only after it took the whole exam, the version before took the same one, and it was checked."""
    name, broken = f"version {line['version']}", []
    mine, before = (set(entry.get("runs") or {}) for entry in (line, found[line["against"] - 1]))
    if not any(run.startswith(CLOSED) for run in mine & before):
        broken.append(f"{name} was kept without a comparison on the closed half")
    if not any(run.endswith(REAL) for run in mine):
        broken.append(f"{name} was kept, but only the small models took the exam")
    if line.get("grounds") not in GROUNDS or (line.get("grounds") == "evidence" and not line.get("source")):
        broken.append(f"{name}: say on what grounds it was kept ({', '.join(GROUNDS)}; evidence needs a source)")
    if not _checked(line):
        broken.append(f"{name} was kept without a go from the supervisor for this brain")
    return broken


def _signed(found: list[dict], signed: dict[int, tuple[str, str, str]] | None) -> list[str]:
    """Every run on the list has a receipt that says the same, and the verdict on it allows what was decided."""
    listed = [(line, part, run) for line in found for part, run in (line.get("runs") or {}).items()]
    if signed is None:
        return ["the runs can't be checked without the notes branch"] if listed and os.environ.get("CI") else []
    broken = []
    for line, part, run in listed:
        name = f"version {line['version']}"
        if signed.get(run, ("", "", ""))[:2] != (part, line["brain"]):
            broken.append(f"{name}: run {run} is no {part} run of this version")
            continue
        verdict = signed[run][2]
        if line["version"] == 1 or line.get("status") != KEPT:
            continue
        if verdict == WORSE:
            broken.append(f"{name} was kept, but run {run} says that it is worse")
        elif part.startswith(CLOSED) and line.get("grounds") == "score" and verdict != BETTER:
            broken.append(f"{name} was kept for its score, but run {run} on the closed half says {verdict}")
    return broken


def _unchanged(root: Path) -> list[str]:
    """A new way of thinking takes a new line. Nobody may slip it in under the number of an old one."""
    brains: dict[int, set[str]] = {}
    for text in (_git(root, "log", "-p", "--format=", "--", "harness/versions.jsonl") or "").splitlines():
        if text.startswith("+{"):
            line = json.loads(text[1:])
            brains.setdefault(line["version"], set()).add(line["brain"])
    return [f"version {n} got another brain after it was written down" for n, all_ in brains.items() if len(all_) > 1]


def looks(found: list[dict]) -> int:
    """How often the closed half was used."""
    return sum(run.startswith(CLOSED) for line in found for run in line.get("runs") or {})


def _exam(root: Path, found: list[dict]) -> list[str]:
    paper = json.loads((root / "harness" / "exam.json").read_text(encoding="utf-8"))
    study, closed = ([n for numbers in paper[half].values() for n in numbers] for half in ("study", "closed"))
    broken = []
    if len(set(study + closed)) < len(study + closed):
        broken.append("a question is in the exam twice")
    if set(paper["study"]) & set(paper["closed"]):
        broken.append("a day is in both halves of the exam")
    if looks(found) > LOOKS:
        broken.append(f"the closed half was used {looks(found)} times, so it is worn out: draw a new one")
    return broken


def team(root: Path = ROOT) -> dict:
    """Every model that we could use: its jobs, or a note why it has none and the day on which that is decided."""
    return json.loads((root / "harness" / "team.json").read_text(encoding="utf-8"))


def _team(root: Path, today: date | None = None) -> list[str]:
    """The list and the bot say the same, and nobody sits on the bench without a reason and a date."""
    paper, today = team(root), today or date.today()
    asked, listed = {*Settings().models, Settings().claude_model}, paper["models"]
    busy = {name for name, one in listed.items() if one.get("jobs")}
    broken = [f"{name} works in the bot, but harness/team.json gives it no job" for name in sorted(asked - busy)]
    broken += [f"{name} has a job in harness/team.json, but the bot never asks it" for name in sorted(busy - asked)]
    for name, one in listed.items():
        if not one.get("note") or set(one.get("jobs") or []) - {READS, JUDGES}:
            broken.append(f"{name}: a note is missing, or a job is neither {READS} nor {JUDGES}")
        if name not in busy and one.get("decide", "") < f"{today}":
            broken.append(f"{name} sits on the bench and the day to decide about it is over")
    if sum(JUDGES in (one.get("jobs") or []) for name, one in listed.items() if "claude" not in name) < 2:
        broken.append("when Claude is out, fewer than two models can judge")
    if (today - date.fromisoformat(paper["looked"])).days > TEAM_DAYS:
        broken.append(f"new models may be free since {paper['looked']}: look, and write the day down")
    return broken


def _rule_book(root: Path) -> list[str]:
    words = len((root / "CLAUDE.md").read_text(encoding="utf-8").split())
    return (
        [f"CLAUDE.md has {words} words, and {RULE_WORDS} is the most: make a check of a rule"]
        if words > RULE_WORDS
        else []
    )


def _page(text: str) -> list[str]:
    words = len(text.split())
    broken = [f"the page has {words} words, and {PAGE_WORDS} is the most"] if words > PAGE_WORDS else []
    return broken + [f"the page doesn't say: {part}" for part in PAGE_PARTS if part.lower() not in text.lower()]


def _private(root: Path) -> list[str]:
    """No address of a person in a public repository."""
    broken = []
    for name in (_git(root, "ls-files") or "").splitlines():
        path = root / name
        if path.suffix in (".py", ".md", ".yml", ".toml", ".json", ".jsonl", ".sh") and path.is_file():
            mails = [mail for mail in _MAIL.findall(path.read_text(encoding="utf-8")) if not _KNOWN_MAIL.search(mail)]
            if mails and "package-lock" not in name:
                broken.append(f"{name} holds an e-mail address")
    return broken


def state(root: Path = ROOT) -> list[str]:
    """Where the project stands, worked out from the files. It is the memory that never gets longer."""
    found, signed = versions(root), receipts(root)
    paper = json.loads((root / "harness" / "exam.json").read_text(encoding="utf-8"))
    study, closed = (sum(map(len, paper[half].values())) for half in (STUDY, CLOSED))
    kept = next(line for line in reversed(found) if line["status"] == KEPT)
    lines = [f"Kept: version {kept['version']}, {kept['change']}"]
    trial = next((line for line in found if line["status"] == TESTING), None)
    if trial:
        runs = trial.get("runs") or {}
        lines.append(f"Being tested: version {trial['version']}, {trial['change']}")
        lines += [f"  {part}: {signed[run][2]}" for part, run in runs.items() if signed and run in signed]
        lines.append(f"  still to take: {', '.join(part for part in RUNS if part not in runs) or 'nothing, so decide'}")
    jobs = {name: one.get("jobs") or [] for name, one in team(root)["models"].items()}
    lines.append(f"Judges: {', '.join(name for name, has in jobs.items() if JUDGES in has)}")
    lines.append(f"Readers: {', '.join(name for name, has in jobs.items() if READS in has)}")
    lines.append(f"On the bench: {', '.join(name for name, has in jobs.items() if not has) or 'nobody'}")
    read = sum(map(len, paper.get(READ, {}).values()))
    lines.append(f"Exam: {study} questions to study, {read} of them read; {closed} closed, used {looks(found)} times")
    dropped = [str(line["version"]) for line in found if line["status"] == DROPPED]
    lines.append(f"Dropped so far: {', '.join(dropped) or 'none'}")
    return lines


def shown(root: Path = ROOT, page: str | None = None, markdown: bool = False) -> str:
    """The whole harness at a glance: where the project stands, and every rule with a tick or a cross."""
    good, bad = ("✅", "❌") if markdown else ("ok    ", "BROKEN")
    lines = ["## Where the project stands", ""] if markdown else []
    lines += [f"- {line.strip()}" if markdown else line for line in state(root)]
    lines += ["", "## The rules", ""] if markdown else [""]
    for rule, broken in rules(root, page).items():
        lines.append(f"{'- ' if markdown else ''}{bad if broken else good} {rule}")
        lines += [f"{'  - ' if markdown else '         '}{line}" for line in broken]
    return "\n".join(lines)
