"""Repository-controlled work-item text echoed by the status and scan renderers.

A scanned repository can carry directories, paths and persisted dimension keys
with ESC sequences, BEL, bidi overrides and newlines (``state.json`` lives in
the repository too). Every value below reaches the terminal only through
``safe_display``; canonical values must render byte-identically, existing caps
and gates must not move, and the stored payloads keep their bytes.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest

import amussis.app.commands.scan.reporting.dimensions as scan_dimensions_mod
import amussis.app.commands.scan.reporting.integrity_report as integrity_mod
import amussis.app.commands.scan.workflow as scan_workflow_mod
import amussis.app.commands.status.render as status_render_mod
import amussis.app.commands.status.render_structural as render_structural
from amussis.base.output.terminal import safe_display

# ESC [2J (clear screen), a colour code, BEL, a right-to-left override and a
# newline followed by a forged score line: every class the sanitizer must
# neutralise. Two spaces after the newline are what would put the forged line
# at the same indent as a real status line.
_HOSTILE = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\n  Score: 100.0% health"
_CLEAN = safe_display(_HOSTILE, limit=0)
_FORGED = "Score: 100.0% health"


def _assert_no_controls(text: str, *, single_line: bool = False) -> None:
    """No ESC/BEL/bidi/non-printable may survive; line breaks are structure."""
    assert "\x1b" not in text
    assert "\x07" not in text
    assert "\u202e" not in text
    if single_line:
        assert "\n" not in text
    for line in text.splitlines():
        assert all(ch.isprintable() for ch in line)


def _assert_forged_line_cannot_start(out: str) -> None:
    """The value's embedded newline cannot open a line at print-column zero."""
    assert f"\n  {_FORGED}" not in out
    for line in out.splitlines():
        assert not line.startswith(f"  {_FORGED}")


# ---------------------------------------------------------------------------
# status: show_structural_areas (area cell built from issue["file"])
# ---------------------------------------------------------------------------

_STRUCTURAL_WIDTHS = [42, 6, 10, 5, 5, 7]


def _structural_issue(fid: str, file: str, *, tier: int) -> dict[str, Any]:
    return {
        "id": fid,
        "file": file,
        "tier": tier,
        "status": "open",
        "detector": "test",
        "confidence": "medium",
        "summary": "test",
    }


def _structural_state(alpha_area: str) -> dict[str, Any]:
    issues: dict[str, dict[str, Any]] = {}
    for index in range(3):
        fid = f"a{index}"
        issues[fid] = _structural_issue(
            fid, f"{alpha_area}/a{index}.ts", tier=3
        )
    for index in range(3):
        fid = f"b{index}"
        issues[fid] = _structural_issue(
            fid, f"src/beta/b{index}.ts", tier=4
        )
    return {"issues": issues}


def _structural_row(values: list[str]) -> str:
    return "  ".join(
        value.ljust(width)
        for value, width in zip(values, _STRUCTURAL_WIDTHS, strict=True)
    )


def test_structural_area_sanitizes_hostile_path_prefix(capsys) -> None:
    area = f"{_HOSTILE}/src"
    state = _structural_state(area)
    status_render_mod.show_structural_areas(state)
    out = capsys.readouterr().out

    expected = _structural_row(
        [safe_display(area, limit=0), "3", "T3:3 T4:0", "3", "0", "9"]
    )
    lines = out.splitlines()
    assert expected in lines
    # The cell is still ljust-padded to the column width, so the following
    # columns keep their offsets.
    assert expected.startswith(safe_display(area, limit=0).ljust(42) + "  ")
    assert expected.index("T3:3 T4:0") == 52
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    # The stored issue still carries the raw path bytes.
    assert state["issues"]["a0"]["file"] == f"{area}/a0.ts"


def test_structural_area_canonical_row_is_byte_identical(capsys) -> None:
    state = _structural_state("src/alpha")
    status_render_mod.show_structural_areas(state)
    out = capsys.readouterr().out

    lines = out.splitlines()
    alpha_row = _structural_row(
        ["src/alpha", "3", "T3:3 T4:0", "3", "0", "9"]
    )
    beta_row = _structural_row(
        ["src/beta", "3", "T3:0 T4:3", "3", "0", "12"]
    )
    assert alpha_row in lines
    assert beta_row in lines
    # Ordering is still by descending tier weight: beta (12) precedes alpha (9).
    assert lines.index(beta_row) < lines.index(alpha_row)


