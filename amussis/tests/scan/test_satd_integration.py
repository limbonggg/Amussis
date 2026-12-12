"""SATD end-to-end: scan fixture -> finding id + Code quality scoring."""

from __future__ import annotations

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._scoring.results.core import compute_dimension_scores
from amussis.engine.scan import PlanScanOptions, generate_issues
from amussis.languages.python import PythonConfig


def _write_fixture(tmp_path):
    (tmp_path / "mod.py").write_text(
        "# TODO: fix this\n"
        "def f():\n"
        "    return 1  # FIXME: also broken\n"
    )
    (tmp_path / "clean.py").write_text("def g():\n    return 2\n")


def test_scan_finding_has_satd_id_and_counts(tmp_path):
    _write_fixture(tmp_path)

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=PythonConfig(),
            options=PlanScanOptions(include_slow=False, profile="objective"),
        )

    satd = [i for i in issues if i["detector"] == "satd"]
    assert len(satd) == 1
    assert satd[0]["id"] == "satd::mod.py"
    assert satd[0]["file"] == "mod.py"
    assert satd[0]["detail"]["markers"] == {"TODO": 1, "FIXME": 1}
    assert satd[0]["detail"]["count"] == 2
    assert satd[0]["detail"]["line"] == 1
    assert satd[0]["tier"] == 4
    assert potentials["satd"] == 2


def test_satd_flows_into_code_quality_dimension(tmp_path):
    _write_fixture(tmp_path)

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=PythonConfig(),
            options=PlanScanOptions(include_slow=False, profile="objective"),
        )

    issues_by_id = {i["id"]: i for i in issues}
    scores = compute_dimension_scores(issues_by_id, potentials)
    code_quality = scores["Code quality"]

    assert "satd" in code_quality["detectors"]
    satd_stats = code_quality["detectors"]["satd"]
    assert satd_stats["failing"] == 1
    # One open high-confidence tier-4 finding: weight 1.0 out of the
    # 2-file potential (severity flows from catalog tier + confidence
    # through the existing pipeline; no per-detector weight table).
    assert satd_stats["weighted_failures"] == 1.0
    assert satd_stats["potential"] == 2
    assert code_quality["failing"] >= 1
