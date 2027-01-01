"""Helper logic for plan resolve command workflow/triage gating."""

from __future__ import annotations

import argparse
import sys

from amussis.base.enums import Status
from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.base.output.terminal import colorize
from amussis.state_io import work_items_of
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)


def check_cluster_guard(
    patterns: list[str], plan: dict, state: dict, *, stream=None
) -> bool:
    """Return True when a cluster-name resolve should be blocked.

    *stream* defaults to stdout, matching the ordinary command path; the
    mixed-batch preflight passes stderr so a refusal keeps stdout empty.
    """
    if stream is None:
        stream = sys.stdout
    clusters = coerce_mapping(plan.get("clusters"))
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    for pattern in patterns:
        if pattern in clusters:
            cluster = clusters[pattern]
            issue_ids = [
                issue_id
                for issue_id in cluster_issue_ids(cluster)
                if issue_id in issues and issues[issue_id].get("status") == Status.OPEN
            ]
            if len(issue_ids) == 0:
                print(
                    colorize(
                        f"\n  Cluster '{pattern}' is empty — add items before marking it done.\n",
                        "yellow",
                        stream=stream,
                    ),
                    file=stream,
                )
                print(
                    colorize(
                        f"  Use: amussis plan cluster add {pattern} <issue-id>",
                        "dim",
                        stream=stream,
                    ),
                    file=stream,
                )
                return True
    return False


def refuse_protected_resolution(plan: dict, patterns: list[str], state: dict) -> None:
    """Raise the plan-resolve protected-id refusal, or return.

    Shared by the ordinary real-pattern gate and the mixed-batch preflight so
    both name the same held ids with the same message and exit code.
    """
    try:
        protected_set = require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Cannot resolve protected review item(s): "
            f"{protection_refusal_detail(exc.detail)}"
        ) from exc
    protected_ids = sorted(
        set(
            resolve_ids_from_patterns(
                state, patterns, plan=plan, status_filter="all"
            )
        )
        & protected_set
    )
    if protected_ids:
        raise PlanGateBlockedError(
            "Cannot resolve protected review item(s): " + ", ".join(protected_ids)
        )


def _preflight_namespace(
    real_args: argparse.Namespace | None,
    fallback_args: argparse.Namespace | None,
    patterns: list[str],
    *,
    note: str | None,
    attestation: str | None,
    verdict: str | None,
    verdict_reason: str | None,
) -> argparse.Namespace:
    if real_args is not None:
        namespace = argparse.Namespace(**vars(real_args))
        namespace.patterns = list(patterns)
        return namespace
    raw_verdict = (
        verdict if verdict is not None else getattr(fallback_args, "verdict", None)
    )
    raw_reason = (
        verdict_reason
        if verdict_reason is not None
        else getattr(fallback_args, "verdict_reason", None)
    )
    return argparse.Namespace(
        patterns=list(patterns),
        status=raw_verdict or "fixed",
        verdict=raw_verdict,
        verdict_reason=raw_reason,
        note=note if note is not None else getattr(fallback_args, "note", None),
        attest=(
            attestation
            if attestation is not None
            else getattr(fallback_args, "attest", None)
        ),
        force_resolve=bool(getattr(fallback_args, "force_resolve", False)),
        state=getattr(fallback_args, "state", None),
        lang=getattr(fallback_args, "lang", None),
        path=getattr(fallback_args, "path", None),
        exclude=getattr(fallback_args, "exclude", None),
    )


def preflight_real_patterns(
    plan: dict,
    patterns: list[str],
    *,
    state: dict | None,
    real_args: argparse.Namespace | None = None,
    fallback_args: argparse.Namespace | None = None,
    note: str | None = None,
    attestation: str | None = None,
    verdict: str | None = None,
    verdict_reason: str | None = None,
) -> None:
    """Refuse the real half of a mixed batch before any synthetic mutation.

    The shared resolve preflight owns the authoritative input, protected,
    queue, triage and eligible-target guard set.  ``plan resolve`` still
    owns its empty-cluster refusal, which prints to stderr so a mixed-batch
    refusal keeps stdout empty.
    """
    if not patterns or not isinstance(state, dict):
        return
    if check_cluster_guard(patterns, plan, state, stream=sys.stderr):
        raise PlanGateBlockedError(
            "Cluster guard refused the request; nothing was resolved."
        )
    preflight_args = _preflight_namespace(
        real_args,
        fallback_args,
        patterns,
        note=note,
        attestation=attestation,
        verdict=verdict,
        verdict_reason=verdict_reason,
    )
    from amussis.app.commands.resolve.cmd import preflight_real_resolve

    simulated = dict(state)
    simulated["plan"] = plan
    preflight_real_resolve(simulated, preflight_args)


__all__ = [
    "check_cluster_guard",
    "preflight_real_patterns",
    "refuse_protected_resolution",
]
