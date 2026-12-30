"""Running the assembled rules against synthetic pull requests.

`score.py` measures recall on recorded pull requests. A scenario asks a
narrower question: with these files changed, does the review report what a rule
requires, and stay silent where the rule says to? The second half is why
`forbidden` exists; no count of known findings can express it.

This reaches a model and spends tokens, so it is run by hand, never from a test.

    uv run python evals/scenarios.py
    uv run python evals/scenarios.py synced-page-edited --backend codex --runs 1

It exits 1 when any run misses a required finding, reports a forbidden one or
leaves a required phrase out of its summary. The review is not deterministic,
so a count such as 3/3 is a sample of how often the review gets it right, not a
guarantee; see the README.
"""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reviewbot import brief, config  # noqa: E402
from reviewbot.backends import base  # noqa: E402
from reviewbot.facts import PRFacts, cap_diff, path_matches  # noqa: E402

SUITE = Path(__file__).resolve().parent / "scenarios" / "sdk-docs"
RULES = ".github/code-review"
KEYS = {"description", "body", "without", "overlays", "delete", "required", "forbidden", "summary"}
_FINDING = json.loads(
    (Path(__file__).resolve().parent.parent / "reviewbot/schema/result.json").read_text()
)["properties"]["findings"]["items"]["properties"]
# What a `required` or `forbidden` entry may name, and the values the review can report.
VALUES = {key: set(_FINDING[key]["enum"]) for key in ("category", "severity")}
BODY = (
    "Adds `Stocks.News`, which returns the latest article about a symbol.\n\n"
    "Version impact: minor (1.3.0 -> 1.4.0)."
)


def load(suite: Path = SUITE) -> dict[str, dict]:
    """Every scenario in `suite`, by name.

    An unknown key, or a `required` or `forbidden` entry that could never match
    a finding, raises ValueError.
    """
    scenarios = {}
    for path in sorted(suite.glob("*.json")):
        scenario = json.loads(path.read_text())
        unknown = set(scenario) - KEYS
        if unknown:
            raise ValueError(f"{path.name}: unknown keys: {', '.join(sorted(unknown))}")
        for kind in ("required", "forbidden"):
            for entry in scenario.get(kind, []):
                _check_entry(f"{path.name}: {kind}", entry)
        scenarios[path.stem] = scenario
    return scenarios


def _check_entry(where: str, entry: dict) -> None:
    """Raise ValueError when an entry could never match a finding.

    A misspelled key or value matches nothing, so a `forbidden` entry would
    pass every run, and one with no `file` would fail only after a paid review.
    """
    if "file" not in entry:
        raise ValueError(f"{where}: an entry needs a file: {json.dumps(entry)}")
    unknown = set(entry) - {"file"} - set(VALUES)
    if unknown:
        raise ValueError(f"{where}: unknown keys: {', '.join(sorted(unknown))}")
    for key, allowed in VALUES.items():
        if key in entry and entry[key] not in allowed:
            raise ValueError(f"{where}: unknown {key}: {entry[key]}")


def matches(expected: dict, finding: dict) -> bool:
    """True when `finding` has the expected file glob and every other field named.

    The wording is never compared: it differs on every run.
    """
    if not path_matches(finding.get("file") or "", expected["file"]):
        return False
    return all(finding.get(key) == value for key, value in expected.items() if key != "file")


def judge(scenario: dict, findings: list[dict], summary: str = "") -> list[str]:
    """What one run got wrong, one line each; empty when the run is right.

    `summary` is the review's own summary. Each phrase in the scenario's
    `summary` list must appear in it, case and backticks ignored, so
    "documentation repository" matches "the `documentation` repository".
    """
    problems = [
        f"missing: {json.dumps(expected)}"
        for expected in scenario.get("required", [])
        if not any(matches(expected, f) for f in findings)
    ]
    forbidden = scenario.get("forbidden", [])
    problems += [
        f"forbidden: {f['file']}: {f['title']}"
        for f in findings
        if any(matches(expected, f) for expected in forbidden)
    ]
    plain = summary.replace("`", "").lower()
    problems += [
        f"summary lacks: {phrase!r}"
        for phrase in scenario.get("summary", [])
        if phrase.lower() not in plain
    ]
    return problems


