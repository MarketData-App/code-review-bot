"""Running the assembled rules against synthetic pull requests.

`score.py` measures recall on recorded pull requests. A scenario asks a
narrower question: with these files changed, does the review report what a rule
requires, and stay silent where the rule says to? The second half is why
`forbidden` exists; no count of known findings can express it.

This reaches a model and spends tokens, so it is run by hand, never from a test.

    uv run python evals/scenarios.py
    uv run python evals/scenarios.py synced-page-edited --backend codex --runs 1

It exits 1 when any run misses a required finding or reports a forbidden one.
"""

import argparse
import json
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
KEYS = {"description", "without", "overlays", "delete", "required", "forbidden"}


def load(suite: Path = SUITE) -> dict[str, dict]:
    """Every scenario in `suite`, by name. An unknown key raises ValueError."""
    scenarios = {}
    for path in sorted(suite.glob("*.json")):
        scenario = json.loads(path.read_text())
        unknown = set(scenario) - KEYS
        if unknown:
            raise ValueError(f"{path.name}: unknown keys: {', '.join(sorted(unknown))}")
        scenarios[path.stem] = scenario
    return scenarios


def matches(expected: dict, finding: dict) -> bool:
    """True when `finding` has the expected file glob and every other field named.

    The wording is never compared: it differs on every run.
    """
    if not path_matches(finding.get("file") or "", expected["file"]):
        return False
    return all(finding.get(key) == value for key, value in expected.items() if key != "file")


def judge(scenario: dict, findings: list[dict]) -> list[str]:
    """What one run got wrong, one line each; empty when the run is right."""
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
        body="Adds `Stocks.News`, which returns the latest article about a symbol.\n\n"
        "Version impact: minor (1.3.0 -> 1.4.0).",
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


def _backend(name: str, policy: dict, checkout: Path) -> base.Backend:
    """The shipped backend, without the settings of whoever runs the eval."""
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


def review(scenario: dict, backend_name: str) -> list[dict]:
    """One real review of the scenario. Raises BackendError when it fails."""
    with tempfile.TemporaryDirectory(prefix="reviewbot-scenario-") as work:
        checkout = Path(work)
        facts, policy = build(scenario, checkout)
        rules = brief.load_review((checkout / RULES / "REVIEW.md").read_text())
        text = brief.compose(facts, policy, rules, str(checkout))
        return _backend(backend_name, policy, checkout).review(text).result["findings"]


def main(argv=None) -> int:
    scenarios = load()
    parser = argparse.ArgumentParser(prog="evals/scenarios.py")
    parser.add_argument("names", nargs="*", help="scenarios to run; all of them by default")
    parser.add_argument("--backend", choices=config.BACKENDS, default="claude")
    parser.add_argument("--runs", type=int, default=3, help="reviews per scenario")
    parser.add_argument("--jobs", type=int, default=8, help="reviews in flight at once")
    parser.add_argument("--out", default=None, help="write every run's findings to this JSON file")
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
            findings = review(scenarios[name], args.backend)
        except base.BackendError as exc:
            return {"findings": [], "problems": [f"no review: {exc}"]}
        return {"findings": findings, "problems": judge(scenarios[name], findings)}

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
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
