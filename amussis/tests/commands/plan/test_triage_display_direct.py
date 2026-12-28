"""Direct coverage tests for triage display helpers."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import amussis.app.commands.plan.triage.display.dashboard as display_mod
import amussis.app.commands.plan.triage.display.layout as layout_mod
import amussis.app.commands.plan.triage.display.primitives as primitives_mod
import amussis.app.commands.plan.triage.display.rows as rows_mod
import amussis.engine.plan_triage as triage_mod
from amussis.tests.commands.plan._triage_display_test_support import (
    patch_display_helpers,
)


def test_print_stage_progress_shows_enrichment_gap(monkeypatch, capsys) -> None:
    patch_display_helpers(monkeypatch, primitives_mod)
    monkeypatch.setattr(primitives_mod, "unenriched_clusters", lambda _plan: [("cluster-a", ["steps"])])
    monkeypatch.setattr(primitives_mod, "manual_clusters_with_issues", lambda _plan: ["cluster-a"])

    display_mod.print_stage_progress({"observe": {}, "reflect": {}}, plan={"clusters": {}})

    out = capsys.readouterr().out
    assert "cluster(s) need enrichment" in out
    assert "cluster-a" in out

def test_print_stage_progress_surfaces_cluster_ops_since_reflect(monkeypatch, capsys) -> None:
    """Dashboard names the organize ops requirement before the gate hits it:
    1 op logged since reflect of a needed 3+ -> '2 more ... since reflect'."""
    patch_display_helpers(monkeypatch, primitives_mod)
    monkeypatch.setattr(primitives_mod, "unenriched_clusters", lambda _plan: [])
    monkeypatch.setattr(
        primitives_mod, "manual_clusters_with_issues", lambda _plan: ["cluster-a"]
    )
    plan = {
        "clusters": {},
        "execution_log": [
            {"timestamp": "2026-01-01T01:00:00Z", "action": "cluster_create"}
        ],
    }
    stages = {"reflect": {"timestamp": "2026-01-01T00:00:00Z"}}

    display_mod.print_stage_progress(stages, plan=plan)

    out = capsys.readouterr().out
    assert "2 more cluster op(s) since reflect" in out
    assert "need 3+" in out

def test_print_stage_progress_uses_plumbed_gate_manual_count(monkeypatch, capsys) -> None:
    """Gate parity: the dashboard must use the scoped/open-filtered manual
    count the organize gate enforces, not every manual cluster in the plan.
    Five unscoped manuals but a plumbed gate count of 1 -> need 3+, not 5+."""
    patch_display_helpers(monkeypatch, primitives_mod)
    monkeypatch.setattr(primitives_mod, "unenriched_clusters", lambda _plan: [])
    monkeypatch.setattr(
        primitives_mod,
        "manual_clusters_with_issues",
        lambda _plan: [f"historical-{i}" for i in range(5)],
    )
    plan = {
        "clusters": {},
        "execution_log": [
            {"timestamp": "2026-01-01T01:00:00Z", "action": "cluster_create"}
        ],
    }
    stages = {"reflect": {"timestamp": "2026-01-01T00:00:00Z"}}

    display_mod.print_stage_progress(stages, plan=plan, manual_cluster_count=1)

    out = capsys.readouterr().out
    assert "2 more cluster op(s) since reflect" in out
    assert "need 3+" in out
    assert "need 5+" not in out


def test_print_progress_reports_unclustered_issues(monkeypatch, capsys) -> None:
    patch_display_helpers(monkeypatch, display_mod)
    patch_display_helpers(monkeypatch, rows_mod, shorten_issue_ids=True)

    plan = {
        "clusters": {
            "cluster-a": {
                "issue_ids": ["review::aaa111"],
                "description": "desc",
                "action_steps": ["step 1"],
                "auto": False,
            }
        }
    }
    open_issues = {
        "review::aaa111": {"summary": "clustered", "detail": {"dimension": "design"}},
        "review::bbb222": {"summary": "unclustered", "detail": {"dimension": "tests"}},
    }

    display_mod.print_progress(plan, open_issues)

    out = capsys.readouterr().out
    assert "1 issues not yet in a cluster" in out
    assert "[bbb222] [tests] unclustered" in out
    assert "Current clusters:" in out


def _stub_si(*, new_since_last=None, resolved_since_last=None, **kwargs):
    """Build a minimal triage-input stub for layout tests."""
    return SimpleNamespace(
        new_since_last=new_since_last or set(),
        resolved_since_last=resolved_since_last or {},
        review_issues=kwargs.get("review_issues", {}),
        existing_clusters=[],
    )


def _stub_snapshot(*, triage_has_run=False, is_triage_stale=False, current_stage=None, blocked_reason=None, next_command=None):
    progress = SimpleNamespace(
        current_stage=current_stage,
        blocked_reason=blocked_reason,
        next_command=next_command,
    )
    return SimpleNamespace(
        triage_has_run=triage_has_run,
        is_triage_stale=is_triage_stale,
        progress=progress,
        new_since_triage_ids=set(),
    )


def test_action_guidance_shows_execution_after_completion(monkeypatch, capsys) -> None:
    """After triage completion (empty stages, triaged_ids present, no new issues),
    guidance should say 'Triage complete' not 'start with observe'."""
    patch_display_helpers(monkeypatch, layout_mod)

    stages: dict = {}
    meta = {
        "triaged_ids": ["review::aaa111", "review::bbb222"],
        "triage_stages": {},
    }
    si = _stub_si()
    plan: dict = {"clusters": {}, "queue_order": []}

    layout_mod.print_action_guidance(
        stages,
        meta,
        si,
        plan,
        snapshot=_stub_snapshot(triage_has_run=True),
    )

    out = capsys.readouterr().out
    assert "Triage complete" in out
    assert "amussis next" in out
    assert "observe" not in out.lower() or "observe" not in out


def test_action_guidance_shows_observe_when_never_triaged(monkeypatch, capsys) -> None:
    """When triaged_ids is absent (never triaged), should show observe guidance."""
    patch_display_helpers(monkeypatch, layout_mod)

    stages: dict = {}
    meta: dict = {}
    si = _stub_si()
    plan: dict = {"clusters": {}, "queue_order": []}

    layout_mod.print_action_guidance(
        stages,
        meta,
        si,
        plan,
        snapshot=_stub_snapshot(),
    )

    out = capsys.readouterr().out
    assert "Triage complete" not in out
    assert "Next step" in out


def test_action_guidance_shows_retriage_when_new_issues(monkeypatch, capsys) -> None:
    """When triage completed but new issues appeared, should NOT short-circuit
    to 'complete' — should show two-paths or observe guidance."""
    patch_display_helpers(monkeypatch, layout_mod)

    stages: dict = {}
    meta = {
        "triaged_ids": ["review::aaa111"],
        "triage_stages": {},
    }
    si = _stub_si(new_since_last={"review::new123"})
    plan: dict = {"clusters": {}, "queue_order": []}

    layout_mod.print_action_guidance(
        stages,
        meta,
        si,
        plan,
        snapshot=_stub_snapshot(triage_has_run=True, is_triage_stale=True),
    )

    out = capsys.readouterr().out
    assert "Triage complete" not in out


def test_action_guidance_shows_resolved_count_after_completion(monkeypatch, capsys) -> None:
    """Post-completion with only resolutions should mention resolved count."""
    patch_display_helpers(monkeypatch, layout_mod)

    stages: dict = {}
    meta = {
        "triaged_ids": ["review::aaa111", "review::old1", "review::old2"],
        "triage_stages": {},
    }
    si = _stub_si(resolved_since_last={"review::old1": {}, "review::old2": {}})
    plan: dict = {"clusters": {}, "queue_order": []}

    layout_mod.print_action_guidance(
        stages,
        meta,
        si,
        plan,
        snapshot=_stub_snapshot(triage_has_run=True),
    )

    out = capsys.readouterr().out
    assert "Triage complete" in out
    assert "2 issue(s) resolved" in out


def test_triage_phase_banner_reports_recovery_gap() -> None:
    plan = {
        "queue_order": [],
        "epic_triage_meta": {
            "active_triage_issue_ids": ["review::a", "review::b", "review::c"],
        },
    }
    state = {
        "issues": {
            "review::a": {"status": "open", "detector": "review"},
            "review::b": {"status": "open", "detector": "review"},
            "review::c": {"status": "open", "detector": "review"},
        }
    }

    banner = triage_mod.triage_phase_banner(plan, state=state)

    assert "TRIAGE RECOVERY NEEDED" in banner
    assert "3 review work item(s)" in banner


def test_action_guidance_blocks_enrich_until_organize_confirmed(monkeypatch, capsys) -> None:
    patch_display_helpers(monkeypatch, layout_mod)

    stages = {
        "strategize": {"report": "strategize", "confirmed_at": "2026-03-12T11:00:00Z"},
        "observe": {"report": "observe", "confirmed_at": "2026-03-12T12:00:00Z"},
        "reflect": {"report": "reflect", "confirmed_at": "2026-03-12T12:05:00Z"},
        "organize": {"report": "organize"},
    }
    meta = {"triaged_ids": ["review::aaa111"], "triage_stages": stages}
    si = _stub_si()
    plan = {
        "clusters": {},
        "queue_order": ["triage::enrich"],
        "epic_triage_meta": meta,
    }

    layout_mod.print_action_guidance(
        stages,
        meta,
        si,
        plan,
        snapshot=triage_mod.build_triage_snapshot(plan, {"issues": {}}),
    )

    out = capsys.readouterr().out
    assert "blocked until Defer contradictions, cluster, & prioritize is confirmed" in out
    assert "amussis plan triage --confirm organize" in out


def test_cluster_ops_window_starts_at_first_reflect_record() -> None:
    """Re-recording reflect must not reset the organize ops window.
    Cluster ops logged after the first reflect record still count even when
    a later reflect re-record bumped the stage timestamp."""
    from amussis.app.commands.plan.triage.validation.organize_rendering import (
        _cluster_ops_since_reflect,
    )

    plan = {
        "execution_log": [
            {"timestamp": "2026-01-01T01:00:00Z", "action": "cluster_create"},
            {"timestamp": "2026-01-01T02:00:00Z", "action": "cluster_add"},
            {"timestamp": "2026-01-01T03:00:00Z", "action": "cluster_update"},
        ],
    }
    stages = {
        "reflect": {
            "timestamp": "2026-01-02T00:00:00Z",
            "first_recorded_at": "2026-01-01T00:00:00Z",
        }
    }

    assert _cluster_ops_since_reflect(plan, stages, 1) == (3, 3)


def _dispositioned_display_plan() -> dict:
    return {
        "queue_order": [
            "review::test.py::abc12345",
            "review::test.py::def45678",
        ],
        "clusters": {
            "fix-naming": {
                "auto": False,
                "issue_ids": ["review::test.py::abc12345"],
                "description": "Fix naming.",
                "action_steps": [{"step": "fix"}],
            }
        },
        # Explicit operator false-positive skip: a final disposition.
        # (A bare triage_observe_auto verdict is pending and would
        # correctly read as outstanding, not dispositioned.)
        "skipped": {
            "review::test.py::def45678": {
                "issue_id": "review::test.py::def45678",
                "kind": "false_positive",
                "reason": "exaggerated",
            }
        },
    }


def _dispositioned_open_issues() -> dict:
    return {
        "review::test.py::abc12345": {
            "summary": "genuine naming issue",
            "detail": {"dimension": "naming"},
        },
        "review::test.py::def45678": {
            "summary": "exaggerated naming issue",
            "detail": {"dimension": "naming"},
        },
    }


def test_dashboard_progress_shows_dispositioned_not_unclustered_list(
    monkeypatch, capsys
) -> None:
    """Display: 1 clustered + 1 explicitly skipped must read as
    fully dispositioned, with no yellow 'not yet in a cluster' list."""
    patch_display_helpers(monkeypatch, display_mod)

    display_mod.print_progress(
        _dispositioned_display_plan(), _dispositioned_open_issues()
    )

    out = capsys.readouterr().out
    assert "All 2/2 issues are dispositioned." in out
    assert "not yet in a cluster" not in out


def test_progress_rendering_shows_dispositioned_not_unclustered_list(
    monkeypatch, capsys
) -> None:
    """Progress twin of the dashboard surface above."""
    import amussis.app.commands.plan.triage.display.progress as progress_mod

    patch_display_helpers(monkeypatch, progress_mod)

    progress_mod._print_progress(
        _dispositioned_display_plan(), _dispositioned_open_issues()
    )

    out = capsys.readouterr().out
    assert "All 2/2 issues are dispositioned." in out
    assert "not yet in a cluster" not in out


def test_layout_coverage_labels_skips_as_dispositioned(monkeypatch, capsys) -> None:
    """Coverage line must not claim skipped issues are 'in clusters'."""
    patch_display_helpers(monkeypatch, layout_mod)
    state = {
        "issues": {
            "review::test.py::abc12345": {"status": "open", "detector": "review"},
            "review::test.py::def45678": {"status": "open", "detector": "review"},
        }
    }

    layout_mod.show_plan_summary(_dispositioned_display_plan(), state)

    out = capsys.readouterr().out
    assert "Coverage: 2/2 dispositioned (100%)" in out
    assert "in clusters" not in out

def _find_progress_triage_coverage_fn(progress_mod):
    source_fns = [
        obj
        for _name, obj in inspect.getmembers(progress_mod, inspect.isfunction)
        if obj.__module__ == progress_mod.__name__
    ]
    for fn in source_fns:
        try:
            if "triage_coverage(plan" in inspect.getsource(fn):
                return fn
        except OSError:
            continue
    return None


def _progress_fn_kwargs(
    sig: inspect.Signature, plan: dict, open_issues: dict
) -> dict[str, object]:
    kwargs: dict[str, object] = {}
    for name in sig.parameters:
        if name == "plan":
            kwargs[name] = plan
        elif name in ("open_issues", "issues"):
            kwargs[name] = open_issues
        elif name in ("unclustered", "unclustered_ids"):
            kwargs[name] = []
        elif name == "colorize":
            kwargs[name] = lambda text, *_a, **_k: text
        elif name == "clusters":
            kwargs[name] = plan["clusters"]
    return kwargs


def _invoke_progress_fn(
    target, sig: inspect.Signature, kwargs: dict[str, object]
) -> None:
    try:
        target(**kwargs)
    except TypeError:
        raise AssertionError(f"pin cannot drive {target.__name__}{sig}")


def test_progress_dispositioned_counts_finally_skipped_in_denominator(monkeypatch, capsys) -> None:
    """Roast-pinned: the progress twin surface must pass open_review_ids —
    skipped issues leave queue_order, so a queue-derived denominator
    contradicts the skipped-inclusive numerator."""
    from amussis.app.commands.plan.triage.display import progress as progress_mod

    review_a = "review::src/a.py::dim_a"
    review_b = "review::src/b.py::dim_b"
    plan = {
        "queue_order": [review_a],  # review_b left the queue when skipped
        "skipped": {review_b: {"note": "x" * 90, "kind": "permanent"}},
        "clusters": {"c1": {"issue_ids": [review_a], "action_steps": []}},
    }
    open_issues = {
        review_a: {"summary": "a", "detail": {"dimension": "d"}},
        review_b: {"summary": "b", "detail": {"dimension": "d"}},
    }
    progress_mod._print_unclustered_or_complete = getattr(
        progress_mod, "_print_unclustered_or_complete", None
    )
    # drive the actual branch: no unclustered, open issues present
    progress_mod.print_organize_result = getattr(progress_mod, "print_organize_result", None)
    # call the internal helper directly through the public surface:
    # the dispositioned line prints when unclustered is empty
    printed = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: printed.append(" ".join(str(x) for x in a)))
    # locate the exact function containing the triage_coverage call
    target = _find_progress_triage_coverage_fn(progress_mod)
    assert target is not None, "no progress fn calls triage_coverage"
    sig = inspect.signature(target)
    kwargs = _progress_fn_kwargs(sig, plan, open_issues)
    _invoke_progress_fn(target, sig, kwargs)
    text = "\n".join(printed)
    assert "2/2" in text, f"expected 2/2 dispositioned in output, got: {text[:200]}"

