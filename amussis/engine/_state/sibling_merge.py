"""Pure sibling-document merge for state consolidation.

Extracted from ``state_consolidation`` (the transaction/locking shell)
so the merge stays leaf-sized: dict-in/dict-out, no IO, no locks.
First occurrence wins in the merged view (target first, then siblings
in order), but a *differing* collision blocks rotation of its source —
the loser record survives only in that sibling file, so consuming it
would silently discard a disposition. Deep-equal records are not
collisions (crash-retry re-merge rotates normally).
"""

from __future__ import annotations

import copy
import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from amussis.base.config.operator import OPERATOR_SCOPE_KEYS
from amussis.engine._state.id_migration import normalize_lang_scan_entry
from amussis.engine.contracts.state_types import SCAN_METADATA_RESERVED_KEYS
from amussis.engine.state_lang import resolve_state_lang

logger = logging.getLogger(__name__)


class MergeOutcome(NamedTuple):
    """Result of one sibling merge.

    ``differing`` counts records that collide with different content
    (deep-equal records are not collisions). ``blocked`` maps a source
    that must NOT rotate — its differing records survive only in that
    file — to the colliding ids/labels, for the operator warning.
    """

    differing: int
    blocked: dict[Path, tuple[str, ...]]


_PER_LANG_MAP_KEYS = (
    "potentials", "codebase_metrics", "scan_completeness", "lang_capabilities",
    "scan_coverage",
)
# Doc-level keys by ownership: audit lists UNION; user maps fill-missing;
# all else is per-scan analytics recomputed whole-doc at the next scan.
_AUDIT_LIST_KEYS = ("attestation_log", "assessment_import_audit")
_FILL_MISSING_MAP_KEYS = (
    "subjective_assessments", "subjective_integrity", "runner_usage",
    "concern_dismissals", "dimension_contexts", "dimension_scores",
)
# Persisted scores are display state, not per-scan scratch: fill-missing
# (target 0/absent lacks the field; first source carrying it wins).
_SCORE_SCALAR_KEYS = ("overall_score", "objective_score", "strict_score", "verified_strict_score")
_HISTORY_CAP = 20


def _filename_lang(path: Path) -> str | None:
    stem = path.stem
    if stem.startswith("state-") and len(stem) > len("state-"):
        return stem[len("state-"):].strip().lower() or None
    return None


def _source_lang(document: dict[str, Any], path: Path) -> str:
    lang = _filename_lang(path) or resolve_state_lang(document)
    if lang is None or lang in SCAN_METADATA_RESERVED_KEYS:
        return "unknown"
    return lang


