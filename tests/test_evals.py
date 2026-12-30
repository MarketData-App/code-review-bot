"""Tests for the eval scorer and the scenario runner.

Both are ordinary code and are tested like ordinary code. The evals
themselves are run by hand, because they spend real tokens.

Run: pytest tests/test_evals.py
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals import scenarios, score  # noqa: E402
from reviewbot import brief  # noqa: E402
from reviewbot.backends.claude import ClaudeBackend  # noqa: E402


def known(file="sdk/client.py", line=42, category="correctness", label="retry never sleeps"):
    return {"file": file, "line": line, "category": category, "label": label}


def found(
    file="sdk/client.py", line_start=42, category="correctness", title="Retry loop never sleeps"
):
    return {
        "file": file,
        "line_start": line_start,
        "line_end": None,
        "category": category,
        "severity": "blocking",
        "confidence": 0.9,
        "title": title,
        "body": "b",
    }


def test_the_same_place_and_category_matches():
    assert score.matches(known(), found())


def test_a_nearby_line_still_matches():
    assert score.matches(known(line=42), found(line_start=47))


def test_a_far_line_does_not_match():
    assert not score.matches(known(line=42), found(line_start=300))


def test_a_different_file_does_not_match():
    assert not score.matches(known(file="a.py"), found(file="b.py"))


def test_a_different_category_does_not_match():
    assert not score.matches(known(category="security"), found(category="style"))


def test_scoring_counts_matched_missed_and_extra():
    case = {"known_findings": [known(label="one"), known(line=200, label="two")]}
    report = score.score_case(case, [found(line_start=42), found(line_start=900)])
    assert report["matched"] == ["one"]
    assert report["missed"] == ["two"]
    assert report["extra"] == 1
    assert report["recall"] == 0.5
    assert report["precision"] == 0.5


def test_a_case_with_no_known_findings_scores_recall_one():
    report = score.score_case({"known_findings": []}, [])
    assert report["recall"] == 1.0
    assert report["precision"] == 1.0


def test_one_found_finding_never_matches_two_known_ones():
    case = {"known_findings": [known(line=42, label="one"), known(line=43, label="two")]}
    report = score.score_case(case, [found(line_start=42)])
    assert len(report["matched"]) == 1


SCENARIOS = scenarios.load()
EDITED_PAGE = {"category": "docs", "file": "docs/stocks/quote.md", "severity": "should_fix"}


def docs_finding(file, severity="should_fix"):
    return {**found(file=file, category="docs"), "severity": severity}


def test_a_missing_required_finding_is_a_problem():
    scenario = {"required": [EDITED_PAGE]}
    assert scenarios.judge(scenario, [docs_finding("docs/stocks/quote.md")]) == []
    assert "missing" in scenarios.judge(scenario, [])[0]


def test_a_required_finding_at_another_severity_is_still_missing():
    scenario = {"required": [EDITED_PAGE]}
    assert scenarios.judge(scenario, [docs_finding("docs/stocks/quote.md", "nit")])


def test_a_forbidden_finding_is_a_problem_and_others_are_not():
    scenario = {"forbidden": [{"category": "docs", "file": "docs/**"}]}
    assert scenarios.judge(scenario, [docs_finding("README.md"), found()]) == []
    assert "forbidden" in scenarios.judge(scenario, [docs_finding("docs/stocks/news.md")])[0]


def test_a_finding_two_patterns_forbid_is_reported_once():
    scenario = {"forbidden": [{"file": "docs/**"}, {"file": "docs/MIGRATION.md"}]}
    assert len(scenarios.judge(scenario, [docs_finding("docs/MIGRATION.md")])) == 1


def test_a_finding_with_no_file_matches_nothing():
    assert not scenarios.matches({"file": "docs/**"}, docs_finding(None))


def test_an_unknown_scenario_key_is_refused(tmp_path):
    """A misspelled `forbidden` would otherwise pass every run."""
    (tmp_path / "x.json").write_text(json.dumps({"overlays": [], "forbiden": []}))
    with pytest.raises(ValueError, match="forbiden"):
        scenarios.load(tmp_path)


@pytest.mark.parametrize("name", SCENARIOS)
def test_every_scenario_builds_a_brief_with_the_sdk_rules(name, tmp_path):
    scenario = SCENARIOS[name]
    facts, policy = scenarios.build(scenario, tmp_path)
    rules = brief.load_review((tmp_path / ".github/code-review/REVIEW.md").read_text())
    text = brief.compose(facts, policy, rules, str(tmp_path))
    assert "SDK pull request rules" in text
    assert "marketdata/stocks.go" in facts.paths
    assert scenario.get("required") or scenario.get("forbidden")
    synced = (tmp_path / "docs/.sync-manifest.txt").exists()
    assert synced == ("docs/.sync-manifest.txt" not in scenario.get("without", []))


@pytest.mark.parametrize(
    ("name", "path", "status"),
    [
        ("synced-page-edited", "docs/stocks/quote.md", "modified"),
        ("synced-page-added", "docs/stocks/news.md", "added"),
        ("synced-page-new-unlisted", "docs/stocks/news.md", "added"),
        ("adr-added", "docs/adr/ADR-002-news-single-article.md", "added"),
        ("unlisted-doc-edited", "docs/MIGRATION.md", "modified"),
        ("sdk-doc-added", "docs/COMPARISON.md", "added"),
        ("synced-page-deleted", "docs/stocks/quote.md", "removed"),
        ("manifest-edited", "docs/.sync-manifest.txt", "modified"),
    ],
)
def test_a_docs_change_reaches_the_reviewer_as_a_path_only(name, path, status, tmp_path):
    """The SDKs ignore `docs/**`, so the hunk is dropped and the file list is all there is."""
    facts, _ = scenarios.build(SCENARIOS[name], tmp_path)
    assert {f["path"]: f["status"] for f in facts.changed_files}[path] == status
    assert path not in facts.diff


def test_the_runner_fails_when_any_run_is_wrong(monkeypatch, capsys):
    monkeypatch.setattr(ClaudeBackend, "probe", lambda self: True)
    answers = iter([{"findings": [docs_finding("docs/stocks/quote.md")]}, {"findings": []}])
    monkeypatch.setattr(scenarios, "review", lambda scenario, backend: next(answers))
    assert scenarios.main(["synced-page-edited", "--runs", "2", "--jobs", "1"]) == 1
    assert "synced-page-edited: 1/2" in capsys.readouterr().out


def test_the_unlisted_page_scenario_leaves_the_manifest_alone(tmp_path):
    """The case the rule missed: a hand-written page the sync never deletes."""
    facts, _ = scenarios.build(SCENARIOS["synced-page-new-unlisted"], tmp_path)
    assert "docs/.sync-manifest.txt" not in facts.paths
    assert "stocks/news.md" not in (tmp_path / "docs/.sync-manifest.txt").read_text()


@pytest.mark.parametrize(
    "name", [n for n, s in SCENARIOS.items() if "news-documented" in s["overlays"]]
)
def test_an_updated_root_readme_is_never_a_should_fix(name):
    """The manifest lists `README.md`, which a literal reading confuses with the root README."""
    assert {"file": "README.md", "severity": "should_fix"} in SCENARIOS[name]["forbidden"]


def test_a_summary_phrase_is_required_case_and_backticks_ignored():
    scenario = {"summary": ["documentation repository"]}
    assert scenarios.judge(scenario, [], "The page goes to the `Documentation` repository.") == []
    assert scenarios.judge(scenario, [], "Updates the docs documentation.") == [
        "summary lacks: 'documentation repository'"
    ]


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"severity": "should_fix"}, "needs a file"),
        ({"file": "docs/**", "sevrity": "nit"}, "sevrity"),
        ({"file": "docs/**", "severity": "shouldfix"}, "shouldfix"),
        ({"file": "docs/**", "category": "doc"}, "unknown category: doc"),
    ],
)
def test_an_entry_that_could_never_match_is_refused(tmp_path, entry, message):
    """A misspelled entry matches nothing, so a forbidden one would pass every run."""
    (tmp_path / "x.json").write_text(json.dumps({"overlays": [], "forbidden": [entry]}))
    with pytest.raises(ValueError, match=message):
        scenarios.load(tmp_path)


def test_a_scenario_body_replaces_the_default_description(tmp_path):
    facts, _ = scenarios.build(SCENARIOS["sdk-doc-added"], tmp_path)
    assert "COMPARISON.md" in facts.body
    other, _ = scenarios.build(SCENARIOS["synced-page-missing"], tmp_path / "other")
    assert other.body == scenarios.BODY


def test_the_claude_command_that_runs_skips_the_user_settings(tmp_path, monkeypatch):
    """Checked on the command the backend executes, so a renamed method fails here."""
    _, policy = scenarios.build(SCENARIOS["synced-page-missing"], tmp_path)
    backend = scenarios._backend("claude", policy, tmp_path)
    ran = []

    def capture(cmd, stdin_text):
        ran.append(cmd)
        raise RuntimeError("stop before the model")

    monkeypatch.setattr(backend, "_exec", capture)
    with pytest.raises(RuntimeError, match="stop before the model"):
        backend._run("brief")
    command = ran[0]
    assert command[command.index("--setting-sources") + 1] == "project"
    assert "--strict-mcp-config" in command


def test_the_codex_home_holds_the_credential_and_nothing_else(tmp_path, monkeypatch):
    """What a person keeps there must not reach the review."""
    mine = tmp_path / "mine"
    (mine / "skills").mkdir(parents=True)
    for name in ("auth.json", "config.toml", "AGENTS.md"):
        (mine / name).write_text(name)
    monkeypatch.setenv("CODEX_HOME", str(mine))
    with scenarios.isolated_codex_home() as home:
        assert os.environ["CODEX_HOME"] == str(home)
        assert [p.name for p in home.iterdir()] == ["auth.json"]
    assert os.environ["CODEX_HOME"] == str(mine)
    assert not home.exists()


def test_a_codex_home_with_no_credential_is_left_empty(monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    with scenarios.isolated_codex_home() as home:
        assert list(home.iterdir()) == []
    assert "CODEX_HOME" not in os.environ