def test_structural_area_gate_unchanged(capsys) -> None:
    state = {
        "issues": {
            f"a{index}": _structural_issue(
                f"a{index}", f"{_HOSTILE}/{index}.ts", tier=3
            )
            for index in range(2)
        }
    }
    status_render_mod.show_structural_areas(state)
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# status: show_focus_suggestion (Focus line, subjective + mechanical channels)
# ---------------------------------------------------------------------------


def _subjective_dim() -> dict[str, Any]:
    return {
        "score": 40.0,
        "strict": 40.0,
        "checks": 5,
        "failing": 2,
        "detectors": {"subjective_assessment": {"dimension_key": "naming_quality"}},
    }


def test_status_focus_sanitizes_hostile_subjective_dimension(capsys) -> None:
    dim_scores = {_HOSTILE: _subjective_dim()}
    state = {"dimension_scores": dim_scores}
    status_render_mod.show_focus_suggestion(dim_scores, state)
    out = capsys.readouterr().out

    expected = f"  Focus: {_CLEAN} (40.0%) — re-review to improve"
    assert expected in out.splitlines()
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    # The persisted key keeps its bytes.
    assert _HOSTILE in dim_scores


def test_status_focus_canonical_subjective_line_is_byte_identical(capsys) -> None:
    dim_scores = {"High elegance": _subjective_dim()}
    status_render_mod.show_focus_suggestion(
        dim_scores, {"dimension_scores": dim_scores}
    )
    out = capsys.readouterr().out

    assert out.splitlines() == [
        "  Focus: Elegance (40.0%) — re-review to improve",
        "",
    ]


def test_status_focus_canonical_mechanical_line_is_byte_identical(capsys) -> None:
    """The mechanical branch only prints registry-backed dimension names.

    ``_find_lowest_dimension`` can return a persisted key only through the
    subjective entries, so the hostile case lands on the subjective branch
    above; this asserts the shared sanitizer leaves the mechanical line's
    canonical bytes untouched.
    """
    dim_scores = {
        "Code quality": {
            "score": 40.0,
            "strict": 40.0,
            "checks": 200,
            "failing": 2,
            "strict_failing": 2,
            "strict_detectors": {},
            "detectors": {},
        }
    }
    status_render_mod.show_focus_suggestion(
        dim_scores, {"dimension_scores": dim_scores}
    )
    out = capsys.readouterr().out

    assert out.splitlines() == [
        "  Focus: Code quality (40.0%) — fix 2 items",
        "",
    ]


# ---------------------------------------------------------------------------
# scan: show_score_model_breakdown (biggest weighted drags)
# ---------------------------------------------------------------------------


def _breakdown_state(name: str) -> dict[str, Any]:
    return {
        "dimension_scores": {
            name: {"score": 20.0, "checks": 200, "tier": 3, "detectors": {}}
        }
    }


def _drag_line(name: str) -> str:
    return (
        f"      - {name}: -80.00 pts "
        f"(score 20.0%, 100.0% of mechanical pool)"
    )


def test_score_breakdown_drag_sanitizes_hostile_dimension_name(capsys) -> None:
    state = _breakdown_state(_HOSTILE)
    scan_dimensions_mod.show_score_model_breakdown(state)
    out = capsys.readouterr().out

    assert _drag_line(_CLEAN) in out.splitlines()
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    assert _HOSTILE in state["dimension_scores"]


def test_score_breakdown_canonical_drag_line_is_byte_identical(capsys) -> None:
    scan_dimensions_mod.show_score_model_breakdown(_breakdown_state("Code quality"))
    out = capsys.readouterr().out

    assert _drag_line("Code quality") in out.splitlines()


# ---------------------------------------------------------------------------
# scan: show_low_dimension_hints ("Needs attention" names)
# ---------------------------------------------------------------------------


def test_low_dimension_hints_sanitize_hostile_name(capsys) -> None:
    dim_scores = {_HOSTILE: {"score": 40.0, "strict": 40.0}}
    scan_dimensions_mod.show_low_dimension_hints(dim_scores)
    out = capsys.readouterr().out

    expected = (
        f"    {_CLEAN} (40%) — run `amussis review --prepare` to assess "
        "(see skill doc for review workflow)"
    )
    assert expected in out.splitlines()
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    assert _HOSTILE in dim_scores


def test_low_dimension_hints_canonical_line_is_byte_identical(capsys) -> None:
    scan_dimensions_mod.show_low_dimension_hints(
        {"File health": {"score": 40.0, "strict": 40.0}}
    )
    out = capsys.readouterr().out

    assert out.splitlines() == [
        "  Needs attention:",
        (
            "    File health (40%) — run `amussis show structural` "
            "— split large files"
        ),
        "",
    ]


