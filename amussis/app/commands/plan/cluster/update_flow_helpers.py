"""Validation and normalization helpers for cluster update requests."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import UsageError

if TYPE_CHECKING:
    from amussis.engine.plan_state import ActionStep, Cluster, PlanModel

    from .update_flow import ClusterUpdateRequest, ClusterUpdateServices


def _resolve_step_flags(
    args: argparse.Namespace,
) -> tuple[str | None, int | None, str | None]:
    add_step: str | None = getattr(args, "add_step", None)
    update_step: int | None = getattr(args, "update_step", None)
    update_title: str | None = getattr(args, "update_title", None)
    if update_step is not None and update_title is None and add_step is not None:
        update_title = add_step
        add_step = None
    return add_step, update_step, update_title


def _has_step_detail_args(args: argparse.Namespace) -> bool:
    return (
        getattr(args, "detail", None) is not None
        or getattr(args, "effort", None) is not None
        or getattr(args, "issue_refs", None) is not None
    )


def _validate_step_flags(
    args: argparse.Namespace,
    *,
    add_step: str | None,
    update_step: int | None,
    update_title: str | None,
) -> None:
    if update_title is not None and update_step is None:
        raise UsageError("--update-title requires --update-step")
    if (
        _has_step_detail_args(args)
        and add_step is None
        and update_step is None
    ):
        raise UsageError(
            "--detail, --effort, and --issue-refs require --add-step or --update-step"
        )


def _validate_depends_on(
    plan: PlanModel, depends_on: list[str] | None
) -> None:
    if depends_on is not None:
        all_clusters = set(coerce_mapping(plan.get("clusters")).keys())
        bad = [name for name in depends_on if name not in all_clusters]
        if bad:
            raise UsageError(f"Unknown cluster(s): {', '.join(bad)}")


def _load_steps_file(
    steps_file: str, parse_steps_file_fn: Callable[[str], list[ActionStep]]
) -> list[ActionStep]:
    path = Path(steps_file)
    if not path.is_file():
        raise UsageError(f"Steps file not found: {steps_file}")
    try:
        text = path.read_text()
        staged = parse_steps_file_fn(text)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise UsageError(
            f"failed to load steps file {steps_file}: {exc}"
        ) from exc
    if not staged and text.strip():
        raise UsageError(f"No steps parsed from {steps_file}")
    return staged


def _stage_steps(
    request: ClusterUpdateRequest,
    cluster: Cluster,
    services: ClusterUpdateServices,
) -> tuple[list[ActionStep] | None, int]:
    if request.steps_file is not None:
        staged = _load_steps_file(
            request.steps_file, services.parse_steps_file_fn
        )
        return staged, len(staged)
    if request.steps is not None:
        staged = [services.normalize_step_fn(step) for step in request.steps]
        return staged, len(staged)
    raw_steps = cluster.get("action_steps") or []
    base_count = len(
        [step for step in raw_steps if isinstance(step, dict)]
    )
    return None, base_count


def _validate_step_numbers(
    step_numbers: tuple[int | None, int | None], maximum: int
) -> None:
    for step_number in step_numbers:
        if step_number is not None and not 1 <= step_number <= maximum:
            raise UsageError(
                f"Step {step_number} out of range (1-{maximum})."
            )


def _step_number(value: int | None) -> int:
    return value or 0
