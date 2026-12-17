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
    assert potentials["patterns"] == 5

    scores = compute_dimension_scores(
        {issue["id"]: issue for issue in issues}, potentials
    )
    pattern_stats = scores["Code quality"]["detectors"]["patterns"]
    assert pattern_stats["potential"] == 5
    assert pattern_stats["pass_rate"] == 1.0
    assert pattern_stats["failing"] == 0
    assert pattern_stats["weighted_failures"] == 0.0