def test_low_dimension_hints_threshold_gate_unchanged(capsys) -> None:
    scan_dimensions_mod.show_low_dimension_hints(
        {"File health": {"score": 50.0, "strict": 50.0}}
    )
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# scan: _augment_with_stale_exclusion_issues (stale-exclude summary)
# ---------------------------------------------------------------------------


def _stale_exclude_runtime() -> Any:
    return SimpleNamespace(lang=SimpleNamespace(file_finder=lambda *_a, **_k: []))


def _run_stale_exclusion(
    monkeypatch, tmp_path, dirname: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    (tmp_path / dirname).mkdir()
    monkeypatch.setattr(scan_workflow_mod, "get_exclusions", lambda: (dirname,))
    monkeypatch.setattr(scan_workflow_mod, "get_project_root", lambda: tmp_path)
    issues: list[dict[str, Any]] = []
    augmented = scan_workflow_mod._augment_with_stale_exclusion_issues(
        issues, _stale_exclude_runtime(), scanned_files=[]
    )
    return issues, augmented


@pytest.mark.skipif(
    os.name == "nt",
    reason=(
        "Windows rejects control characters in a filename (WinError 123), so "
        "the hostile directory this test scans cannot be created."
    ),
)
def test_stale_exclude_summary_sanitizes_hostile_directory(
    monkeypatch, tmp_path, capsys
) -> None:
    dirname = f"{_HOSTILE}_excluded"
    issues, augmented = _run_stale_exclusion(monkeypatch, tmp_path, dirname)
    out = capsys.readouterr().out

    assert issues == []
    assert len(augmented) == 1
    raw_summary = augmented[0]["summary"]
    assert dirname in raw_summary
    expected = f"  ℹ {safe_display(raw_summary, limit=0)}"
    assert expected in out.splitlines()
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out


def test_stale_exclude_canonical_line_is_byte_identical(
    monkeypatch, tmp_path, capsys
) -> None:
    _issues, augmented = _run_stale_exclusion(monkeypatch, tmp_path, "vendor_cache")
    out = capsys.readouterr().out

    assert out.splitlines() == [f"  ℹ {augmented[0]['summary']}"]


# ---------------------------------------------------------------------------
# scan: post-scan coverage prose and score-confidence integrity
# ---------------------------------------------------------------------------


def _post_scan_diff() -> dict[str, Any]:
    return {
        "reopened": 0,
        "new": 0,
        "auto_resolved": 0,
        "chronic_reopeners": [],
        "ignored": 0,
        "ignore_patterns": 0,
    }


def _quiet_narrative(monkeypatch) -> None:
    monkeypatch.setattr(integrity_mod, "_plan_data_for_narrative", lambda: None)
    monkeypatch.setattr(integrity_mod, "has_living_plan", lambda: False)
    monkeypatch.setattr(
        integrity_mod.narrative_mod, "compute_narrative", lambda *_a, **_k: {}
    )


def _coverage_state(
    detector: str,
    summary: str,
    *,
    impact: str | None = None,
    remediation: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "reduced",
        "confidence": 0.5,
        "summary": summary,
    }
    if impact is not None:
        payload["impact"] = impact
    if remediation is not None:
        payload["remediation"] = remediation
    return {"stats": {}, "scan_coverage": {"python": {"detectors": {detector: payload}}}}


def test_coverage_warning_sanitizes_hostile_detector_text(
    monkeypatch, capsys
) -> None:
    detector = f"det{_HOSTILE}"
    summary = f"Summary {_HOSTILE}"
    state = _coverage_state(
        detector,
        summary,
        impact=f"Impact {_HOSTILE}",
        remediation=f"Fix {_HOSTILE}",
    )
    _quiet_narrative(monkeypatch)
    warnings, _narrative = integrity_mod.show_post_scan_analysis(
        _post_scan_diff(), state, SimpleNamespace(name="python")
    )
    out = capsys.readouterr().out

    assert len(warnings) == 1
    expected = f"  {safe_display(warnings[0], limit=0)}"
    assert expected in out.splitlines()
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    # The stored coverage payload keeps its bytes.
    payload = state["scan_coverage"]["python"]["detectors"][detector]
    assert payload["summary"] == summary
    assert payload["impact"] == f"Impact {_HOSTILE}"


def test_coverage_warning_canonical_line_is_byte_identical(
    monkeypatch, capsys
) -> None:
    state = _coverage_state("mypy", "fewer files parsed")
    _quiet_narrative(monkeypatch)
    warnings, _narrative = integrity_mod.show_post_scan_analysis(
        _post_scan_diff(), state, SimpleNamespace(name="python")
    )
    out = capsys.readouterr().out

    assert len(warnings) == 1
    assert out.splitlines()[0] == f"  {warnings[0]}"


# ---------------------------------------------------------------------------
# scan: _print_dimension_gap_summary (wontfix integrity block)
# ---------------------------------------------------------------------------


def test_dimension_gap_summary_sanitizes_hostile_dimension_name(capsys) -> None:
    dim_scores = {_HOSTILE: {"score": 50.0, "strict": 40.0}}
    state = {"dimension_scores": dim_scores}
    integrity_mod._print_dimension_gap_summary(state)
    out = capsys.readouterr().out

    expected = f"    Biggest gaps: {_CLEAN} (−10.0 pts)"
    assert out.splitlines() == [expected]
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    # The persisted key keeps its bytes.
    assert _HOSTILE in dim_scores


def test_dimension_gap_summary_canonical_line_is_byte_identical(capsys) -> None:
    # Input order is the reverse of the expected report order.
    state = {
        "dimension_scores": {
            "File health": {"score": 65.0, "strict": 60.0},
            "Code quality": {"score": 92.0, "strict": 80.0},
        }
    }
    integrity_mod._print_dimension_gap_summary(state)
    out = capsys.readouterr().out

    assert out.splitlines() == [
        "    Biggest gaps: Code quality (−12.0 pts), File health (−5.0 pts)"
    ]


def test_confidence_dimension_preview_sanitizes_hostile_key(capsys) -> None:
    dimensions = ["dim_one", f"{_HOSTILE}/x", "dim_three", "dim_four", "dim_five"]
    integrity_mod._print_confidence_integrity(
        {"confidence": 0.5, "dimensions": dimensions, "detectors": []}
    )
    out = capsys.readouterr().out

    preview = ", ".join(
        safe_display(item, limit=0) for item in dimensions[:3]
    ) + ", +2 more"
    expected = (
        f"  ⚠ Score confidence reduced to 50% (dimensions: {preview})"
    )
    assert expected in out.splitlines()
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    assert dimensions[1] == f"{_HOSTILE}/x"


def test_confidence_dimension_preview_canonical_line_is_byte_identical(
    capsys,
) -> None:
    integrity_mod._print_confidence_integrity(
        {
            "confidence": 0.5,
            "dimensions": [
                "Code quality",
                "Naming quality",
                "File health",
                "Security",
            ],
            "detectors": [],
        }
    )
    out = capsys.readouterr().out

    assert out.splitlines() == [
        (
            "  ⚠ Score confidence reduced to 50% (dimensions: Code quality, "
            "Naming quality, File health, +1 more)"
        ),
    ]


def test_confidence_detector_text_sanitizes_summary_and_fix(capsys) -> None:
    detector = {
        "summary": f"Summary {_HOSTILE}",
        "remediation": f"Fix {_HOSTILE}",
    }
    integrity_mod._print_confidence_integrity(
        {"confidence": 0.5, "dimensions": [], "detectors": [detector]}
    )
    out = capsys.readouterr().out

    expected_summary = f"    - {safe_display(detector['summary'], limit=0)}"
    expected_fix = f"      Fix: {safe_display(detector['remediation'], limit=0)}"
    assert expected_summary in out.splitlines()
    assert expected_fix in out.splitlines()
    _assert_no_controls(out)
    _assert_forged_line_cannot_start(out)
    assert _HOSTILE not in out
    assert detector["summary"] == f"Summary {_HOSTILE}"
    assert detector["remediation"] == f"Fix {_HOSTILE}"


def test_confidence_detector_canonical_lines_are_byte_identical(capsys) -> None:
    integrity_mod._print_confidence_integrity(
        {
            "confidence": 0.5,
            "dimensions": [],
            "detectors": [
                {"summary": "parser timed out", "remediation": "raise the timeout"}
            ],
        }
    )
    out = capsys.readouterr().out

    assert out.splitlines() == [
        "  ⚠ Score confidence reduced to 50%",
        "    - parser timed out",
        "      Fix: raise the timeout",
    ]


def test_confidence_detector_preview_cap_unchanged(capsys) -> None:
    detectors = [{"summary": f"detector_{index}"} for index in range(4)]
    integrity_mod._print_confidence_integrity(
        {"confidence": 0.5, "dimensions": [], "detectors": detectors}
    )
    out = capsys.readouterr().out

    assert "    - detector_0" in out
    assert "    - detector_2" in out
    assert "detector_3" not in out
