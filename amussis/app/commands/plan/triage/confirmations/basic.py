"""Basic triage stage confirmation handlers (observe/reflect + attestation parsing)."""

from __future__ import annotations

import argparse
import re
from typing import NoReturn

from amussis.base.coercions import coerce_count, coerce_mapping, coerce_sequence
from amussis.base.output.terminal import colorize, safe_block, safe_display
from amussis.base.output.agent_guidance import print_agent_guidance
from ..diagnostics import Diagnostic
from amussis.engine.plan_triage import (
    clear_protected_triage_artifacts,
)

from amussis.engine.plan_triage import require_readable_protection
from ..display.rows import recurring_pattern_lines
from ..services import TriageServices, default_triage_services
from amussis.engine.plan_triage import TriageStages
from .shared import (
    StageConfirmationRequest,
    ensure_stage_is_confirmable,
    finalize_stage_confirmation,
)
from ..validation.refusals import refuse_blocked

_AUTO_SKIP_VERDICTS = frozenset({"false positive", "exaggerated"})


def _find_referenced_names(text: str, names: list[str] | None) -> list[str]:
    if not names:
        return []
    return [
        name for name in names
        if name.lower().replace("_", " ") in text or name.lower() in text
    ]


def _validate_observe_attestation(text: str, dimensions: list[str] | None) -> Diagnostic | None:
    found = _find_referenced_names(text, dimensions)
    if found or not dimensions:
        return None
    dim_list = ", ".join(dimensions[:6])
    return Diagnostic.from_template(
        "Attestation must reference at least one dimension from the summary. "
        "Mention one of: {dim_list}",
        dim_list=dim_list,
    )


def _validate_reflect_attestation(
    text: str,
    *,
    dimensions: list[str] | None,
    cluster_names: list[str] | None,
) -> Diagnostic | None:
    refs = _find_referenced_names(text, dimensions) + _find_referenced_names(text, cluster_names)
    if refs or not (dimensions or cluster_names):
        return None
    dim_list = ", ".join((dimensions or [])[:6])
    cluster_list = ", ".join((cluster_names or [])[:6]) if cluster_names else "(none yet)"
    return Diagnostic.from_template(
        "Attestation must reference at least one dimension or cluster name.\n"
        "  Valid dimensions: {dim_list}\n"
        "  Valid clusters: {cluster_list}",
        dim_list=dim_list,
        cluster_list=cluster_list,
    )


def _validate_cluster_attestation(
    text: str,
    *,
    cluster_names: list[str] | None,
    action: str,
) -> Diagnostic | None:
    found = _find_referenced_names(text, cluster_names)
    if found or not cluster_names:
        return None
    names = ", ".join(cluster_names[:6])
    return Diagnostic.from_template(
        "Attestation must reference at least one cluster you {action}. "
        "Mention one of: {names}",
        action=action,
        names=names,
    )


def validate_attestation(
    attestation: str,
    stage: str,
    *,
    dimensions: list[str] | None = None,
    cluster_names: list[str] | None = None,
) -> str | None:
    """Return the raw attestation error if validation fails."""
    diagnostic = validate_attestation_diagnostic(
        attestation,
        stage,
        dimensions=dimensions,
        cluster_names=cluster_names,
    )
    return diagnostic.raw if diagnostic is not None else None

def validate_attestation_diagnostic(
    attestation: str,
    stage: str,
    *,
    dimensions: list[str] | None = None,
    cluster_names: list[str] | None = None,
) -> Diagnostic | None:
    """Return the raw/display attestation error if validation fails."""
    text = attestation.lower()
    validators = {
        "observe": lambda: _validate_observe_attestation(text, dimensions),
        "reflect": lambda: _validate_reflect_attestation(
            text,
            dimensions=dimensions,
            cluster_names=cluster_names,
        ),
        "organize": lambda: _validate_cluster_attestation(
            text,
            cluster_names=cluster_names,
            action="organized",
        ),
        "enrich": lambda: _validate_cluster_attestation(
            text,
            cluster_names=cluster_names,
            action="enriched",
        ),
        "sense-check": lambda: _validate_cluster_attestation(
            text,
            cluster_names=cluster_names,
            action="sense-checked",
        ),
    }
    validator = validators.get(stage)
    return validator() if validator is not None else None


