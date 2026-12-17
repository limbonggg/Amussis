"""Flat-directory scoring denominators must match zone-scored findings."""

from __future__ import annotations

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._scoring.results.core import compute_dimension_scores
from amussis.engine.scan import PlanScanOptions, generate_issues
from amussis.languages.typescript import TypeScriptConfig


def _write_source(root, relpath: str, content: str = "export const value = 1;\n") -> None:
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _flat_dirs_typescript_config() -> TypeScriptConfig:
    config = TypeScriptConfig()
    config.phases = [
        phase for phase in config.phases if "flat_dirs" in phase.detector_ids
    ]
    assert len(config.phases) == 1
    return config


def _scan_flat_dirs(tmp_path):
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        return generate_issues(
            tmp_path,
            lang=_flat_dirs_typescript_config(),
            options=PlanScanOptions(include_slow=False, profile="full"),
        )


def _flat_stats(issues, potentials):
    scores = compute_dimension_scores(
        {issue["id"]: issue for issue in issues}, potentials
    )
    return scores["Code quality"]["detectors"]["flat_dirs"]


def test_flat_dirs_potential_counts_only_scored_directories(tmp_path):
    """Excluded-zone-only directories are not phantom flat_dirs checks."""
    for area in ("alpha", "beta", "gamma"):
        _write_source(tmp_path, f"src/{area}/main.ts")
    for index in range(21):
        _write_source(tmp_path, f"generated/gen/out{index}.ts")
        _write_source(tmp_path, f"tests/case{index}.test.ts")

    issues, potentials = _scan_flat_dirs(tmp_path)

    flat_issues = [issue for issue in issues if issue["detector"] == "flat_dirs"]
    assert len(flat_issues) == 1
    assert flat_issues[0]["file"] == "tests"
    assert flat_issues[0]["zone"] == "test"
    assert flat_issues[0]["scoring_excluded"] is True
    assert potentials["flat_dirs"] == 4

    flat_stats = _flat_stats(issues, potentials)
    assert flat_stats["potential"] == 4
    assert flat_stats["pass_rate"] == 1.0
    assert flat_stats["failing"] == 0
    assert flat_stats["weighted_failures"] == 0.0


def test_mixed_excluded_flat_dir_is_visible_but_not_charged(tmp_path):
    """A directory with only test/config files is not a scored unit."""
    for area in ("alpha", "beta", "gamma"):
        _write_source(tmp_path, f"src/{area}/main.ts")
    for index in range(11):
        _write_source(tmp_path, f"tests/editor/case{index}.test.ts")
    for name in (
        "vite.config.ts",
        "tailwind.config.ts",
        "postcss.config.ts",
        "tsconfig.ts",
        "eslint.ts",
        "prettier.ts",
        "jest.config.ts",
        "vitest.config.ts",
        "next.config.ts",
        "webpack.config.ts",
    ):
        _write_source(tmp_path, f"tests/editor/{name}")

    issues, potentials = _scan_flat_dirs(tmp_path)

    flat_issues = [issue for issue in issues if issue["detector"] == "flat_dirs"]
    assert len(flat_issues) == 1
    assert flat_issues[0]["file"] == "tests/editor"
    assert flat_issues[0]["scoring_excluded"] is True
    assert potentials["flat_dirs"] == 4

    flat_stats = _flat_stats(issues, potentials)
    assert flat_stats["potential"] == 4
    assert flat_stats["pass_rate"] == 1.0
    assert flat_stats["failing"] == 0
    assert flat_stats["weighted_failures"] == 0.0


def test_colocated_tests_do_not_shape_scored_flat_dir(tmp_path):
    """Test files inside a production directory cannot create charged debt."""
    _write_source(tmp_path, "src/feature/main.ts")
    for index in range(20):
        _write_source(tmp_path, f"src/feature/case{index}.test.ts")
    _write_source(tmp_path, "src/other/main.ts")

    issues, potentials = _scan_flat_dirs(tmp_path)

    assert [issue for issue in issues if issue["detector"] == "flat_dirs"] == []
    assert potentials["flat_dirs"] == 3

    flat_stats = _flat_stats(issues, potentials)
    assert flat_stats["potential"] == 3
    assert flat_stats["pass_rate"] == 1.0
    assert flat_stats["failing"] == 0
    assert flat_stats["weighted_failures"] == 0.0


def test_overloaded_production_flat_dir_still_scores(tmp_path):
    """Scored directories remain in the denominator and charge a failure."""
    for index in range(21):
        _write_source(tmp_path, f"src/feature/file{index}.ts")
    _write_source(tmp_path, "src/other/main.ts")

    issues, potentials = _scan_flat_dirs(tmp_path)

    flat_issues = [issue for issue in issues if issue["detector"] == "flat_dirs"]
    assert [issue["file"] for issue in flat_issues] == ["src/feature"]
    assert "scoring_excluded" not in flat_issues[0]
    assert potentials["flat_dirs"] == 3

    flat_stats = _flat_stats(issues, potentials)
    assert flat_stats["potential"] == 3
    assert flat_stats["pass_rate"] < 1.0
    assert flat_stats["failing"] == 1
    assert flat_stats["weighted_failures"] > 0.0