def _git(checkout: Path, *args: str) -> str:
    identity = ["-c", "user.name=eval", "-c", "user.email=eval@example.invalid"]
    command = ["git", "-C", str(checkout), *identity, *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def build(scenario: dict, checkout: Path, suite: Path = SUITE) -> tuple[PRFacts, dict]:
    """Write the scenario's repository to `checkout`; return its facts and policy.

    The first commit is the base branch and the second is the pull request, so
    the diff is git's own and passes through the policy's `ignore_paths`.
    """
    shutil.copytree(suite / "base", checkout, dirs_exist_ok=True)
    for path in scenario.get("without", []):
        (checkout / path).unlink()
    _git(checkout, "init", "-q", "-b", "main")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-qm", "base")
    for overlay in scenario["overlays"]:
        shutil.copytree(suite / "overlays" / overlay, checkout, dirs_exist_ok=True)
    for path in scenario.get("delete", []):
        (checkout / path).unlink()
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-qm", "Add Stocks.News")

    policy = config.load((checkout / RULES / "policy.yml").read_text())
    status = {"A": "added", "D": "removed", "M": "modified"}
    span = ["--no-renames", "HEAD~1", "HEAD"]
    kinds = dict(
        reversed(line.split("\t"))
        for line in _git(checkout, "diff", "--name-status", *span).splitlines()
    )
    files = []
    for line in _git(checkout, "diff", "--numstat", *span).splitlines():
        added, deleted, path = line.split("\t")
        files.append(
            {
                "path": path,
                "status": status[kinds[path]],
                "additions": int(added),
                "deletions": int(deleted),
            }
        )
    diff, unseen = cap_diff(
        _git(checkout, "diff", *span), policy["max_diff_kb"], policy["ignore_paths"]
    )
    facts = PRFacts(
        number=1,
        title="Add Stocks.News",
        body=scenario.get("body", BODY),
        author="dev",
        author_is_bot=False,
        draft=False,
        labels=[],
        head_sha=_git(checkout, "rev-parse", "HEAD").strip(),
        base_ref="main",
        node_id="",
        author_association="MEMBER",
        changed_files=files,
        diff=diff,
        unseen_files=unseen,
        ci_state="success",
        previous_comment=None,
        check_results=[{"name": "test", "conclusion": "success"}],
    )
    return facts, policy


@contextlib.contextmanager
def isolated_codex_home():
    """Point CODEX_HOME at a directory that holds the credential and nothing else.

    The review job builds its CODEX_HOME the same way, from the borrowed
    `auth.json` alone. A person's own CODEX_HOME can hold a config.toml, an
    AGENTS.md, skills and rules, and codex would read them into the review.
    Restores the previous value on exit.
    """
    previous = os.environ.get("CODEX_HOME")
    with tempfile.TemporaryDirectory(prefix="reviewbot-codex-home-") as home:
        auth = Path(previous or "", "auth.json")
        if previous and auth.is_file():
            shutil.copy2(auth, home)
        os.environ["CODEX_HOME"] = home
        try:
            yield Path(home)
        finally:
            if previous is None:
                os.environ.pop("CODEX_HOME", None)
            else:
                os.environ["CODEX_HOME"] = previous


def _backend(name: str, policy: dict, checkout: Path) -> base.Backend:
    """The shipped backend, without the settings of whoever runs the eval.

    Claude is told here to skip the user's settings and MCP servers. Codex is
    isolated by `isolated_codex_home`, around the whole run.
    """
    backend = base.build(name, policy, str(checkout))
    if name == "claude":
        command = backend._command
        backend._command = lambda schema: [
            *command(schema),
            "--setting-sources",
            "project",
            "--strict-mcp-config",
        ]
    return backend


def review(scenario: dict, backend_name: str) -> dict:
    """One real review of the scenario, as the result object. Raises BackendError."""
    with tempfile.TemporaryDirectory(prefix="reviewbot-scenario-") as work:
        checkout = Path(work)
        facts, policy = build(scenario, checkout)
        rules = brief.load_review((checkout / RULES / "REVIEW.md").read_text())
        text = brief.compose(facts, policy, rules, str(checkout))
        return _backend(backend_name, policy, checkout).review(text).result


def main(argv=None) -> int:
    scenarios = load()
    parser = argparse.ArgumentParser(prog="evals/scenarios.py")
    parser.add_argument("names", nargs="*", help="scenarios to run; all of them by default")
    parser.add_argument("--backend", choices=config.BACKENDS, default="claude")
    parser.add_argument("--runs", type=int, default=3, help="reviews per scenario")
    parser.add_argument("--jobs", type=int, default=8, help="reviews in flight at once")
    parser.add_argument(
        "--out", default=None, help="write every run's findings and summary to this JSON file"
    )
    args = parser.parse_args(argv)
    if args.runs < 1 or args.jobs < 1:
        parser.error("--runs and --jobs must be 1 or more")
    names = args.names or list(scenarios)
    unknown = [name for name in names if name not in scenarios]
    if unknown:
        parser.error(f"unknown scenario: {', '.join(unknown)}")
    if not base.build(args.backend, config.defaults(), "").probe():
        parser.error(f"{args.backend} is not installed or not authenticated")

    def attempt(name: str) -> dict:
        try:
            result = review(scenarios[name], args.backend)
        except base.BackendError as exc:
            return {"findings": [], "summary": "", "problems": [f"no review: {exc}"]}
        findings, summary = result["findings"], result.get("summary", "")
        problems = judge(scenarios[name], findings, summary)
        return {"findings": findings, "summary": summary, "problems": problems}

    isolation = isolated_codex_home() if args.backend == "codex" else contextlib.nullcontext()
    with isolation, ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {name: [pool.submit(attempt, name) for _ in range(args.runs)] for name in names}
        results = {name: [f.result() for f in futures] for name, futures in pending.items()}

    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=2) + "\n")
    for name, runs in results.items():
        print(f"{name}: {sum(not run['problems'] for run in runs)}/{len(runs)}")
        for number, run in enumerate(runs, 1):
            for problem in run["problems"]:
                print(f"    run {number}: {problem}")
    return int(any(run["problems"] for runs in results.values() for run in runs))


if __name__ == "__main__":
    sys.exit(main())
