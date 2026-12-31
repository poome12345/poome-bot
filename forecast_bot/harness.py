"""The project's own rules, as checks that run by themselves.

A rule that is only written down gets forgotten. When something goes wrong, a check is added here, and no paragraph
anywhere. `python -m forecast_bot harness` says where the project stands and what is broken. The tests run the same
checks on every push.

`harness/experiments.jsonl` has one line for each way of thinking the bot has had: what changed, why, which version it
has to beat, and which runs of the exam it took. It holds no score, because this repository is public.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path

from forecast_bot.config import Settings

ROOT = Path(__file__).resolve().parents[1]
# The files that decide what the bot thinks, and the settings that do.
BRAIN = (
    "prompts", "loop", "facts", "moves", "brief", "pipeline", "research", "websearch", "aggregate", "numeric",
    "extract",
)  # fmt: skip
HABITS = ("claude_model", "claude_effort", "binary_clamp", "binary_shrink", "mc_floor", "tail_widening")

TESTING, KEPT, DROPPED = "testing", "kept", "dropped"
RUNS = ("study-small", "study-real", "closed-small", "closed-real")  # half of the exam, and who took it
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


def experiments(root: Path = ROOT) -> list[dict]:
    lines = (root / "harness" / "experiments.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def problems(root: Path = ROOT, page: str | None = None) -> list[str]:
    """Every rule that is broken right now, in plain words."""
    found = experiments(root)
    broken = [*_ledger(found), *_exam(root, found), *_rule_book(root), *_private(root)]
    if found and found[-1]["brain"] != fingerprint(root):
        broken.append(
            f"the bot thinks differently than version {found[-1]['version']}. One change, one new line in "
            f'harness/experiments.jsonl, with "brain": "{fingerprint(root)}"'
        )
    return broken + (_page(page) if page is not None else [])


def _ledger(found: list[dict]) -> list[str]:
    broken = []
    if [line.get("version") for line in found] != list(range(1, len(found) + 1)):
        broken.append("the versions in harness/experiments.jsonl must count 1, 2, 3 ...")
        return broken
    kept = 1
    for line in found:
        name = f"version {line['version']}"
        for field in ("change", "why"):
            if not 0 < len(line.get(field) or "") <= LINE_CHARS:
                broken.append(f'{name}: "{field}" takes 1 to {LINE_CHARS} characters')
        if line.get("status") not in (TESTING, KEPT, DROPPED) or not re.fullmatch(
            r"[0-9a-f]{12}", line.get("brain", "")
        ):
            broken.append(f"{name}: status or brain is missing")
        if line["version"] > 1 and line.get("against") != kept:
            broken.append(f"{name} has to beat version {kept}, the last one that was kept")
        if line.get("status") == TESTING and line is not found[-1]:
            broken.append(f"{name} is still being tested, so nothing new may start")
        if unknown := set(line.get("runs") or {}) - set(RUNS):
            broken.append(f"{name}: unknown runs {', '.join(sorted(unknown))}")
        if line.get("status") == KEPT:
            broken += _earned(line, found) if line["version"] > 1 else []
            kept = line["version"]
    return broken


def _earned(line: dict, found: list[dict]) -> list[str]:
    """A version is kept only after it took the whole exam, the version before took the same one, and it was checked."""
    name, broken = f"version {line['version']}", []
    mine, before = (set(entry.get("runs") or {}) for entry in (line, found[line["against"] - 1]))
    if not any(run.startswith("closed-") for run in mine & before):
        broken.append(f"{name} was kept without a comparison on the closed half")
    if not any(run.endswith("-real") for run in mine):
        broken.append(f"{name} was kept, but only the small models took the exam")
    if line.get("grounds") not in GROUNDS or (line.get("grounds") == "evidence" and not line.get("source")):
        broken.append(f"{name}: say on what grounds it was kept ({', '.join(GROUNDS)}; evidence needs a source)")
    if line.get("supervisor") != "go":
        broken.append(f"{name} was kept without a go from the supervisor")
    return broken


def looks(found: list[dict]) -> int:
    """How often the closed half was used."""
    return sum(run.startswith("closed-") for line in found for run in line.get("runs") or {})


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
    listed = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=False).stdout.split(
        "\n"
    )
    broken = []
    for name in listed:
        path = root / name
        if path.suffix in (".py", ".md", ".yml", ".toml", ".json", ".jsonl", ".sh") and path.is_file():
            mails = [mail for mail in _MAIL.findall(path.read_text(encoding="utf-8")) if not _KNOWN_MAIL.search(mail)]
            if mails and "package-lock" not in name:
                broken.append(f"{name} holds an e-mail address")
    return broken


def state(root: Path = ROOT) -> list[str]:
    """Where the project stands, worked out from the files. It is the memory that never gets longer."""
    found = experiments(root)
    paper = json.loads((root / "harness" / "exam.json").read_text(encoding="utf-8"))
    study, closed = (sum(map(len, paper[half].values())) for half in ("study", "closed"))
    kept = next(line for line in reversed(found) if line["status"] == KEPT)
    lines = [f"Kept: version {kept['version']}, {kept['change']}"]
    if found[-1]["status"] == TESTING:
        lines.append(f"Being tested: version {found[-1]['version']}, {found[-1]['change']}")
        waiting = [run for run in RUNS if run not in (found[-1].get("runs") or {})]
        lines.append(f"Runs it still has to take: {', '.join(waiting) or 'none, so decide'}")
    lines.append(f"Exam: {study} questions to study, {closed} closed; the closed half was used {looks(found)} times")
    dropped = [str(line["version"]) for line in found if line["status"] == DROPPED]
    lines.append(f"Dropped so far: {', '.join(dropped) or 'none'}")
    return lines
