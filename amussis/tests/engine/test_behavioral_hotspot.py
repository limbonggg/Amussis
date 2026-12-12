"""Behavioral hotspot weighting: multiplier units and queue ranking effect."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from amussis.engine._work_queue.behavioral import behavioral_multiplier
from amussis.engine._work_queue.ranking import enrich_with_impact, item_sort_key

CHURN = {"src/hot.py": 10, "src/mid.py": 5, "src/cold.py": 1}
DIMENSION_SCORES = {
    "Code quality": {
        "score": 90.0,
        "strict": 90.0,
        "checks": 200,
        "failing": 1,
        "detectors": {
            "smells": {"weighted_failures": 1, "potential": 200},
        },
    },
}


def _issue_item(item_id: str, file: str, *, detail_file: str | None = None):
    item = {
        "id": item_id,
        "kind": "issue",
        "detector": "smells",
        "confidence": "high",
        "file": file,
        "detail": {"count": 1},
    }
    if detail_file is not None:
        item["detail"]["file"] = detail_file
    return item


def _run_git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Amussis Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Amussis Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def _commit(repo: Path, files: dict[str, str], message: str) -> None:
    for relpath, content in files.items():
        target = repo / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _run_git(repo, "add", "-A")
    _run_git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)


def _make_hot_repo(root: Path) -> Path:
    """Repo where src/hot.py churns most, src/cold.py least."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    _run_git(repo, "init", "-q")
    _commit(
        repo,
        {"src/hot.py": "h1\n", "src/cold.py": "c1\n"},
        "commit 1",
    )
    _commit(repo, {"src/hot.py": "h2\n"}, "commit 2")
    _commit(repo, {"src/hot.py": "h3\n"}, "commit 3")
    return repo


# --- behavioral_multiplier: pure function ---------------------------------


def test_multiplier_bounds_and_density_saturation():
    assert behavioral_multiplier("src/hot.py", CHURN, {"src/hot.py": 5}) == 1.5
    assert behavioral_multiplier("src/hot.py", CHURN, {"src/hot.py": 50}) == 1.5
    assert behavioral_multiplier("src/cold.py", CHURN, {"src/cold.py": 5}) == 1.0
    assert behavioral_multiplier("src/hot.py", CHURN, {"src/hot.py": 0}) == 1.0


def test_multiplier_empty_churn_is_neutral():
    assert behavioral_multiplier("src/hot.py", {}, {"src/hot.py": 9}) == 1.0
    assert behavioral_multiplier("src/hot.py", CHURN, {}) == 1.0
    assert behavioral_multiplier("src/missing.py", CHURN, {"src/missing.py": 9}) == 1.0


def test_multiplier_percentile_ties_share_rank():
    tied = {"a.py": 4, "b.py": 4, "top.py": 9, "low.py": 1}
    # Two files share the middle rank: percentile (2 below-or-equal) / 3.
    expected = 1.0 + 0.5 * (2 / 3) * 1.0
    assert behavioral_multiplier("a.py", tied, {"a.py": 5}) == expected
    assert behavioral_multiplier("b.py", tied, {"b.py": 5}) == expected
    assert behavioral_multiplier("a.py", tied, {"a.py": 5}) == behavioral_multiplier(
        "b.py", tied, {"b.py": 5}
    )
    assert behavioral_multiplier("top.py", tied, {"top.py": 5}) == 1.5
    assert behavioral_multiplier("low.py", tied, {"low.py": 5}) == 1.0


def test_multiplier_single_file_distribution_is_neutral():
    # One tracked file: there is no relative hotness to exploit.
    assert behavioral_multiplier("only.py", {"only.py": 7}, {"only.py": 5}) == 1.0


def test_multiplier_deterministic_and_normalizes_paths():
    counts = {"src\\hot.py": 5}
    first = behavioral_multiplier("src\\hot.py", CHURN, counts)
    second = behavioral_multiplier("src\\hot.py", CHURN, counts)
    assert first == second == 1.5
    assert behavioral_multiplier("src/hot.py", CHURN, counts) == 1.5


def test_multiplier_partial_density_scales_linearly():
    # Mid file percentile 1/2, density 2/5 -> 1 + 0.5 * 0.5 * 0.4.
    assert behavioral_multiplier("src/mid.py", CHURN, {"src/mid.py": 2}) == 1.1


# --- enrich_with_impact: ranking effect -----------------------------------


def test_enrich_hot_file_outranks_equal_cold_item(tmp_path):
    repo = _make_hot_repo(tmp_path)
    cold = _issue_item("smells::src/cold.py::c", "src/cold.py")
    hot = _issue_item("smells::src/hot.py::h", "src/hot.py")
    items = [cold, hot]

    enrich_with_impact(items, DIMENSION_SCORES, project_root=repo)

    assert hot["estimated_impact"] > cold["estimated_impact"]
    assert item_sort_key(hot) < item_sort_key(cold)
    assert hot.get("behavioral_hotspot", 0.0) > 1.0
    assert "behavioral_hotspot" not in cold


def test_enrich_detail_file_fallback_and_density_from_items(tmp_path):
    repo = _make_hot_repo(tmp_path)
    # Five hot-file issues sharing density 1.0 even though no top-level
    # "file" exists on them (detail.file carries the path).
    items = [
        _issue_item(f"smells::src/hot.py::h{i}", "", detail_file="src/hot.py")
        for i in range(5)
    ]
    cold = _issue_item("smells::src/cold.py::c", "src/cold.py")

    enrich_with_impact([*items, cold], DIMENSION_SCORES, project_root=repo)

    for item in items:
        assert item["estimated_impact"] > cold["estimated_impact"]
        assert item.get("behavioral_hotspot", 0.0) > 1.0


def test_enrich_without_churn_preserves_order(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    first = _issue_item("smells::src/b.py::b", "src/b.py")
    second = _issue_item("smells::src/a.py::a", "src/a.py")
    items = [first, second]

    enrich_with_impact(items, DIMENSION_SCORES, project_root=plain)

    assert first["estimated_impact"] == second["estimated_impact"]
    assert "behavioral_hotspot" not in first
    assert "behavioral_hotspot" not in second
    # Equal impact falls through to the deterministic id tiebreak, so the
    # pre-existing ordering (by id) must be exactly what an unboosted
    # queue produces — hotspot absence must not shuffle anything.
    ordered = sorted(items, key=item_sort_key)
    assert [item["id"] for item in ordered] == [
        "smells::src/a.py::a",
        "smells::src/b.py::b",
    ]


def test_enrich_without_dimension_scores_stamps_nothing(tmp_path):
    repo = _make_hot_repo(tmp_path)
    hot = _issue_item("smells::src/hot.py::h", "src/hot.py")

    enrich_with_impact([hot], {}, project_root=repo)

    assert hot["estimated_impact"] == 0.0
    assert "behavioral_hotspot" not in hot
