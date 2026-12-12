"""Shared triage guardrail helpers for command entrypoints."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TextIO

from amussis import state as state_mod
from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS, PlanGateBlockedError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_triage import has_objective_backlog, is_mid_cycle
from amussis.state_io import work_items_of
from amussis.engine.plan_state import load_plan
from amussis.engine._plan.triage.snapshot import TriageScopeCorrupt
from amussis.engine.plan_triage import (
    TriageSnapshot,
    build_triage_snapshot,
    triage_phase_banner,
)

logger = logging.getLogger(__name__)
_REVIEW_DETECTORS = frozenset({"review", "concerns"})


@dataclass
class TriageGuardrailResult:
    """Structured result from triage staleness detection."""

    is_stale: bool = False
    pending_behind_objective_backlog: bool = False
    new_ids: set[str] = field(default_factory=set)
    _plan: dict | None = field(default=None, repr=False)
    _snapshot: TriageSnapshot | None = field(default=None, repr=False)


def triage_guardrail_status(
    *,
    plan: dict | None = None,
    state: dict | None = None,
) -> TriageGuardrailResult:
    """Pure detection: is triage stale? Returns structured result, no side effects."""
    try:
        resolved_plan = plan if isinstance(plan, dict) else load_plan()
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.debug("Triage guardrail status skipped: plan could not be loaded.", exc_info=exc)
        return TriageGuardrailResult()

    resolved_state = state or {}

    try:
        snapshot = build_triage_snapshot(resolved_plan, resolved_state)
    except TriageScopeCorrupt as exc:
        # Display guardrail, not a gate: a corrupt frozen scope must not
        # break unrelated commands. Triage itself refuses fail-closed.
        logger.debug("Triage guardrail status skipped: %s", exc)
        return TriageGuardrailResult()
    if not snapshot.is_triage_stale:
        return TriageGuardrailResult(_plan=resolved_plan, _snapshot=snapshot)

    pending_behind_objective_backlog = (
        not snapshot.has_triage_in_queue
        and bool(resolved_state)
        and is_mid_cycle(resolved_plan)
        and has_objective_backlog(resolved_state, None)
    )

    return TriageGuardrailResult(
        is_stale=True,
        pending_behind_objective_backlog=pending_behind_objective_backlog,
        new_ids=set(snapshot.new_since_triage_ids),
        _plan=resolved_plan,
        _snapshot=snapshot,
    )


def triage_guardrail_messages(
    *,
    plan: dict | None = None,
    state: dict | None = None,
) -> list[str]:
    """Return warning strings without printing."""
    resolved_state = state or {}
    result = triage_guardrail_status(plan=plan, state=state)
    if not result.is_stale:
        return []

    messages: list[str] = []
    if result.new_ids:
        if result.pending_behind_objective_backlog:
            messages.append(
                f"{len(result.new_ids)} new review issue(s) arrived since the last triage."
                " They will activate after the current objective backlog is clear."
            )
        else:
            messages.append(
                f"{len(result.new_ids)} new review issue(s) not yet triaged."
                " Run the staged triage workflow to incorporate them "
                "(`amussis plan triage --stage-prompt strategize` and following stages)."
            )

    if result._plan is not None:
        banner = triage_phase_banner(result._plan, resolved_state, snapshot=result._snapshot)
        if banner:
            messages.append(banner)

    return messages


def print_triage_guardrail_info(
    *,
    plan: dict | None = None,
    state: dict | None = None,
    stream: TextIO | None = None,
) -> bool:
    """Print yellow info banner if triage is stale. Returns True if banner was shown.

    ``stream`` selects the output channel. A command whose stdout carries
    machine-readable output passes ``sys.stderr`` so the advisory never
    lands in the data stream; ``None`` keeps the historical stdout default.
    """
    messages = triage_guardrail_messages(plan=plan, state=state)
    for msg in messages:
        print(colorize(f"  {msg}", "yellow", stream=stream), file=stream)
    return bool(messages)

def triage_state_line(
    *,
    plan: dict | None = None,
    state: dict | None = None,
) -> str:
    """One-line lifecycle/triage state for command tails; ``""`` when triage is current.

    Reuses the guardrail snapshot -- the same staleness the top banners read --
    so a tail says where the cycle stands instead of a bare
    ``Next command: amussis next`` while triage is still pending, e.g.
    ``Phase: execute · triage: not run this cycle (1 review item) — amussis plan triage``.
    Returns ``""`` when no review work is untriaged and no triage step is
    queued, so current-cycle tails stay unchanged.
    """
    result = triage_guardrail_status(plan=plan, state=state)
    snapshot = result._snapshot
    if snapshot is None:
        return ""
    refresh = coerce_mapping(coerce_mapping(result._plan).get("refresh_state"))
    phase = refresh.get("lifecycle_phase")
    if phase not in ("plan", "execute"):
        phase = (
            "plan"
            if (snapshot.has_triage_in_queue or snapshot.cycle_active)
            else "execute"
        )
    if result.is_stale and result.new_ids:
        count = len(result.new_ids)
        noun = "review item" if count == 1 else "review items"
        if result.pending_behind_objective_backlog:
            detail = f"pending behind objective backlog ({count} new {noun})"
        elif (
            not snapshot.triage_has_run
            and not snapshot.cycle_active
            and not snapshot.has_triage_in_queue
        ):
            detail = f"not run this cycle ({count} {noun})"
        else:
            detail = f"{count} new {noun} since last triage"
        return f"Phase: {phase} \u00b7 triage: {detail} \u2014 amussis plan triage"
    if snapshot.has_triage_in_queue or snapshot.cycle_active:
        remaining = len(snapshot.undispositioned_ids)
        detail = (
            f"in progress ({remaining} item(s) to disposition)"
            if remaining
            else "current step"
        )
        return f"Phase: {phase} \u00b7 triage: {detail} \u2014 amussis plan triage"
    return ""


def print_triage_state_line(
    *,
    plan: dict | None = None,
    state: dict | None = None,
    stream: TextIO | None = None,
) -> bool:
    """Print :func:`triage_state_line` when non-empty. Returns True if printed."""
    line = triage_state_line(plan=plan, state=state)
    if not line:
        return False
    print(colorize(f"  {line}", "cyan", stream=stream), file=stream)
    return True


# One force-resolve bypass contract everywhere (F3): `--force-resolve
# --note "<50+ chars>" --confirm`. cmd_plan_resolve pre-validates every real
# resolve with validate_attestation (phrases "i have actually" + "not
# gaming") BEFORE this gate runs; its --confirm path synthesizes that
# attestation from the note ("I have actually <note> and I am not gaming
# the score."). So the honest spelling an agent can copy verbatim is the
# note + --confirm form — the same one Gate B (workflow/triage-stage)
# prints. Acceptance: bypass + note>=50 + phrase-valid attestation (the
# same predicate the pre-validator enforces; byte-equality to the
# synthesized string would reject hand-written attestations with the
# same phrases but a different joiner — the exact failure F3 exists to
# kill). An --attest-only bypass (no note) cannot survive the
# pre-validator, so it is refused here too.
_BYPASS_SPELLING = (
    '--force-resolve --note "<reason (min 50 chars)>" --confirm'
)


def _bypass_attestation_ok(note: str, attest: str) -> bool:
    """Unified-bypass predicate: 50+ note + phrase-valid attestation.

    Mirrors ``validate_attestation``'s required phrases without importing
    the app-layer helper (guardrails is shared plumbing): both phrases
    must appear as whole words, negation-aware matching is the
    pre-validator's job upstream.
    """
    if len((note or "").strip()) < 50:
        return False
    text = " ".join((attest or "").strip().lower().split())
    if not text:
        return False
    words = text.split()
    def _has(phrase: str) -> bool:
        seq = phrase.split()
        return any(
            words[i : i + len(seq)] == seq
            for i in range(len(words) - len(seq) + 1)
        )
    return _has("i have actually") and _has("not gaming")


def require_triage_current_or_exit(
    *,
    state: dict,
    plan: dict | None = None,
    patterns: list[str] | None = None,
    bypass: bool = False,
    attest: str = "",
    note: str = "",
) -> None:
    """Gate: raise PlanGateBlockedError (exit 3) when triage is stale and not bypassed.

    The bypass is the unified F3 contract: ``bypass`` (--force-resolve)
    plus a ``note`` of 50+ chars and a phrase-valid attestation (see
    :func:`_bypass_attestation_ok`).
    """
    result = triage_guardrail_status(plan=plan, state=state)
    if not result.is_stale:
        return

    if bypass and _bypass_attestation_ok(note, attest):
        print(colorize(
            "  Triage guardrail bypassed with attestation.",
            "yellow",
        ))
        return

    if result.pending_behind_objective_backlog and patterns:
        matched_targets = _matched_open_targets(state, patterns)
        if matched_targets and not _targets_include_review_work(matched_targets):
            banner = triage_phase_banner(
                result._plan or {},
                state,
                snapshot=result._snapshot,
            )
            if banner:
                print(colorize(f"  {banner}", "yellow"))
            return

    new_ids = result.new_ids
    if result.pending_behind_objective_backlog:
        lines = [
            "BLOCKED: review issues changed since the last triage, but triage is pending"
            " behind the current objective backlog.",
            "",
            "  Finish current objective work first; triage will activate after the backlog clears.",
            f"  To bypass: {_BYPASS_SPELLING}",
        ]
        raise PlanGateBlockedError("\n".join(lines))

    lines = [
        f"BLOCKED: {len(new_ids) or 'some'} new review work item(s) have not been triaged."
    ]
    if new_ids:
        for fid in sorted(new_ids)[:5]:
            issue = (work_items_of(state) or coerce_mapping(state.get("issues"))).get(fid, {})
            lines.append(f"    * [{short_issue_id(fid)}] {issue.get('summary', '')}")
        if len(new_ids) > 5:
            lines.append(f"    ... and {len(new_ids) - 5} more")
    lines.append("")
    lines.append("  NEXT STEP:  amussis plan triage --stage-prompt strategize")
    lines.append("              (then ingest each report: --stage <stage> --report ...)")
    lines.append("  Manual dashboard:  amussis plan triage")
    lines.append("  (Review new issues, then either --confirm-existing or re-plan.)")
    lines.append("")
    lines.append("  View new execution items:  amussis plan queue --sort recent")
    lines.append("  View broader backlog:      amussis backlog")
    lines.append(f"  To bypass: {_BYPASS_SPELLING}")
    raise PlanGateBlockedError("\n".join(lines))


def _matched_open_targets(state: dict, patterns: list[str]) -> list[dict]:
    matched_by_id: dict[str, dict] = {}
    for pattern in patterns:
        for issue in state_mod.match_issues(state, pattern, status_filter="open"):
            issue_id = str(issue.get("id", "")).strip()
            if issue_id and issue_id not in matched_by_id:
                matched_by_id[issue_id] = issue
    return list(matched_by_id.values())


def _targets_include_review_work(matched_targets: list[dict]) -> bool:
    return any(issue.get("detector") in _REVIEW_DETECTORS for issue in matched_targets)


__all__ = [
    "TriageGuardrailResult",
    "print_triage_guardrail_info",
    "print_triage_state_line",
    "require_triage_current_or_exit",
    "triage_guardrail_messages",
    "triage_guardrail_status",
    "triage_state_line",
]