def _observe_auto_skip_entry(
    issue_id: str, verdict: str, disp: dict, created_at: str
) -> dict:
    return {
        "issue_id": issue_id,
        "kind": "triage_observe_auto",
        "reason": verdict,
        "note": disp.get("verdict_reasoning", ""),
        "created_at": created_at,
        "skipped_at_scan": 0,
    }


def _mark_observe_auto_disposition(disp: dict, verdict: str) -> None:
    disp["decision"] = "skip"
    disp["target"] = verdict
    disp["decision_source"] = "observe_auto"


def _auto_skipped_ids(dispositions: dict) -> set[str]:
    return {
        issue_id
        for issue_id, disp in dispositions.items()
        if disp.get("decision_source") == "observe_auto"
    }


def _apply_observe_auto_skips(
    plan: dict,
    meta: dict,
    services: TriageServices,
) -> int:
    """Create skip entries for false-positive/exaggerated dispositions.

    Returns the number of issues auto-skipped. Also updates the disposition
    map with decision/target/decision_source and removes auto-skipped IDs
    from queue_order. The caller must hold the plan lock: this saves ``plan``.
    """
    from amussis.state_io import utc_now

    protected_ids = require_readable_protection(plan)
    clear_protected_triage_artifacts(plan)
    dispositions = coerce_mapping(meta.get("issue_dispositions"))
    if not dispositions:
        return 0

    skipped = plan.setdefault("skipped", {})
    queue_order = coerce_sequence(plan.get("queue_order"))
    count = 0

    for issue_id, disp in dispositions.items():
        if issue_id in protected_ids:
            continue
        verdict = disp.get("verdict", "")
        if verdict not in _AUTO_SKIP_VERDICTS:
            continue
        if issue_id in skipped:
            continue
        skipped[issue_id] = _observe_auto_skip_entry(
            issue_id, verdict, disp, utc_now()
        )
        _mark_observe_auto_disposition(disp, verdict)
        count += 1

    if count:
        auto_skipped_ids = _auto_skipped_ids(dispositions)
        plan["queue_order"] = [
            fid for fid in queue_order if fid not in auto_skipped_ids
        ]
        services.save_plan(plan)

    return count


def _undo_observe_auto_skips(plan: dict, meta: dict) -> int:
    """Undo :func:`_apply_observe_auto_skips` before a fresh observe run.

    The apply half removes an issue from ``queue_order`` as well as writing its
    skip entry, so the undo has to put it back in ``queue_order`` as well:
    deleting only the skip entry leaves the issue open but unqueued, and no
    later stage picks it up — the issue silently disappears from the plan.
    Restored ids go at the end of the queue, the same place
    ``plan skip --unskip`` puts them.

    Returns the number of entries un-skipped.
    """
    protected_ids = require_readable_protection(plan)
    clear_protected_triage_artifacts(plan)
    dispositions = coerce_mapping(meta.get("issue_dispositions"))
    skipped = coerce_mapping(plan.get("skipped"))
    queue_order = coerce_sequence(plan.get("queue_order"))
    count = 0

    auto_skipped_ids = {
        issue_id for issue_id, disp in dispositions.items()
        if coerce_mapping(disp).get("decision_source") == "observe_auto"
    }
    for issue_id in sorted(auto_skipped_ids):
        if issue_id in protected_ids:
            continue
        entry = coerce_mapping(skipped.get(issue_id))
        if entry and entry.get("kind") == "triage_observe_auto":
            del skipped[issue_id]
            if issue_id not in queue_order:
                queue_order.append(issue_id)
            count += 1

    if count:
        plan["skipped"] = skipped
        plan["queue_order"] = queue_order
    return count


