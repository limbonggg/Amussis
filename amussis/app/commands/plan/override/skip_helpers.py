"""Pure and output helpers for plan skip/unskip command handlers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.base.exception_sets import (
    EXIT_USAGE,
    CommandError,
    PlanGateBlockedError,
)
from amussis.base.output.terminal import colorize


@dataclass(frozen=True)
class SkipOptions:
    patterns: list[str]
    reason: str | None
    review_after: int | None
    permanent: bool
    false_positive: bool
    note: str | None
    attestation: str | None
    confirm: bool


def parse_skip_options(args: object) -> SkipOptions:
    return SkipOptions(
        patterns=getattr(args, "patterns", []),
        reason=getattr(args, "reason", None),
        review_after=getattr(args, "review_after", None),
        permanent=getattr(args, "permanent", False),
        false_positive=getattr(args, "false_positive", False),
        note=getattr(args, "note", None),
        attestation=getattr(args, "attest", None),
        confirm=bool(getattr(args, "confirm", False)),
    )


def require_active_skip_ids(
    inventory: Mapping[str, Any],
    issue_ids: list[str],
    patterns: list[str],
) -> list[str]:
    active = [
        issue_id
        for issue_id in issue_ids
        if inventory.get(issue_id, {}).get("status")
        not in {Status.FIXED, Status.AUTO_RESOLVED}
    ]
    if not active:
        raise CommandError(
            "No matching issues found for pattern(s): "
            + ", ".join(patterns)
            + ". Nothing was skipped.",
            exit_code=EXIT_USAGE,
        )
    return active


def require_no_protected_skips(
    issue_ids: list[str], protected_set: set[str]
) -> None:
    protected_ids = sorted(set(issue_ids) & protected_set)
    if protected_ids:
        raise PlanGateBlockedError(
            "Cannot skip protected review item(s): " + ", ".join(protected_ids)
        )


def check_durable_downgrades(
    kind_status: str | None,
    issue_ids: list[str],
    plan: Mapping[str, Any],
    state_status_for_kind: Callable[[str], str | None],
) -> None:
    if kind_status in ("wontfix", "false_positive"):
        return
    skipped_map = coerce_mapping(plan.get("skipped"))
    downgrades = sorted(
        fid
        for fid in issue_ids
        if fid in skipped_map
        and state_status_for_kind(
            str(coerce_mapping(skipped_map.get(fid)).get("kind", ""))
        )
        in ("wontfix", "false_positive")
    )
    if not downgrades:
        return
    raise PlanGateBlockedError(
        "Cannot downgrade durable skip disposition(s): "
        + ", ".join(downgrades)
        + ". A permanent/false-positive skip is a deliberate "
        "judgment; use `amussis plan unskip --force <id>` first "
        "if you mean to reopen and re-disposition it."
    )


def print_skip_result(
    *,
    label: str,
    count: int,
    kind: str,
    review_after: int | None,
    print_guidance: Callable[[str], object],
) -> None:
    print(colorize(f"  {label} {count} item(s).", "green"))
    # Defense in depth: the refusal above keeps durable kinds bound-free;
    # this gate keeps the announcement honest regardless.
    if review_after and kind == "temporary":
        print(colorize(
            f"  Marked to re-surface at scan reconciliation when the "
            f"lifecycle count reaches its threshold (review after "
            f"{review_after}; only boundary scans advance that count).",
            "dim",
        ))
    if kind == "temporary":
        print(colorize(
            "  If you're actually not going to fix these, use "
            "`amussis plan skip <patterns> --permanent` instead to wontfix them.",
            "dim",
        ))
    print_guidance(
        "Hey — if skipping was the right call, just continue with"
        " what you were doing. If you think a broader re-triage is"
        " needed, use `amussis plan triage`. Run `amussis"
        " plan --help` to see all available plan tools. Otherwise"
        " no need to reply, just keep going."
    )
