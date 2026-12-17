"""Pattern-area scan findings must keep their directory zone into scoring."""

from __future__ import annotations

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._scoring.results.core import compute_dimension_scores
from amussis.engine.scan import PlanScanOptions, generate_issues
from amussis.languages.typescript import TypeScriptConfig


def _write_source(root, relpath: str, content: str) -> None:
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _coupling_only_typescript_config() -> TypeScriptConfig:
    config = TypeScriptConfig()
    config.phases = [
        phase for phase in config.phases if "patterns" in phase.detector_ids
    ]
    assert len(config.phases) == 1
    return config


def test_unscored_pattern_area_is_visible_but_not_charged(tmp_path):
    """A fragmented test-only area reports informationally without scoring debt."""
    for area in ("editor", "viewer", "inspector", "shared", "toolbar"):
        _write_source(
            tmp_path, f"src/{area}/main.ts", "export const value = 1;\n"
        )
    _write_source(
        tmp_path,
        "tests/editor/a.test.ts",
        "const a = useAutoSaveSettings<Config>();\n"
        "const b = usePersistentToolState<Config>();\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=_coupling_only_typescript_config(),
            options=PlanScanOptions(include_slow=False, profile="full"),
        )

    pattern_issues = [issue for issue in issues if issue["detector"] == "patterns"]
    assert len(pattern_issues) == 1
    assert pattern_issues[0]["file"] == "tests/editor"
    assert pattern_issues[0]["zone"] == "test"
    assert pattern_issues[0]["scoring_excluded"] is True
    assert potentials["patterns"] == 5

    scores = compute_dimension_scores(
        {issue["id"]: issue for issue in issues}, potentials
    )
    pattern_stats = scores["Code quality"]["detectors"]["patterns"]
    assert pattern_stats["potential"] == 5
    assert pattern_stats["pass_rate"] == 1.0
    assert pattern_stats["failing"] == 0
    assert pattern_stats["weighted_failures"] == 0.0


def test_mixed_excluded_pattern_area_is_not_charged_as_production(tmp_path):
    """Mixed test/config evidence has no scored-zone candidate to charge."""
    for area in ("editor", "viewer", "inspector", "shared", "toolbar"):
        _write_source(
            tmp_path, f"src/{area}/main.ts", "export const value = 1;\n"
        )
    _write_source(
        tmp_path,
        "tests/editor/a.test.ts",
        "const a = useAutoSaveSettings<Config>();\n",
    )
    _write_source(
        tmp_path,
        "tests/editor/vitest.config.ts",
        "const b = usePersistentToolState<Config>();\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=_coupling_only_typescript_config(),
            options=PlanScanOptions(include_slow=False, profile="full"),
        )

    pattern_issues = [issue for issue in issues if issue["detector"] == "patterns"]
    assert len(pattern_issues) == 1
    assert pattern_issues[0]["file"] == "tests/editor"
    assert pattern_issues[0]["scoring_excluded"] is True
    assert potentials["patterns"] == 5

    scores = compute_dimension_scores(
        {issue["id"]: issue for issue in issues}, potentials
    )
    pattern_stats = scores["Code quality"]["detectors"]["patterns"]
    assert pattern_stats["potential"] == 5
    assert pattern_stats["pass_rate"] == 1.0
    assert pattern_stats["failing"] == 0
    assert pattern_stats["weighted_failures"] == 0.0


def test_generated_files_do_not_shape_scan_only_pattern_areas(tmp_path):
    """Generated evidence is detector-skipped even inside a mixed area."""
    for area in ("editor", "viewer", "inspector", "shared", "toolbar"):
        _write_source(
            tmp_path, f"src/{area}/main.ts", "export const value = 1;\n"
        )
    _write_source(tmp_path, "tests/editor/a.test.ts", "export const value = 1;\n")
    _write_source(
        tmp_path,
        "tests/editor/generated/out.ts",
        "const a = useAutoSaveSettings<Config>();\n"
        "const b = usePersistentToolState<Config>();\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=_coupling_only_typescript_config(),
            options=PlanScanOptions(include_slow=False, profile="full"),
        )

    assert [issue for issue in issues if issue["detector"] == "patterns"] == []
    assert potentials["patterns"] == 5


def test_unreadable_production_file_does_not_charge_colocated_test_evidence(tmp_path):
    """Unreadable scored files cannot turn scan-only test evidence into debt."""
    for area in ("editor", "viewer", "inspector", "shared", "toolbar", "shell"):
        _write_source(
            tmp_path, f"src/{area}/main.ts", "export const value = 1;\n"
        )
    (tmp_path / "src" / "editor" / "main.ts").write_bytes(b"\xff\xfe\x00")
    _write_source(
        tmp_path,
        "src/editor/main.test.ts",
        "const a = useAutoSaveSettings<Config>();\n"
        "const b = usePersistentToolState<Config>();\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=_coupling_only_typescript_config(),
            options=PlanScanOptions(include_slow=False, profile="full"),
        )

    pattern_issues = [issue for issue in issues if issue["detector"] == "patterns"]
    assert len(pattern_issues) == 1
    assert pattern_issues[0]["file"] == "src/editor"
    assert pattern_issues[0]["scoring_excluded"] is True
    assert potentials["patterns"] == 5

    scores = compute_dimension_scores(
        {issue["id"]: issue for issue in issues}, potentials
    )
    pattern_stats = scores["Code quality"]["detectors"]["patterns"]
    assert pattern_stats["potential"] == 5
    assert pattern_stats["pass_rate"] == 1.0
    assert pattern_stats["failing"] == 0
    assert pattern_stats["weighted_failures"] == 0.0


def test_measured_production_pattern_area_still_scores(tmp_path):
    """The exclusion marker must not swallow real production-area failures."""
    for area in ("editor", "viewer", "inspector", "shared", "toolbar"):
        _write_source(
            tmp_path, f"src/{area}/main.ts", "export const value = 1;\n"
        )
    _write_source(
        tmp_path,
        "src/editor/patterns.ts",
        "const a = useAutoSaveSettings<Config>();\n"
        "const b = usePersistentToolState<Config>();\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=_coupling_only_typescript_config(),
            options=PlanScanOptions(include_slow=False, profile="full"),
        )

    pattern_issues = [issue for issue in issues if issue["detector"] == "patterns"]
    assert len(pattern_issues) == 1
    assert pattern_issues[0]["file"] == "src/editor"
    assert "scoring_excluded" not in pattern_issues[0]
    assert potentials["patterns"] == 5

    scores = compute_dimension_scores(
        {issue["id"]: issue for issue in issues}, potentials
    )
    pattern_stats = scores["Code quality"]["detectors"]["patterns"]
    assert pattern_stats["potential"] == 5
    assert pattern_stats["pass_rate"] < 1.0
    assert pattern_stats["failing"] == 1
    assert pattern_stats["weighted_failures"] > 0.0