def _source_entry(document: dict[str, Any], lang: str) -> dict[str, Any] | None:
    """One source's scan ledger as a v5 entry, from either document shape."""
    metadata = document.get("scan_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    raw_entry = metadata.get(lang)
    if isinstance(raw_entry, dict):
        return normalize_lang_scan_entry(raw_entry)
    if any(key in document for key in ("last_scan", "scan_count", "scan_path")) or (
        "last_deferred_scan" in metadata or "deferred_scans_since_boundary" in metadata
    ):
        return normalize_lang_scan_entry(
            {
                "scan_path": document.get("scan_path"),
                "last_scan": document.get("last_scan"),
                "scan_count": document.get("scan_count", 0),
                "deferred_scans_since_boundary": metadata.get(
                    "deferred_scans_since_boundary", 0
                ),
                "last_deferred_scan": metadata.get("last_deferred_scan"),
            }
        )
    return None


def _absorb_source_config(target: dict[str, Any], document: dict[str, Any]) -> None:
    """Union a source's embedded ``config`` into the target, target-first.

    Sources fill missing keys (lists append, dicts recurse); operator-
    scoped keys are dropped with a warning: the repo cannot set operator config.
    """
    source_config = document.get("config")
    if not isinstance(source_config, dict) or not source_config:
        return
    target_config = target.get("config")
    if not isinstance(target_config, dict):
        target_config = target["config"] = {}
    for key, value in source_config.items():
        if key in OPERATOR_SCOPE_KEYS:
            logger.warning(
                "Ignoring operator-scoped key %r in consolidated state "
                "config: set it deliberately with the attested command "
                "if you reviewed it.",
                key,
            )
            continue
        _fill_config_key(target_config, key, value)


def _fill_config_key(target_config: dict[str, Any], key: str, value: Any) -> None:
    if key not in target_config:
        target_config[key] = copy.deepcopy(value)
        return
    current = target_config[key]
    if isinstance(value, list) and isinstance(current, list):
        _append_missing_config_items(current, value)
        return
    if isinstance(value, dict) and isinstance(current, dict):
        _fill_config_mapping(current, value)


def _append_missing_config_items(target: list[Any], items: list[Any]) -> None:
    for item in items:
        if item not in target:
            target.append(copy.deepcopy(item))


def _fill_config_mapping(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        _fill_config_key(target, key, value)


@dataclass
class _MergeState:
    """Mutable merge bookkeeping shared by the stage helpers."""

    target: dict[str, Any]
    sources: list[tuple[Path, dict[str, Any]]]
    collisions: int = 0
    blocked: dict[Path, list[str]] = field(default_factory=dict)

    def collide(self, path: Path, label: str) -> None:
        self.collisions += 1
        self.blocked.setdefault(path, []).append(label)

    def collide_once(self, path: Path, label: str) -> None:
        if label not in self.blocked.get(path, []):
            self.collide(path, label)


def _merge_work_items(state: _MergeState) -> None:
    target = state.target
    items = target.get("work_items")
    if not isinstance(items, dict):
        items = {}
        target["work_items"] = items
    for path, document in state.sources:
        raw_items = document.get("work_items") or document.get("issues")
        if not isinstance(raw_items, dict):
            continue
        for issue_id, record in raw_items.items():
            if issue_id not in items:
                items[issue_id] = record
            elif items[issue_id] != record:
                state.collide(path, str(issue_id))
    target["issues"] = items


def _merge_per_lang_maps(state: _MergeState) -> None:
    target = state.target
    for key in _PER_LANG_MAP_KEYS:
        target_map = target.get(key)
        if not isinstance(target_map, dict):
            target_map = {}
            target[key] = target_map
        for path, document in state.sources:
            _merge_per_lang_source(state, key, target_map, path, document)


def _merge_per_lang_source(
    state: _MergeState,
    key: str,
    target_map: dict[str, Any],
    path: Path,
    document: dict[str, Any],
) -> None:
    source_map = document.get(key)
    if not isinstance(source_map, dict):
        return
    for lang, value in source_map.items():
        if lang not in target_map:
            target_map[lang] = value
        elif target_map[lang] != value:
            state.collide(path, f"{key}:{lang}")


def _row_identity(row: Any) -> str:
    return json.dumps(row, sort_keys=True, default=str)


def _merge_audit_lists(state: _MergeState) -> None:
    target = state.target
    for key in _AUDIT_LIST_KEYS:
        audit_rows = target.get(key)
        if not isinstance(audit_rows, list):
            audit_rows = []
        audit_seen = {_row_identity(row) for row in audit_rows}
        for _path, document in state.sources:
            source_rows = document.get(key)
            if isinstance(source_rows, list):
                _merge_audit_rows(audit_rows, audit_seen, source_rows)
        if audit_rows or key in target:
            target[key] = audit_rows


def _merge_audit_rows(
    audit_rows: list[Any],
    audit_seen: set[str],
    source_rows: list[Any],
) -> None:
    for row in source_rows:
        identity = _row_identity(row)
        if identity not in audit_seen:
            audit_seen.add(identity)
            audit_rows.append(row)


def _merge_fill_missing_maps(state: _MergeState) -> None:
    target = state.target
    # reminder_history counters take the max per key: neither file's
    # cadence state may regress to the staler value.
    for key in (*_FILL_MISSING_MAP_KEYS, "reminder_history"):
        filled = target.get(key)
        if not isinstance(filled, dict):
            filled = {}
        _merge_fill_missing_map(
            state, key, filled, keep_max=key == "reminder_history"
        )
        if filled or key in target:
            target[key] = filled


def _merge_fill_missing_map(
    state: _MergeState,
    key: str,
    filled: dict[str, Any],
    *,
    keep_max: bool,
) -> None:
    for _path, document in state.sources:
        source_map = document.get(key)
        if isinstance(source_map, dict):
            _merge_fill_missing_source(filled, source_map, keep_max=keep_max)


def _merge_fill_missing_source(
    filled: dict[str, Any],
    source_map: dict[str, Any],
    *,
    keep_max: bool,
) -> None:
    for entry_key, value in source_map.items():
        current = filled.get(entry_key)
        if keep_max and type(current) is int and type(value) is int:
            filled[entry_key] = max(current, value)
        else:
            filled.setdefault(entry_key, value)


def _is_usable_score(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, float):
        return math.isfinite(value) and bool(value)
    return False


def _merge_score_scalars(state: _MergeState) -> None:
    target = state.target
    for key in _SCORE_SCALAR_KEYS:
        if target.get(key):
            continue
        for _path, document in state.sources:
            value = document.get(key)
            if _is_usable_score(value):
                target[key] = value
                break


def _comparable_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in plan.items() if key not in ("created", "updated")
    }


def _propagate_forward_incompatible(
    target: dict[str, Any], source: dict[str, Any]
) -> None:
    if source.get("_forward_incompatible"):
        target["_forward_incompatible"] = True


def _merge_plans(state: _MergeState) -> None:
    from amussis.engine._state.plan_fold import _plan_has_content

    target = state.target
    target_plan = target.get("plan")
    if not isinstance(target_plan, dict):
        target_plan = {}
        target["plan"] = target_plan
    target_has_plan = _plan_has_content(target_plan)
    _propagate_forward_incompatible(target, target_plan)
    for path, document in state.sources:
        source_plan = document.get("plan")
        _propagate_forward_incompatible(target, document)
        if not isinstance(source_plan, dict) or not _plan_has_content(source_plan):
            continue
        _propagate_forward_incompatible(target, source_plan)
        if not target_has_plan:
            target_plan = copy.deepcopy(source_plan)
            target["plan"] = target_plan
            target_has_plan = True
        elif _comparable_plan(target_plan) != _comparable_plan(source_plan):
            state.collide(path, "plan")


def _merge_explicit_scan_metadata(
    state: _MergeState,
    path: Path,
    metadata: dict[str, Any],
    source_metadata: dict[str, Any],
) -> bool:
    absorbed = False
    for entry_lang, raw_entry in source_metadata.items():
        if entry_lang in SCAN_METADATA_RESERVED_KEYS or not isinstance(raw_entry, dict):
            continue
        normalized = normalize_lang_scan_entry(raw_entry)
        existing = metadata.get(entry_lang)
        if existing is None:
            metadata[entry_lang] = normalized
            absorbed = True
        elif normalize_lang_scan_entry(existing) != normalized:
            state.collide(path, f"scan_metadata:{entry_lang}")
    return absorbed


def _merge_fallback_scan_metadata(
    state: _MergeState,
    path: Path,
    document: dict[str, Any],
    metadata: dict[str, Any],
) -> None:
    lang = _source_lang(document, path)
    entry = _source_entry(document, lang)
    if entry is None:
        return
    existing = metadata.get(lang)
    if existing is None:
        metadata[lang] = entry
    elif normalize_lang_scan_entry(existing) != entry:
        state.collide_once(path, f"scan_metadata:{lang}")


def _merge_scan_metadata(state: _MergeState) -> None:
    metadata = state.target.get("scan_metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        state.target["scan_metadata"] = metadata
    for path, document in state.sources:
        absorbed = False
        source_metadata = document.get("scan_metadata")
        if isinstance(source_metadata, dict):
            absorbed = _merge_explicit_scan_metadata(
                state, path, metadata, source_metadata
            )
        if absorbed:
            continue
        _merge_fallback_scan_metadata(state, path, document, metadata)


def _merge_scan_history(state: _MergeState) -> None:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    history_sources = [state.target.get("scan_history")]
    history_sources.extend(
        document.get("scan_history") for _path, document in state.sources
    )
    for history in history_sources:
        if not isinstance(history, list):
            continue
        for row in history:
            if not isinstance(row, dict):
                continue
            identity = _row_identity(row)
            if identity not in seen:
                seen.add(identity)
                rows.append(row)
    rows.sort(
        key=lambda row: (
            str(row.get("timestamp") or ""),
            str(row.get("lang") or ""),
        )
    )
    state.target["scan_history"] = rows[-_HISTORY_CAP:]


def merge_sibling_documents(
    target: dict[str, Any], sources: list[tuple[Path, dict[str, Any]]]
) -> MergeOutcome:
    """Merge raw sibling documents into the normalized *target* in place.

    First occurrence wins (target first, then siblings in order) for the
    merged view — work items by id, per-lang maps/ledgers by language,
    history and audit rows identity-deduped, doc-level keys by ownership
    class — but a *differing* collision (deep-unequal record or
    whole-entry map value) blocks rotation of its source: the loser
    record survives only in that sibling file, so consuming it would
    silently discard a disposition. Deep-equal records are not
    collisions (crash-retry re-merge rotates normally).
    """
    state = _MergeState(target, sources)
    _merge_work_items(state)
    _merge_per_lang_maps(state)
    _merge_audit_lists(state)
    _merge_fill_missing_maps(state)
    _merge_score_scalars(state)
    for _path, document in sources:
        _absorb_source_config(target, document)
    _merge_plans(state)
    _merge_scan_metadata(state)
    _merge_scan_history(state)
    return MergeOutcome(
        differing=state.collisions,
        blocked={
            path: tuple(dict.fromkeys(labels))
            for path, labels in state.blocked.items()
        },
    )
