"""Core flow for cluster update command."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from amussis.base.exception_sets import UsageError
from amussis.engine.plan_state import (
    ActionStep,
    Cluster,
    PlanModel,
)

from .steps import print_step
from amussis.base.coercions import coerce_mapping

StepLike = str | ActionStep

LoadPlanFn = Callable[[], PlanModel]
SavePlanFn = Callable[[PlanModel], None]
AppendLogFn = Callable[..., None]
ParseStepsFn = Callable[[str], list[ActionStep]]
NormalizeStepFn = Callable[[StepLike], ActionStep]
StepSummaryFn = Callable[[StepLike], str]
UtcNowFn = Callable[[], str]
ColorizeFn = Callable[[str, str], str]

_MAX_STEP_TITLE = 150


@dataclass(frozen=True)
class ClusterUpdateRequest:
    cluster_name: str
    description: str | None
    steps: list[str] | None
    steps_file: str | None
    add_step: str | None
    update_title: str | None
    detail: str | None
    update_step: int | None
    remove_step: int | None
    done_step: int | None
    undone_step: int | None
    priority: int | None
    effort: str | None
    depends_on: list[str] | None
    issue_refs: list[str] | None

    def has_updates(self) -> bool:
        return any(
            value is not None
            for value in (
                self.description,
                self.steps,
                self.steps_file,
                self.add_step,
                self.update_title,
                self.update_step,
                self.remove_step,
                self.done_step,
                self.undone_step,
                self.priority,
                self.effort,
                self.depends_on,
                self.issue_refs,
            )
        )

    def mutates_steps(self) -> bool:
        return any(
            value is not None
            for value in (
                self.steps,
                self.steps_file,
                self.add_step,
                self.update_title,
                self.update_step,
                self.remove_step,
                self.done_step,
                self.undone_step,
            )
        )


@dataclass(frozen=True)
class ClusterUpdateServices:
    load_plan_fn: LoadPlanFn
    save_plan_fn: SavePlanFn
    append_log_entry_fn: AppendLogFn
    parse_steps_file_fn: ParseStepsFn
    normalize_step_fn: NormalizeStepFn
    step_summary_fn: StepSummaryFn
    utc_now_fn: UtcNowFn
    colorize_fn: ColorizeFn


def build_request(args) -> ClusterUpdateRequest:
    """Convert argparse namespace to typed request payload."""
    add_step = getattr(args, "add_step", None)
    update_step = getattr(args, "update_step", None)
    update_title = getattr(args, "update_title", None)
    if update_step is not None and update_title is None and add_step is not None:
        update_title = add_step
        add_step = None

    if update_title is not None and update_step is None:
        raise UsageError("--update-title requires --update-step")

    if (
        getattr(args, "detail", None) is not None
        or getattr(args, "effort", None) is not None
        or getattr(args, "issue_refs", None) is not None
    ) and add_step is None and update_step is None:
        raise UsageError(
            "--detail, --effort, and --issue-refs require --add-step or --update-step"
        )

    return ClusterUpdateRequest(
        cluster_name=str(getattr(args, "cluster_name", "")),
        description=getattr(args, "description", None),
        steps=getattr(args, "steps", None),
        steps_file=getattr(args, "steps_file", None),
        add_step=add_step,
        update_title=update_title,
        detail=getattr(args, "detail", None),
        update_step=update_step,
        remove_step=getattr(args, "remove_step", None),
        done_step=getattr(args, "done_step", None),
        undone_step=getattr(args, "undone_step", None),
        priority=getattr(args, "priority", None),
        effort=getattr(args, "effort", None),
        depends_on=(
            []
            if getattr(args, "clear_depends_on", False)
            else getattr(args, "depends_on", None)
        ),
        issue_refs=getattr(args, "issue_refs", None),
    )


def print_no_update_warning(*, colorize_fn: ColorizeFn) -> None:
    print(
        colorize_fn(
            "  Nothing to update. Use --description, --steps-file, --add-step, --update-title, --priority, etc.",
            "yellow",
        )
    )


def run_cluster_update_locked(
    request: ClusterUpdateRequest,
    *,
    services: ClusterUpdateServices,
) -> None:
    """Apply cluster updates while already holding the plan lock."""
    plan = services.load_plan_fn()
    cluster = coerce_mapping(plan.get("clusters")).get(request.cluster_name)
    if cluster is None:
        raise UsageError(f"Cluster {request.cluster_name!r} does not exist.")

    # Validate every refusal input before any mutation or output: a multi-flag
    # command must not print partial progress ("Priority set", "Added step")
    # and then refuse, leaving stdout claiming a change that was discarded.
    staged_steps = _validate_update_request(
        cluster=cluster,
        plan=plan,
        request=request,
        services=services,
    )
    _apply_cluster_metadata(cluster=cluster, request=request, services=services)
    _apply_step_source(
        cluster=cluster,
        request=request,
        services=services,
        staged_steps=staged_steps,
    )

    current_steps = cluster.get("action_steps") or []
    current_steps = _as_step_list(current_steps)
    _apply_step_mutations(current_steps=current_steps, request=request, services=services)
    cluster["action_steps"] = current_steps

    _print_current_steps(cluster=cluster, request=request, colorize_fn=services.colorize_fn)
    _save_cluster_update(plan=plan, cluster_name=request.cluster_name, request=request, services=services)


def _validate_update_request(
    *,
    cluster: Cluster,
    plan: PlanModel,
    request: ClusterUpdateRequest,
    services: ClusterUpdateServices,
) -> list[ActionStep] | None:
    """Refuse unusable input before any mutation or output.

    Returns the staged replacement steps when --steps/--steps-file is given
    (normalized/parsed here so the index range for step mutations is exact),
    or ``None`` when the request keeps the existing step list.
    """
    if request.depends_on is not None:
        all_clusters = set(coerce_mapping(plan.get("clusters")).keys())
        bad = [name for name in request.depends_on if name not in all_clusters]
        if bad:
            raise UsageError(f"Unknown cluster(s): {', '.join(bad)}")

    staged: list[ActionStep] | None = None
    if request.steps_file is not None:
        path = Path(request.steps_file)
        if not path.is_file():
            raise UsageError(f"Steps file not found: {request.steps_file}")
        try:
            text = path.read_text()
            staged = services.parse_steps_file_fn(text)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise UsageError(
                f"failed to load steps file {request.steps_file}: {exc}"
            ) from exc
        if not staged and text.strip():
            raise UsageError(f"No steps parsed from {request.steps_file}")
        base_count = len(staged)
    elif request.steps is not None:
        staged = [services.normalize_step_fn(step) for step in request.steps]
        base_count = len(staged)
    else:
        base_count = len(_as_step_list(cluster.get("action_steps") or []))

    # Step indices are 1-based against the list at their point in the mutation
    # chain: --add-step grows it first, --remove-step shrinks it before the
    # done/undone toggles run.
    cap_after_add = base_count + (1 if request.add_step is not None else 0)
    cap_final = cap_after_add - (1 if request.remove_step is not None else 0)
    for step_number in (request.update_step, request.remove_step):
        if step_number is not None and not 1 <= step_number <= cap_after_add:
            raise UsageError(
                f"Step {step_number} out of range (1-{cap_after_add})."
            )
    for step_number in (request.done_step, request.undone_step):
        if step_number is not None and not 1 <= step_number <= cap_final:
            raise UsageError(
                f"Step {step_number} out of range (1-{cap_final})."
            )
    return staged


def _apply_cluster_metadata(
    *,
    cluster: Cluster,
    request: ClusterUpdateRequest,
    services: ClusterUpdateServices,
) -> None:
    if request.description is not None:
        cluster["description"] = request.description

    if request.priority is not None:
        cluster["priority"] = request.priority
        print(services.colorize_fn(f"  Priority set to {request.priority}.", "dim"))

    if request.depends_on is None:
        return

    # Append semantics (#675): repeated calls accumulate edges instead of
    # silently dropping earlier ones. An empty list only arises from
    # --clear-depends-on (--depends-on uses nargs="+", so it always carries
    # at least one name) and resets the edge set.
    if not request.depends_on:
        cluster["depends_on_clusters"] = []
        print(services.colorize_fn("  Dependencies cleared.", "dim"))
        return
    existing = cluster.get("depends_on_clusters") or []
    merged = list(existing)
    for name in request.depends_on:
        if name not in merged:
            merged.append(name)
    cluster["depends_on_clusters"] = merged
    print(services.colorize_fn(f"  Dependencies set: {', '.join(merged)}", "dim"))


def _apply_step_source(
    *,
    cluster: Cluster,
    request: ClusterUpdateRequest,
    services: ClusterUpdateServices,
    staged_steps: list[ActionStep] | None,
) -> None:
    """Assign the steps already validated/parsed by _validate_update_request."""
    if staged_steps is None:
        return
    cluster["action_steps"] = staged_steps
    if request.steps_file is not None:
        print(
            services.colorize_fn(
                f"  Loaded {len(staged_steps)} step(s) from {request.steps_file}.",
                "dim",
            )
        )
    else:
        print(
            services.colorize_fn(
                f"  Stored {len(staged_steps)} action step(s).", "dim"
            )
        )


def _apply_step_mutations(
    *,
    current_steps: list[ActionStep],
    request: ClusterUpdateRequest,
    services: ClusterUpdateServices,
) -> None:
    if request.add_step is not None:
        _apply_add_step(current_steps=current_steps, request=request, colorize_fn=services.colorize_fn)
    if request.update_step is not None:
        _apply_update_step(
            current_steps=current_steps,
            request=request,
            colorize_fn=services.colorize_fn,
        )
    if request.remove_step is not None:
        _apply_remove_step(
            current_steps=current_steps,
            step_summary_fn=services.step_summary_fn,
            step_number=request.remove_step or 0,
            colorize_fn=services.colorize_fn,
        )
    if request.done_step is not None:
        _apply_done_toggle(
            current_steps=current_steps,
            step_number=request.done_step or 0,
            done=True,
            colorize_fn=services.colorize_fn,
        )
    if request.undone_step is not None:
        _apply_done_toggle(
            current_steps=current_steps,
            step_number=request.undone_step or 0,
            done=False,
            colorize_fn=services.colorize_fn,
        )


def _apply_add_step(
    *,
    current_steps: list[ActionStep],
    request: ClusterUpdateRequest,
    colorize_fn: ColorizeFn,
) -> None:
    title = str(request.add_step or "")
    new_step: ActionStep = {"title": title}
    if request.detail is not None:
        new_step["detail"] = request.detail
    if request.effort is not None:
        new_step["effort"] = request.effort
    if request.issue_refs is not None:
        new_step["issue_refs"] = request.issue_refs

    _show_long_title_warning(title=title, colorize_fn=colorize_fn)
    current_steps.append(new_step)
    print(colorize_fn(f"  Added step {len(current_steps)}: {title}", "dim"))


def _apply_update_step(
    *,
    current_steps: list[ActionStep],
    request: ClusterUpdateRequest,
    colorize_fn: ColorizeFn,
) -> None:
    step_number = int(request.update_step or 0)
    idx = _resolve_step_index(
        current_steps=current_steps,
        step_number=step_number,
    )

    updated = dict(current_steps[idx])
    if request.update_title is not None:
        title = request.update_title
        updated["title"] = title
        _show_long_title_warning(title=title, colorize_fn=colorize_fn)
    if request.detail is not None:
        updated["detail"] = request.detail
    if request.effort is not None:
        updated["effort"] = request.effort
    if request.issue_refs is not None:
        updated["issue_refs"] = request.issue_refs
    current_steps[idx] = updated
    print(colorize_fn(f"  Updated step {step_number}.", "dim"))


def _apply_remove_step(
    *,
    current_steps: list[ActionStep],
    step_summary_fn: StepSummaryFn,
    step_number: int,
    colorize_fn: ColorizeFn,
) -> None:
    idx = _resolve_step_index(
        current_steps=current_steps,
        step_number=step_number,
    )
    removed = current_steps.pop(idx)
    title = step_summary_fn(removed)
    print(colorize_fn(f"  Removed step {step_number}: {title}", "dim"))


def _apply_done_toggle(
    *,
    current_steps: list[ActionStep],
    step_number: int,
    done: bool,
    colorize_fn: ColorizeFn,
) -> None:
    idx = _resolve_step_index(
        current_steps=current_steps,
        step_number=step_number,
    )
    step = dict(current_steps[idx])
    step["done"] = done
    current_steps[idx] = step
    state = "done" if done else "not done"
    print(colorize_fn(f"  Marked step {step_number} as {state}.", "dim"))


def _resolve_step_index(
    *,
    current_steps: list[ActionStep],
    step_number: int,
) -> int:
    idx = step_number - 1
    if 0 <= idx < len(current_steps):
        return idx
    raise UsageError(f"Step {step_number} out of range (1-{len(current_steps)}).")


def _print_current_steps(
    *,
    cluster: Cluster,
    request: ClusterUpdateRequest,
    colorize_fn: ColorizeFn,
) -> None:
    final_steps = cluster.get("action_steps") or []
    if not final_steps or not request.mutates_steps():
        return
    print()
    print(colorize_fn(f"  Current steps ({len(final_steps)}):", "dim"))
    for i, step in enumerate(final_steps, 1):
        print_step(i, step, colorize_fn=colorize_fn)


def _save_cluster_update(
    *,
    plan: PlanModel,
    cluster_name: str,
    request: ClusterUpdateRequest,
    services: ClusterUpdateServices,
) -> None:
    cluster = coerce_mapping(plan.get("clusters")).get(cluster_name, {})
    cluster["user_modified"] = True
    cluster["updated_at"] = services.utc_now_fn()
    services.append_log_entry_fn(
        plan,
        "cluster_update",
        cluster_name=cluster_name,
        actor="user",
        detail={"description": request.description},
    )
    services.save_plan_fn(plan)
    print(services.colorize_fn(f"  Updated cluster: {cluster_name}", "green"))


def _show_long_title_warning(*, title: str, colorize_fn: ColorizeFn) -> None:
    if len(title) <= _MAX_STEP_TITLE:
        return
    print(
        colorize_fn(
            f"  Warning: step title is {len(title)} chars (recommended max {_MAX_STEP_TITLE}).",
            "yellow",
        )
    )
    print(colorize_fn("  Move implementation detail to --detail instead.", "dim"))


def _as_step_list(raw_steps: list[ActionStep]) -> list[ActionStep]:
    normalized: list[ActionStep] = []
    for step in raw_steps:
        if isinstance(step, dict):
            normalized.append(cast(ActionStep, dict(step)))
    return normalized


__all__ = [
    "AppendLogFn",
    "ClusterUpdateRequest",
    "ClusterUpdateServices",
    "ColorizeFn",
    "LoadPlanFn",
    "NormalizeStepFn",
    "ParseStepsFn",
    "SavePlanFn",
    "StepSummaryFn",
    "UtcNowFn",
    "build_request",
    "print_no_update_warning",
    "run_cluster_update_locked",
]
