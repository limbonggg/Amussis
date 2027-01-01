"""Shared merge-scan stubs for scan workflow tests."""

from __future__ import annotations

from pathlib import Path

from amussis.app.commands.scan import workflow_reporting


def fake_merge_scan_result() -> dict:
    """Return the zeroed merge summary shape used by scan workflow stubs."""
    return {
        "new": 0,
        "auto_resolved": 0,
        "reopened": 0,
        "total_current": 0,
        "suspect_detectors": [],
        "chronic_reopeners": [],
        "skipped_other_lang": 0,
        "resolved_out_of_scope": 0,
        "ignored": 0,
        "ignore_patterns": 0,
        "raw_issues": 0,
        "suppressed_pct": 0.0,
    }


def stub_merge_scan_workflow(
    monkeypatch,
    runtime,
    *,
    captured: dict | None = None,
    rel: str | None = None,
) -> None:
    """Patch workflow_reporting so ``merge_scan_results`` runs without I/O."""

    def fake_merge_scan(state, issues, options=None):
        if captured is not None:
            captured["options"] = options
        return fake_merge_scan_result()

    patches: tuple[tuple[str, object], ...] = (
        ("merge_scan", fake_merge_scan),
        ("mutate_state", lambda fn, path=None, **kwargs: fn(runtime.state)),
        ("save_state", lambda *args, **kwargs: None),
        ("_reconcile_plan_post_scan", lambda rt: None),
        ("get_exclusions", lambda: ()),
        ("get_project_root", lambda: Path("/tmp/project")),
        ("load_scan_false_positive_skip_ids", lambda path: frozenset()),
    )
    for attr, replacement in patches:
        monkeypatch.setattr(workflow_reporting, attr, replacement)
    monkeypatch.setattr(
        workflow_reporting,
        "rel",
        (lambda p: rel) if rel is not None else (lambda p: Path(p).as_posix()),
    )
