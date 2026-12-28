"""Internal helper functions shared by plan schema migration routines."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from amussis.base.coercions import rename_key
from amussis.base.repair import RepairReport, discarded_shape
from amussis.engine._plan.schema.normalize import _META_CONTAINER_SHAPES

_LEGACY_META_RENAMES: tuple[tuple[str, str], ...] = (
    ("synthesis_stages", "triage_stages"),
    ("synthesized_ids", "triaged_ids"),
    ("finding_snapshot_hash", "issue_snapshot_hash"),
)

def _is_synthesis_id(item: object) -> bool:
    return isinstance(item, str) and item.startswith("synthesis::")


def _has_cluster_synthesis_version(cluster: object) -> bool:
    return isinstance(cluster, dict) and "synthesis_version" in cluster


def _has_meta_synthesis_keys(meta: object) -> bool:
    return isinstance(meta, dict) and (
        "synthesized_ids" in meta or "synthesis_stages" in meta
    )


def _has_synthesis_artifacts(
    *,
    queue_order: list[str],
    skipped: dict[str, Any],
    clusters: dict[str, Any],
    meta: object,
) -> bool:
    return (
        any(_is_synthesis_id(item) for item in queue_order)
        or any(_is_synthesis_id(item) for item in skipped.keys())
        or any(_has_cluster_synthesis_version(cluster) for cluster in clusters.values())
        or _has_meta_synthesis_keys(meta)
    )

def _drop_legacy_plan_keys(plan: dict[str, Any], keys: tuple[str, ...]) -> bool:
    changed = False
    for legacy_key in keys:
        if legacy_key in plan:
            plan.pop(legacy_key, None)
            changed = True
    return changed

def _cleanup_synthesis_meta(meta: object) -> bool:
    if not isinstance(meta, dict):
        return False
    changed = False
    for key in ("synthesis_stages", "synthesized_ids"):
        if key in meta:
            meta.pop(key, None)
            changed = True
    return changed

def _rename_legacy_meta_keys(meta: dict[str, Any]) -> bool:
    """Rename the pre-v6 aliases inside a meta dict onto their canonical names.

    ``promote_falsy`` matches the existing renames of these pairs: the
    canonical values are collections or hashes where an empty slot reads as
    "not recorded yet", so a legacy value may fill it but never overwrite a
    recorded one. Returns True when the dict changed.
    """
    changed = False
    for legacy_key, canonical_key in _LEGACY_META_RENAMES:
        if rename_key(meta, legacy_key, canonical_key, promote_falsy=True):
            changed = True
    return changed

def _merge_id_lists(canonical: object, legacy: object) -> list[Any] | None:
    """Order-preserving union of two id lists; ``None`` when nothing changes.

    Canonical entries keep their order and come first; every id appears once,
    at its first occurrence. Non-string entries pass through untouched: the
    container normalizer already filtered the canonical side before the
    ladder runs, and this merge does not own entry filtering.
    """
    legacy_entries = legacy if isinstance(legacy, list) else []
    if not legacy_entries:
        return None
    canonical_entries = canonical if isinstance(canonical, list) else []
    merged: list[Any] = []
    seen: set[str] = set()
    for entry in (*canonical_entries, *legacy_entries):
        if isinstance(entry, str):
            if entry in seen:
                continue
            seen.add(entry)
        merged.append(entry)
    if merged == canonical_entries:
        return None
    return merged

def _merge_stage_maps(canonical: object, legacy: object) -> dict[str, Any] | None:
    """Per-stage union of two stage maps; ``None`` when nothing changes.

    A stage name already recorded on the canonical side wins; the legacy side
    contributes only the names the canonical map lacks.
    """
    if not isinstance(legacy, dict) or not legacy:
        return None
    if not isinstance(canonical, dict):
        return dict(legacy)
    merged = dict(canonical)
    for name, stage in legacy.items():
        if name not in merged:
            merged[name] = stage
    if merged == canonical:
        return None
    return merged

_META_UNION_KEYS: dict[str, Callable[[object, object], object | None]] = {
    "triaged_ids": _merge_id_lists,
    "triage_stages": _merge_stage_maps,
}

def _record_non_dict_legacy_meta(
    legacy_meta: object,
    legacy: dict[str, Any] | None,
    report: RepairReport | None,
) -> None:
    if legacy_meta is not None and legacy is None and report is not None:
        report.replaced["epic_synthesis_meta"] = discarded_shape(legacy_meta)


def _adopt_legacy_triage_meta(
    plan: dict[str, Any], legacy: dict[str, Any] | None
) -> bool:
    if legacy is None:
        return False
    _rename_legacy_meta_keys(legacy)
    plan["epic_triage_meta"] = legacy
    return True


def _record_legacy_meta_shape(
    legacy: dict[str, Any],
    key: str,
    shape: type,
    report: RepairReport | None,
) -> None:
    legacy_value = legacy.get(key)
    if key in legacy and not isinstance(legacy_value, shape) and report is not None:
        report.replaced[f"epic_synthesis_meta[{key}]"] = discarded_shape(legacy_value)


def _merge_meta_union_key(
    canonical: dict[str, Any],
    legacy: dict[str, Any],
    key: str,
    merge: Callable[[object, object], object | None],
    report: RepairReport | None,
) -> bool:
    shape = _META_CONTAINER_SHAPES[key]
    canonical_value = canonical.get(key)
    corrupt = key in canonical and not isinstance(canonical_value, shape)
    _record_legacy_meta_shape(legacy, key, shape, report)
    merged = merge(canonical_value, legacy.get(key))
    if merged is None:
        if not corrupt:
            return False
        merged = shape()
    if corrupt and report is not None:
        report.replaced[f"epic_triage_meta[{key}]"] = discarded_shape(canonical_value)
    canonical[key] = merged
    return True


def _merge_meta_union_keys(
    canonical: dict[str, Any],
    legacy: dict[str, Any],
    report: RepairReport | None,
) -> bool:
    changed = False
    for key, merge in _META_UNION_KEYS.items():
        if _merge_meta_union_key(canonical, legacy, key, merge, report):
            changed = True
    return changed


def _promote_legacy_meta_key(
    canonical: dict[str, Any],
    key: str,
    legacy_value: object,
    report: RepairReport | None,
) -> bool:
    if canonical.get(key) is not None:
        return False
    container_shape = _META_CONTAINER_SHAPES.get(key)
    if container_shape is not None and not isinstance(legacy_value, container_shape):
        canonical[key] = container_shape()
        if report is not None:
            report.replaced[f"epic_synthesis_meta[{key}]"] = discarded_shape(
                legacy_value
            )
        return True
    canonical[key] = legacy_value
    return True


def _promote_legacy_meta_keys(
    canonical: dict[str, Any],
    legacy: dict[str, Any],
    report: RepairReport | None,
) -> bool:
    changed = False
    for key, legacy_value in legacy.items():
        if key in _META_UNION_KEYS:
            continue
        if _promote_legacy_meta_key(canonical, key, legacy_value, report):
            changed = True
    return changed


def _merge_epic_triage_meta(
    plan: dict[str, Any], legacy_meta: object, *, report: RepairReport | None = None
) -> bool:
    """Fold the legacy ``epic_synthesis_meta`` record into ``epic_triage_meta``.

    The containers are two eras of the SAME record, so one must never
    overwrite the other. The merge rule:

    - ``epic_triage_meta`` is canonical and wins every conflict.
    - ``triaged_ids`` and ``triage_stages`` union instead (see
      ``_META_UNION_KEYS``) — these are the triage baselines; losing them
      silently re-runs triage over already-dispositioned issues. A canonical
      container of the wrong shape is replaced by the union result, so the
      fold never writes a shape the readers cannot index.
    - Every other legacy key promotes only into an absent or ``None``
      canonical slot: a snapshot key such as ``last_run`` or ``dismissed_ids``
      keeps its newer canonical value, while a legacy-only key survives the
      fold.
    - A promoted CONTAINER that does not have its key's guarded shape is
      corruption: the readers hash or iterate these containers raw, and the
      fold runs after the normalizer's last pass, so the corrupt value would
      reach them (``set(42)`` raises ``TypeError``). It folds in as the
      shape's empty default — what the repair authority uses for a corrupt
      container — never as the corrupt value. The key set comes from
      ``normalize._META_CONTAINER_SHAPES``, so the fold and the repair can
      never disagree about which keys are guarded.
    - Both sides have their legacy aliases renamed onto the canonical names
      before the fold, so the union compares like with like and the merged
      container never carries a stale alias.
    - A non-dict legacy container is corruption: it contributes nothing and
      never replaces the canonical record; its loss is recorded, like every
      corrupt-shape substitution the fold performs, when a report is passed.
    - Without a canonical dict (direct ladder callers that skip the container
      repair), a dict legacy meta becomes the canonical container — the
      pre-merge upgrade behavior.

    Returns True when ``epic_triage_meta`` changed.
    """
    legacy = legacy_meta if isinstance(legacy_meta, dict) else None
    _record_non_dict_legacy_meta(legacy_meta, legacy, report)
    canonical = plan.get("epic_triage_meta")
    if not isinstance(canonical, dict):
        return _adopt_legacy_triage_meta(plan, legacy)

    changed = _rename_legacy_meta_keys(canonical)
    if legacy is None:
        return changed
    changed = _rename_legacy_meta_keys(legacy) or changed
    changed = _merge_meta_union_keys(canonical, legacy, report) or changed
    changed = _promote_legacy_meta_keys(canonical, legacy, report) or changed
    return changed


_STEP_TITLE_LIMIT = 120
_STEP_DETAIL_SEPARATORS = (". ", ".\n", ".\t")


def _action_step_from_string(step: str) -> dict[str, Any]:
    if len(step) <= _STEP_TITLE_LIMIT:
        return {"title": step}
    for sep in _STEP_DETAIL_SEPARATORS:
        pos = step.find(sep)
        if pos == -1:
            continue
        title = step[: pos + 1].strip()
        detail = step[pos + len(sep) :].strip()
        if detail:
            return {"title": title, "detail": detail}
        return {"title": title}
    return {"title": step}


def _migrate_action_steps_to_v8(cluster: dict[str, Any]) -> bool:
    """Convert flat string action_steps to ActionStep dicts."""
    steps = cluster.get("action_steps")
    if not isinstance(steps, list) or not steps:
        return False
    changed = False
    for i, step in enumerate(steps):
        if isinstance(step, str):
            steps[i] = _action_step_from_string(step)
            changed = True
    return changed


__all__ = [
    "_cleanup_synthesis_meta",
    "_drop_legacy_plan_keys",
    "_has_synthesis_artifacts",
    "_migrate_action_steps_to_v8",
    "_merge_epic_triage_meta",
]
