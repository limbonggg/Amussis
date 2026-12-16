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
    if isinstance(value, list) and isinstance(target_config[key], list):
        for item in value:
            if item not in target_config[key]:
                target_config[key].append(copy.deepcopy(item))
        return
    if isinstance(value, dict) and isinstance(target_config[key], dict):
        for nested_key, nested_value in value.items():
            _fill_config_key(target_config[key], nested_key, nested_value)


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
    items = target.get("work_items")
    if not isinstance(items, dict):
        items = {}
        target["work_items"] = items
    collisions = 0
    blocked: dict[Path, list[str]] = {}
    for path, document in sources:
        raw_items = document.get("work_items") or document.get("issues")
        if not isinstance(raw_items, dict):
            continue
        for issue_id, record in raw_items.items():
            if issue_id in items:
                if items[issue_id] != record:
                    collisions += 1
                    blocked.setdefault(path, []).append(str(issue_id))
            else:
                items[issue_id] = record
    target["issues"] = items

    for key in _PER_LANG_MAP_KEYS:
        target_map = target.get(key)
        if not isinstance(target_map, dict):
            target_map = {}
            target[key] = target_map
        for path, document in sources:
            source_map = document.get(key)
            if isinstance(source_map, dict):
                for lang, value in source_map.items():
                    if lang not in target_map:
                        target_map[lang] = value
                    elif target_map[lang] != value:
                        collisions += 1
                        blocked.setdefault(path, []).append(f"{key}:{lang}")

    for key in _AUDIT_LIST_KEYS:
        audit_rows = target.get(key)
        if not isinstance(audit_rows, list):
            audit_rows = []
        audit_seen = {json.dumps(row, sort_keys=True, default=str) for row in audit_rows}
        for _path, document in sources:
            source_rows = document.get(key)
            if isinstance(source_rows, list):
                for row in source_rows:
                    identity = json.dumps(row, sort_keys=True, default=str)
                    if identity not in audit_seen:
                        audit_seen.add(identity)
                        audit_rows.append(row)
        if audit_rows or key in target:
            target[key] = audit_rows
    # reminder_history counters take the max per key: neither file's
    # cadence state may regress to the staler value.
    for key in (*_FILL_MISSING_MAP_KEYS, "reminder_history"):
        filled = target.get(key)
        if not isinstance(filled, dict):
            filled = {}
        for path, document in sources:
            source_map = document.get(key)
            if isinstance(source_map, dict):
                for entry_key, value in source_map.items():
                    current = filled.get(entry_key)
                    if key == "reminder_history" and type(current) is int and type(value) is int:
                        filled[entry_key] = max(current, value)
                    elif entry_key in filled:
                        if filled[entry_key] != value:
                            collisions += 1
                            blocked.setdefault(path, []).append(f"{key}:{entry_key}")
                    else:
                        filled[entry_key] = value
        if filled or key in target:
            target[key] = filled
    for key in _SCORE_SCALAR_KEYS:
        if not target.get(key):
            for _path, document in sources:
                value = document.get(key)
                finite = isinstance(value, int) or isinstance(value, float) and math.isfinite(value)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value and finite:
                    target[key] = value
                    break

    for _path, document in sources:
        _absorb_source_config(target, document)

    from amussis.engine._state.plan_fold import _plan_has_content

    def _comparable(plan: dict[str, Any]) -> dict[str, Any]:
        return {
            key: value
            for key, value in plan.items()
            if key not in ("created", "updated")
        }

    target_plan = target.get("plan")
    if not isinstance(target_plan, dict):
        target_plan = {}
        target["plan"] = target_plan
    target_has_plan = _plan_has_content(target_plan)
    if target_plan.get("_forward_incompatible"):
        target["_forward_incompatible"] = True
    for path, document in sources:
        source_plan = document.get("plan")
        if document.get("_forward_incompatible"):
            target["_forward_incompatible"] = True
        if not isinstance(source_plan, dict) or not _plan_has_content(source_plan):
            continue
        if source_plan.get("_forward_incompatible"):
            target["_forward_incompatible"] = True
        if not target_has_plan:
            target_plan = copy.deepcopy(source_plan)
            target["plan"] = target_plan
            target_has_plan = True
        elif _comparable(target_plan) != _comparable(source_plan):
            collisions += 1
            blocked.setdefault(path, []).append("plan")

    metadata = target.get("scan_metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        target["scan_metadata"] = metadata
    for path, document in sources:
        absorbed = False
        source_metadata = document.get("scan_metadata")
        if isinstance(source_metadata, dict):
            for entry_lang, raw_entry in source_metadata.items():
                if entry_lang in SCAN_METADATA_RESERVED_KEYS or not isinstance(
                    raw_entry, dict
                ):
                    continue
                normalized = normalize_lang_scan_entry(raw_entry)
                existing = metadata.get(entry_lang)
                if existing is None:
                    metadata[entry_lang] = normalized
                    absorbed = True
                elif normalize_lang_scan_entry(existing) != normalized:
                    collisions += 1
                    blocked.setdefault(path, []).append(
                        f"scan_metadata:{entry_lang}"
                    )
        if absorbed:
            continue
        lang = _source_lang(document, path)
        entry = _source_entry(document, lang)
        if entry is None:
            continue
        existing = metadata.get(lang)
        if existing is None:
            metadata[lang] = entry
        elif normalize_lang_scan_entry(existing) != entry:
            label = f"scan_metadata:{lang}"
            if label not in blocked.get(path, []):
                collisions += 1
                blocked.setdefault(path, []).append(label)

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    history_sources = [target.get("scan_history")]
    history_sources.extend(document.get("scan_history") for _p, document in sources)
    for history in history_sources:
        if not isinstance(history, list):
            continue
        for row in history:
            if not isinstance(row, dict):
                continue
            identity = json.dumps(row, sort_keys=True, default=str)
            if identity not in seen:
                seen.add(identity)
                rows.append(row)
    rows.sort(
        key=lambda row: (str(row.get("timestamp") or ""), str(row.get("lang") or ""))
    )
    target["scan_history"] = rows[-_HISTORY_CAP:]
    return MergeOutcome(
        differing=collisions,
        blocked={
            path: tuple(dict.fromkeys(labels)) for path, labels in blocked.items()
        },
    )
