"""`scan` must honour the configured review threshold in its narrative.

``cmd_scan`` built the narrative without the operator's config, so every
config-driven reminder silently ran on built-in defaults: setting
``review_max_age_days`` had no effect on the scan report.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from amussis.base.config import ConfigView

import pytest

import amussis.app.commands.scan.cmd as scan_cmd_mod
import amussis.intelligence.narrative.core as narrative_mod
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._state.schema import empty_state
from amussis.app.commands.scan.reporting.integrity_report import (
    show_post_scan_analysis,
)


def _state_with_review(age: timedelta) -> dict:
    state = empty_state()
    stamp = (datetime.now(UTC) - age).isoformat(timespec="seconds")
    state["review_cache"] = {"holistic": {"reviewed_at": stamp}}
    return state


def _reminder_types(narrative: dict) -> set[str]:
    reminders = narrative.get("reminders") or []
    return {reminder["type"] for reminder in reminders if isinstance(reminder, dict)}


def test_post_scan_narrative_honours_configured_threshold() -> None:
    diff = {"new": 0, "auto_resolved": 0, "reopened": 0, "chronic_reopeners": []}
    state = _state_with_review(timedelta(days=10))

    _warnings, stale_narrative = show_post_scan_analysis(
        diff,
        state,
        SimpleNamespace(name="python"),
        config=ConfigView.from_mapping({"review_max_age_days": 7}),
    )
    _warnings, default_narrative = show_post_scan_analysis(
        diff,
        state,
        SimpleNamespace(name="python"),
        config=ConfigView.from_mapping({"review_max_age_days": 30}),
    )

    assert "review_stale" in _reminder_types(stale_narrative)
    assert "review_stale" not in _reminder_types(default_narrative)


def test_cmd_scan_forwards_runtime_config_to_the_narrative(
    monkeypatch, tmp_path
) -> None:
    """The real call site must pass the config, not just accept one."""
    monkeypatch.chdir(tmp_path)
    diff = {"new": 0, "auto_resolved": 0, "reopened": 0, "chronic_reopeners": []}
    captured: dict[str, object] = {}

    class _FakeOrchestrator:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def generate(self):
            return [], {}, {}

        def merge(self, *_args, **_kwargs):
            return SimpleNamespace(
                diff=diff,
                prev_overall=0.0,
                prev_objective=0.0,
                prev_strict=0.0,
                prev_verified=0.0,
                prev_dim_scores=None,
                scope_disclosure=None,
            )

        def noise_snapshot(self):
            return SimpleNamespace(
                hidden_total=0,
                noise_budget=0,
                global_noise_budget=0,
                hidden_by_detector={},
            )

        def persist_reminders(self, narrative):
            captured["narrative"] = narrative

    state = _state_with_review(timedelta(days=10))
    runtime = SimpleNamespace(
        state=state,
        config={"ignore": [], "review_max_age_days": 7},
        settings=ConfigView.from_mapping({"ignore": [], "review_max_age_days": 7}),
        lang=SimpleNamespace(name="python"),
        lang_label=" (python)",
        profile="full",
        effective_include_slow=False,
        reset_subjective_count=0,
        changed_since_ref=None,
        scoped_files=None,
        coverage_warnings=[],
        args=SimpleNamespace(path=".", force_resolve=False),
        state_path=None,
        zone_overrides=None,
        coverage_failures=[],
    )

    monkeypatch.setattr(scan_cmd_mod, "prepare_scan_runtime", lambda _args: runtime)
    monkeypatch.setattr(scan_cmd_mod, "ScanOrchestrator", _FakeOrchestrator)
    monkeypatch.setattr(
        scan_cmd_mod.scan_preflight_mod, "scan_queue_preflight", lambda _args: None
    )
    for name in (
        "_print_scan_header",
        "_show_coverage_preflight",
        "_print_scan_complete_banner",
        "show_diff_summary",
        "show_score_delta",
        "_print_plan_workflow_nudge",
        "_show_scan_visibility",
        "show_scorecard_subjective_measures",
        "show_score_model_breakdown",
        "show_dimension_deltas",
        "write_query",
        "emit_scorecard_badge",
        "print_llm_summary",
    ):
        monkeypatch.setattr(scan_cmd_mod, name, lambda *a, **k: None)
    monkeypatch.setattr(
        scan_cmd_mod, "emit_scorecard_badge", lambda *a, **k: (None, None)
    )

    with runtime_scope(RuntimeContext(project_root=None)):
        scan_cmd_mod.cmd_scan(
            SimpleNamespace(path=".", by_language=False, force_resolve=False)
        )

    narrative = captured["narrative"]
    assert isinstance(narrative, dict)
    assert "review_stale" in _reminder_types(narrative)


@pytest.mark.parametrize("configured", [7, 30])
def test_narrative_threshold_follows_config(configured: int) -> None:
    diff = {"new": 0, "auto_resolved": 0, "reopened": 0, "chronic_reopeners": []}
    state = _state_with_review(timedelta(days=10))

    narrative = narrative_mod.compute_narrative(
        state,
        narrative_mod.NarrativeContext(
            diff=diff,
            lang="python",
            command="scan",
            config=ConfigView.from_mapping({"review_max_age_days": configured}),
        ),
    )

    assert ("review_stale" in _reminder_types(narrative)) is (configured == 7)
