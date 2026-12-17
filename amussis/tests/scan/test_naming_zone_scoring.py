"""Naming-directory findings must keep their zones into scoring."""

from __future__ import annotations

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._scoring.results.core import compute_dimension_scores
from amussis.engine.scan import PlanScanOptions, generate_issues
from amussis.languages.typescript import TypeScriptConfig


def _write_source(root, relpath: str, content: str = "export const value = 1;\n") -> None:
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _naming_typescript_config() -> TypeScriptConfig:
    config = TypeScriptConfig()
    config.phases = [
        phase for phase in config.phases if "naming" in phase.detector_ids
    ]
    assert len(config.phases) == 1
    return config


def _write_mixed_conventions(root, directory: str, suffix: str = ".ts") -> None:
    for index in range(15):
        _write_source(root, f"{directory}/comp-{index}{suffix}")
    for index in range(6):
        _write_source(root, f"{directory}/Comp{index}{suffix}")


def _scan_naming(tmp_path):
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        return generate_issues(
            tmp_path,
            lang=_naming_typescript_config(),
            options=PlanScanOptions(include_slow=False, profile="full"),
        )


def _naming_stats(issues, potentials):
    scores = compute_dimension_scores(
        {issue["id"]: issue for issue in issues}, potentials
    )
    return scores["Code quality"]["detectors"]["naming"]


def test_test_only_naming_directory_is_visible_but_not_charged(tmp_path):
    _write_mixed_conventions(tmp_path, "src/feature")
    for index in range(5):
        _write_source(tmp_path, f"src/other/comp-{index}.ts")
    _write_mixed_conventions(tmp_path, "tests/editor", suffix=".test.ts")

    issues, potentials = _scan_naming(tmp_path)

    naming_issues = [issue for issue in issues if issue["detector"] == "naming"]
    by_file = {issue["file"]: issue for issue in naming_issues}
    assert set(by_file) == {"src/feature", "tests/editor"}
    assert "scoring_excluded" not in by_file["src/feature"]
    assert by_file["tests/editor"]["zone"] == "test"
    assert by_file["tests/editor"]["scoring_excluded"] is True
    assert potentials["naming"] == 2

    naming_stats = _naming_stats(issues, potentials)
    assert naming_stats["potential"] == 2
    assert naming_stats["pass_rate"] < 1.0
    assert naming_stats["failing"] == 1
    assert naming_stats["weighted_failures"] > 0.0


def test_mixed_test_config_naming_directory_is_not_charged(tmp_path):
    _write_mixed_conventions(tmp_path, "src/feature")
    for index in range(5):
        _write_source(tmp_path, f"src/other/comp-{index}.ts")
    for index in range(15):
        _write_source(tmp_path, f"tests/mixed/comp-{index}.test.ts")
    for name in (
        "vite.config.ts",
        "tailwind.config.ts",
        "postcss.config.ts",
        "tsconfig.ts",
        "eslint.ts",
        "prettier.ts",
    ):
        _write_source(tmp_path, f"tests/mixed/{name}")

    issues, potentials = _scan_naming(tmp_path)

    naming_issues = [issue for issue in issues if issue["detector"] == "naming"]
    by_file = {issue["file"]: issue for issue in naming_issues}
    assert "tests/mixed" in by_file
    assert by_file["tests/mixed"]["scoring_excluded"] is True
    assert potentials["naming"] == 2

    naming_stats = _naming_stats(issues, potentials)
    assert naming_stats["potential"] == 2
    assert naming_stats["failing"] == 1
    assert naming_stats["weighted_failures"] > 0.0


def test_colocated_tests_do_not_shape_scored_naming_directory(tmp_path):
    """Test naming conventions cannot charge a production directory."""
    for index in range(15):
        _write_source(tmp_path, f"src/feature/comp-{index}.ts")
    for index in range(6):
        _write_source(tmp_path, f"src/feature/CompTest{index}.test.ts")
    for index in range(5):
        _write_source(tmp_path, f"src/other/comp-{index}.ts")

    issues, potentials = _scan_naming(tmp_path)

    assert [issue for issue in issues if issue["detector"] == "naming"] == []
    assert potentials["naming"] == 2

    naming_stats = _naming_stats(issues, potentials)
    assert naming_stats["potential"] == 2
    assert naming_stats["pass_rate"] == 1.0
    assert naming_stats["failing"] == 0
    assert naming_stats["weighted_failures"] == 0.0


def test_production_naming_directory_still_scores(tmp_path):
    _write_mixed_conventions(tmp_path, "src/feature")

    issues, potentials = _scan_naming(tmp_path)

    naming_issues = [issue for issue in issues if issue["detector"] == "naming"]
    assert [issue["file"] for issue in naming_issues] == ["src/feature"]
    assert "scoring_excluded" not in naming_issues[0]
    assert potentials["naming"] == 1

    naming_stats = _naming_stats(issues, potentials)
    assert naming_stats["potential"] == 1
    assert naming_stats["pass_rate"] < 1.0
    assert naming_stats["failing"] == 1
    assert naming_stats["weighted_failures"] > 0.0
