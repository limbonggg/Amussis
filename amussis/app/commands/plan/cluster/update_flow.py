"""Core flow for cluster update command."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeAlias, cast

from amussis.base.exception_sets import UsageError
from amussis.engine.plan_state import ActionStep, Cluster, PlanModel

from .steps import print_step
from amussis.base.coercions import coerce_mapping

StepLike: TypeAlias = str | ActionStep

LoadPlanFn = Callable[[], PlanModel]
SavePlanFn = Callable[[PlanModel], None]
class AppendLogFn(Protocol):
    def __call__(self, plan: PlanModel, action: str, *, issue_ids: list[str] | None = ..., cluster_name: str | None = ..., actor: str = ..., note: str | None = ..., detail: dict[str, Any] | None = ...) -> None: ...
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


def build_request(args: argparse.Namespace) -> ClusterUpdateRequest:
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

    staged_steps = _validate_update_request(
        cluster=cluster,
        plan=plan,
        request=request,
        services=services,
    )
    # Snapshot before any mutation (and before _save_cluster_update stamps
    # user_modified/updated_at) so the log detail can prove what changed.
    before = _mutation_snapshot(cluster)
    ops: list[dict[str, Any]] = []
    ops.extend(
        _apply_cluster_metadata(cluster=cluster, request=request, services=services, before=before)
    )
    source_op = _apply_step_source(
        cluster=cluster,
        request=request,
        services=services,
        staged_steps=staged_steps,
        before=before,
    )
    if source_op is not None:
        ops.append(source_op)

    current_steps = cluster.get("action_steps") or []
    current_steps = _as_step_list(current_steps)
    ops.extend(_apply_step_mutations(current_steps=current_steps, request=request, services=services))
    cluster["action_steps"] = current_steps

    _print_current_steps(cluster=cluster, request=request, colorize_fn=services.colorize_fn)
    _save_cluster_update(
        plan=plan,
        cluster_name=request.cluster_name,
        request=request,
        services=services,
        before=before,
        ops=ops,
    )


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
    before: dict[str, Any],
) -> list[dict[str, Any]]:
    ops: list[dict[str, Any]] = []
    if request.description is not None:
        changed = before.get("description") != request.description
        cluster["description"] = request.description
        ops.append({"kind": "set_description", "changed": changed})

    if request.priority is not None:
        changed = before.get("priority") != request.priority
        cluster["priority"] = request.priority
        print(services.colorize_fn(f"  Priority set to {request.priority}.", "dim"))
        ops.append({"kind": "set_priority", "changed": changed})

    if request.depends_on is None:
        return ops

    if not request.depends_on:
        cluster["depends_on_clusters"] = []
        print(services.colorize_fn("  Dependencies cleared.", "dim"))
        ops.append(
            {"kind": "set_depends_on", "changed": bool(before.get("depends_on_clusters"))}
        )
        return ops
    existing = list(cluster.get("depends_on_clusters") or [])
    seen = set(existing)
    merged = existing + [
        name for name in dict.fromkeys(request.depends_on) if name not in seen
    ]
    cluster["depends_on_clusters"] = merged
    print(services.colorize_fn(f"  Dependencies set: {', '.join(merged)}", "dim"))
    ops.append(
        {
            "kind": "set_depends_on",
            "changed": merged != list(before.get("depends_on_clusters") or []),
        }
    )
    return ops


def _apply_step_source(
    *,
    cluster: Cluster,
    request: ClusterUpdateRequest,
    services: ClusterUpdateServices,
    staged_steps: list[ActionStep] | None,
    before: dict[str, Any],
) -> dict[str, Any] | None:
    """Assign the steps already validated/parsed by _validate_update_request."""
    if staged_steps is None:
        return None
    changed = _steps_hash(staged_steps) != _steps_hash(
        _as_step_list(before.get("action_steps") or [])
    )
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
    return {"kind": "set_steps", "changed": changed, "hash": _steps_hash(staged_steps)}


def _apply_step_mutations(
    *,
    current_steps: list[ActionStep],
    request: ClusterUpdateRequest,
    services: ClusterUpdateServices,
) -> list[dict[str, Any]]:
    ops: list[dict[str, Any]] = []
    if request.add_step is not None:
        ops.append(
            _apply_add_step(current_steps=current_steps, request=request, colorize_fn=services.colorize_fn)
        )
    if request.update_step is not None:
        ops.append(
            _apply_update_step(
                current_steps=current_steps,
                request=request,
                colorize_fn=services.colorize_fn,
            )
        )
    if request.remove_step is not None:
        ops.append(
            _apply_remove_step(
                current_steps=current_steps,
                step_summary_fn=services.step_summary_fn,
                step_number=request.remove_step or 0,
                colorize_fn=services.colorize_fn,
            )
        )
    if request.done_step is not None:
        ops.append(
            _apply_done_toggle(
                current_steps=current_steps,
                step_number=request.done_step or 0,
                done=True,
                colorize_fn=services.colorize_fn,
            )
        )
    if request.undone_step is not None:
        ops.append(
            _apply_done_toggle(
                current_steps=current_steps,
                step_number=request.undone_step or 0,
                done=False,
                colorize_fn=services.colorize_fn,
            )
        )
    return ops


def _apply_add_step(
    *,
    current_steps: list[ActionStep],
    request: ClusterUpdateRequest,
    colorize_fn: ColorizeFn,
) -> dict[str, Any]:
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
    return {
        "kind": "add_step",
        "step": len(current_steps),
        "changed": True,
        "hash": _step_hash(new_step),
    }


def _apply_update_step(
    *,
    current_steps: list[ActionStep],
    request: ClusterUpdateRequest,
    colorize_fn: ColorizeFn,
) -> dict[str, Any]:
    step_number = int(request.update_step or 0)
    idx = _resolve_step_index(
        current_steps=current_steps,
        step_number=step_number,
    )

    before_hash = _step_hash(current_steps[idx])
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
    after_hash = _step_hash(updated)
    return {
        "kind": "update_step",
        "step": step_number,
        "changed": before_hash != after_hash,
        "before_hash": before_hash,
        "after_hash": after_hash,
    }


def _apply_remove_step(
    *,
    current_steps: list[ActionStep],
    step_summary_fn: StepSummaryFn,
    step_number: int,
    colorize_fn: ColorizeFn,
) -> dict[str, Any]:
    idx = _resolve_step_index(
        current_steps=current_steps,
        step_number=step_number,
    )
    removed = current_steps.pop(idx)
    title = step_summary_fn(removed)
    print(colorize_fn(f"  Removed step {step_number}: {title}", "dim"))
    return {
        "kind": "remove_step",
        "step": step_number,
        "changed": True,
        "before_hash": _step_hash(removed),
    }


def _apply_done_toggle(
    *,
    current_steps: list[ActionStep],
    step_number: int,
    done: bool,
    colorize_fn: ColorizeFn,
) -> dict[str, Any]:
    idx = _resolve_step_index(
        current_steps=current_steps,
        step_number=step_number,
    )
    before_hash = _step_hash(current_steps[idx])
    step = dict(current_steps[idx])
    step["done"] = done
    current_steps[idx] = step
    state = "done" if done else "not done"
    print(colorize_fn(f"  Marked step {step_number} as {state}.", "dim"))
    after_hash = _step_hash(step)
    return {
        "kind": "step_done" if done else "step_undone",
        "step": step_number,
        "changed": before_hash != after_hash,
        "before_hash": before_hash,
        "after_hash": after_hash,
    }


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
    before: dict[str, Any],
    ops: list[dict[str, Any]],
) -> None:
    cluster = coerce_mapping(plan.get("clusters")).get(cluster_name, {})
    cluster["user_modified"] = True
    cluster["updated_at"] = services.utc_now_fn()
    services.append_log_entry_fn(
        plan,
        "cluster_update",
        cluster_name=cluster_name,
        actor="user",
        detail=_mutation_detail(request=request, before=before, cluster=cluster, ops=ops),
    )
    services.save_plan_fn(plan)
    print(services.colorize_fn(f"  Updated cluster: {cluster_name}", "green"))


def _mutation_snapshot(cluster: Cluster) -> dict[str, Any]:
    """The mutation-relevant cluster fields, taken before anything applies.

    Deliberately excludes ``user_modified``/``updated_at`` bookkeeping that
    ``_save_cluster_update`` stamps on every call: hashing those in would
    make every no-op look changed.
    """
    return {
        "description": cluster.get("description"),
        "priority": cluster.get("priority"),
        "depends_on_clusters": list(cluster.get("depends_on_clusters") or []),
        "action_steps": copy.deepcopy(_as_step_list(cluster.get("action_steps") or [])),
    }


def _canonical_step(step: ActionStep) -> dict[str, Any]:
    """Step dict in hash-stable form: None-valued keys dropped, ``done``
    defaulted the way readers treat an absent flag (False)."""
    canonical = {key: value for key, value in dict(step).items() if value is not None}
    canonical["done"] = bool(canonical.get("done", False))
    return canonical


def _digest(payload: object) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _step_hash(step: ActionStep) -> str:
    return _digest(_canonical_step(step))


def _steps_hash(steps: list[ActionStep]) -> str:
    return _digest([_canonical_step(step) for step in steps])


def _content_hash(fields: dict[str, Any]) -> str:
    return _digest(
        {
            "description": fields.get("description"),
            "priority": fields.get("priority"),
            "depends_on_clusters": list(fields.get("depends_on_clusters") or []),
            "action_steps": [
                _canonical_step(step)
                for step in _as_step_list(fields.get("action_steps") or [])
            ],
        }
    )


def _mutation_detail(
    *,
    request: ClusterUpdateRequest,
    before: dict[str, Any],
    cluster: Cluster,
    ops: list[dict[str, Any]],
) -> dict[str, Any]:
    """Log detail proving what this invocation actually mutated.

    Hashes only -- never raw titles/details -- so hundreds of enrich calls
    stay lean in plan.json while identical no-op repeats produce identical
    hashes and ``changed=False``.
    """
    after_steps = _as_step_list(cluster.get("action_steps") or [])
    detail: dict[str, Any] = {
        "description": request.description,
        "ops": ops,
        "actions": [str(op.get("kind")) for op in ops],
        "changed": _content_hash(before) != _content_hash(cluster),
        "step_numbers": [op["step"] for op in ops if "step" in op],
        "step_count": len(after_steps),
        "content_hash": _content_hash(cluster),
    }
    if request.effort is not None:
        detail["effort"] = request.effort
    return detail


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
