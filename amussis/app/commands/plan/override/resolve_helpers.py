"""Helper logic for plan resolve command workflow/triage gating."""

from __future__ import annotations

import argparse
import contextlib
import copy
import io
import re
import sys
from collections.abc import Callable

from amussis.base.enums import Status
from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from amussis.app.commands.resolve.apply import refuse_zero_match_resolution
from amussis.app.commands.resolve.cmd import preflight_resolve_guards
from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_ops import finalize_workflow_resolution
from amussis.state_io import work_items_of
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _cluster_guard_remedy(pattern: str) -> str:
    """Plain-text remedy for an empty cluster; the caller colors the copy it prints."""
    return (
        f"\n  Cluster '{pattern}' is empty — add items before marking it done.\n"
        f"\n  Use: amussis plan cluster add {pattern} <issue-id>\n"
    )


def check_cluster_guard(
    patterns: list[str],
    plan: dict,
    state: dict,
    *,
    stream=None,
    remedy_out: list[str] | None = None,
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
                remedy = _cluster_guard_remedy(pattern)
                print(colorize(remedy, "yellow", stream=stream), end="", file=stream)
                if remedy_out is not None:
                    remedy_out.append(remedy)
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
            f"{protection_refusal_detail(exc.detail)}",
            details={"gate": "protected_review"},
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
            "Cannot resolve protected review item(s): " + ", ".join(protected_ids),
            details={"gate": "protected_review"},
        )


def preflight_real_patterns(
    plan: dict,
    patterns: list[str],
    args: argparse.Namespace | None = None,
    *,
    state: dict | None,
    purge: list[str] | None = None,
    post_commit: Callable[[dict], None] | None = None,
) -> None:
    """Refuse the real half of a mixed batch before the synthetic finalize.

    Runs inside the plan lock against the pre-purge document. The refusals
    are the real half's own: the empty-cluster guard, a protected review id,
    a batch that matches nothing, and — with *args*, against a copy that
    already carries the synthetic commit (the *purge*, then *post_commit* for
    whatever else that commit does to the plan) — the queue-order and triage
    guards the real half would meet afterwards. Raising here is what makes a
    mixed batch all-or-nothing: no synthetic id is purged, logged, saved, or
    printed, and ``plan.json`` stays byte-identical.
    """
    if not patterns or not isinstance(state, dict):
        return
    remedies: list[str] = []
    if check_cluster_guard(
        patterns, plan, state, stream=sys.stderr, remedy_out=remedies
    ):
        raise PlanGateBlockedError(
            "Cluster guard refused the request; nothing was resolved.",
            details={"gate": "cluster", "remedy": "".join(remedies).strip()},
        )
    refuse_protected_resolution(plan, patterns, state)
    refuse_zero_match_resolution(state, patterns, plan=plan)
    if args is None:
        return
    after_purge = copy.deepcopy(plan)
    if purge:
        finalize_workflow_resolution(after_purge, purge, getattr(args, "note", None))
    if post_commit is not None:
        post_commit(after_purge)
    # The guards print their remedy. A pass means the real half prints it
    # again, so only a refusal's prose is kept, and replayed for the reader.
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            preflight_resolve_guards(
                state,
                patterns=patterns,
                status=getattr(args, "verdict", None) or Status.FIXED,
                plan=after_purge,
                force_resolve=bool(getattr(args, "force_resolve", False)),
                attest=getattr(args, "attest", None) or "",
                note=getattr(args, "note", None) or "",
            )
    except PlanGateBlockedError:
        sys.stdout.write(buffer.getvalue())
        raise


def print_and_capture(print_fn: Callable[[], None]) -> str:
    """Call *print_fn* and return the plain text it printed.

    Output still reaches the real stdout, colored exactly as it would be
    otherwise; the returned text has color escapes removed so it can be
    stored as a machine-readable remedy.
    """
    real = sys.stdout
    captured: list[str] = []

    class _Tee(io.StringIO):
        def write(self, text: str) -> int:
            captured.append(text)
            return real.write(text)

        def isatty(self) -> bool:
            return real.isatty()

    with contextlib.redirect_stdout(_Tee()):
        print_fn()
    return _ANSI.sub("", "".join(captured)).strip()


def print_dependency_block(synthetic_id: str, blocked_text: str) -> None:
    """Print why a triage stage cannot be resolved yet."""
    print(
        colorize(f"  Cannot resolve {synthetic_id} — blocked by: {blocked_text}", "red")
    )
    print(
        colorize(
            "  Complete those stages first, or use --force-resolve to override.",
            "dim",
        )
    )


__all__ = [
    "check_cluster_guard",
    "preflight_real_patterns",
    "print_and_capture",
    "print_dependency_block",
    "refuse_protected_resolution",
]