def observe_min_citations(issue_count: int) -> int:
    """Citation floor for observe confirmation: 10% of issues, capped at 5, at least 1."""
    return min(5, max(1, issue_count // 10)) if issue_count > 0 else 0


def _print_observe_summary(obs: dict) -> tuple[list, int, list]:
    print(colorize("  Stage: OBSERVE — Verify queued issues against the code", "bold"))
    print(colorize("  " + "─" * 54, "dim"))

    by_dim = coerce_mapping(obs.get("dimension_counts"))
    dim_names = coerce_sequence(obs.get("dimension_names")) or sorted(by_dim)
    observe_count = coerce_count(obs.get("issue_count"))
    issue_count = 0 if observe_count is None else observe_count
    print(f"  Your analysis covered {issue_count} issues across {len(by_dim)} dimensions:")
    for dim in dim_names:
        print(f"    {safe_display(dim, limit=0)}: {safe_display(by_dim.get(dim, 0), limit=0)} issues")

    cited = coerce_sequence(obs.get("cited_ids"))
    if cited:
        print(f"  You cited {len(cited)} issue IDs in your report.")
    return dim_names, issue_count, cited


def _citation_bracket_example(report_text: object) -> str:
    bracket_example = "[fixture_]"
    if not isinstance(report_text, str):
        return bracket_example
    hash_match = re.search(r"hash\s*:\s*(\S+)", report_text, re.IGNORECASE)
    if not hash_match:
        return bracket_example
    suffix = hash_match.group(1).strip().strip("`\"'").rsplit("::", 1)[-1]
    if suffix:
        return f"[{suffix[:8].lower()}]"
    return bracket_example


def _raise_low_citations(
    *,
    cited_count: int,
    min_citations: int,
    report_text: object,
) -> NoReturn:
    bracket_example = _citation_bracket_example(report_text)
    raise refuse_blocked(
        f"Cannot confirm: only {cited_count} issue ID(s) cited in report (need {min_citations}+).\n"
        "  Accepted citation forms — a bare non-hex suffix on a `- hash:` line does NOT count:\n"
        "    - the full issue ID literally, e.g. `review::<path>::<suffix>`\n"
        f"    - the bracketed first 8 chars of the suffix, lowercased (when unambiguous), e.g. `{bracket_example}`\n"
        "    - a bare hex suffix (8+ hex chars) for hex-suffixed issue IDs, including on a `- hash:` line\n"
        "  Your observe report should reference specific issues to prove\n"
        "  you actually read them. Cite at least 10% of issues or 5, whichever is smaller.\n"
        "  Re-record observe with more issue citations, then re-confirm."
    )


def confirm_observe(
    args: argparse.Namespace,
    plan: dict,
    stages: TriageStages,
    attestation: str | None,
    *,
    services: TriageServices | None = None,
) -> None:
    """Show observe summary and record confirmation if attestation is valid."""
    resolved_services = services or default_triage_services()
    require_readable_protection(plan)
    if not ensure_stage_is_confirmable(stages, stage="observe"):
        return

    obs = coerce_mapping(stages["observe"])
    dim_names, issue_count, cited = _print_observe_summary(obs)
    min_citations = observe_min_citations(issue_count)
    if len(cited) < min_citations:
        _raise_low_citations(
            cited_count=len(cited),
            min_citations=min_citations,
            report_text=obs.get("report"),
        )

    finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=StageConfirmationRequest(
            stage="observe",
            attestation=attestation,
            command_hint='amussis plan triage --confirm observe --attestation "I have thoroughly reviewed..."',
            validation_stage="observe",
            validate_attestation_fn=validate_attestation_diagnostic,
            validation_kwargs={"dimensions": dim_names},
            log_action="triage_confirm_observe",
            not_satisfied_hint="If not, continue reviewing issues before reflecting.",
        ),
        services=resolved_services,
    )

    meta = coerce_mapping(plan.get("epic_triage_meta"))
    auto_skipped = _apply_observe_auto_skips(plan, meta, resolved_services)
    if auto_skipped:
        print(colorize(f"  Marked {auto_skipped} false-positive/exaggerated issue(s) pending re-verification at organize (observe-auto).", "green"))

    print_agent_guidance(
        "Hey — observe is confirmed. Run `amussis plan triage"
        " --stage reflect --report \"...\"` next. No need to reply,"
        " just keep going."
    )


def _print_reflect_recurring(recurring: dict) -> None:
    if not recurring:
        print("  No recurring patterns detected.")
        return
    print(f"  Your strategy identified {len(recurring)} recurring dimension(s):")
    for line in recurring_pattern_lines(recurring):
        print(line)


def _print_reflect_report(ref: dict) -> None:
    report = ref.get("report", "")
    if not report:
        return
    print()
    print(colorize("  ┌─ Your strategy briefing ───────────────────────┐", "cyan"))
    report_lines = safe_block(report).strip().splitlines()
    for line in report_lines[:8]:
        print(colorize(f"  │ {line}", "cyan"))
    if len(report_lines) > 8:
        print(colorize("  │ ...", "cyan"))
    print(colorize("  └" + "─" * 51 + "┘", "cyan"))


def _reflect_dimensions(recurring: dict, observe_stage: dict) -> list[str]:
    observe_dims = list(coerce_sequence(observe_stage.get("dimension_names")))
    recurring_dims = list(recurring.keys()) if recurring else []
    return sorted(set(recurring_dims + observe_dims))


def _reflect_cluster_names(plan: dict) -> list:
    return [
        name
        for name, cluster in coerce_mapping(plan.get("clusters")).items()
        if not coerce_mapping(cluster).get("auto")
    ]


def confirm_reflect(
    args: argparse.Namespace,
    plan: dict,
    stages: dict,
    attestation: str | None,
    *,
    services: TriageServices | None = None,
) -> None:
    """Show reflect summary and record confirmation if attestation is valid."""
    resolved_services = services or default_triage_services()
    if not ensure_stage_is_confirmable(stages, stage="reflect"):
        return

    runtime = resolved_services.command_runtime(args)
    si = resolved_services.collect_triage_input(plan, runtime.state)
    ref = coerce_mapping(stages["reflect"])

    print(colorize("  Stage: REFLECT — Form strategy & present to user", "bold"))
    print(colorize("  " + "─" * 50, "dim"))

    recurring = resolved_services.detect_recurring_patterns(
        si.review_issues, si.resolved_issues
    )
    _print_reflect_recurring(recurring)
    _print_reflect_report(ref)

    observe_stage = coerce_mapping(stages.get("observe"))
    reflect_dims = _reflect_dimensions(recurring, observe_stage)
    reflect_clusters = _reflect_cluster_names(plan)

    finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=StageConfirmationRequest(
            stage="reflect",
            attestation=attestation,
            command_hint='amussis plan triage --confirm reflect --attestation "My strategy accounts for..."',
            validation_stage="reflect",
            validate_attestation_fn=validate_attestation_diagnostic,
            validation_kwargs={
                "dimensions": reflect_dims,
                "cluster_names": reflect_clusters,
            },
            log_action="triage_confirm_reflect",
            not_satisfied_hint="If not, refine your strategy before organizing.",
        ),
        services=resolved_services,
    )
    print_agent_guidance(
        "Hey — reflect is confirmed. Now create clusters, enrich"
        " them with action steps, then run `amussis plan triage"
        " --stage organize --report \"...\"`. No need to reply,"
        " just keep going."
    )


__all__ = ["confirm_observe", "confirm_reflect", "validate_attestation", "validate_attestation_diagnostic"]
