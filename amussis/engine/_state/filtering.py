"""State filtering, ignore rules, and issue pattern matching."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

__all__ = [
    "issue_in_scan_scope",
    "open_scope_breakdown",
    "path_scoped_issues",
    "is_ignored",
    "matched_ignore_pattern",
    "IgnoreSet",
    "issue_suppression_fingerprint",
    "merge_group_adjacency",
    "merge_group_representative",
    "remove_ignored_issues",
]

from amussis.base.discovery.file_paths import rel
from amussis.engine.contracts.issues import Issue, utc_now
from amussis.engine.contracts.state_reads import preserve_integrity_target
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._state.filtering_helpers import (
    apply_occurrence_rekeys as _apply_occurrence_rekeys,
    disposition_issue_ids as _disposition_issue_ids,
    is_open_unsuppressed as _is_open_unsuppressed,
    merge_links_for_node as _merge_links_for_node,
    occurrence_groups as _occurrence_groups,
    occurrence_unit_pairs as _occurrence_unit_pairs,
    reachable_merge_component as _reachable_merge_component,
    remap_merge_group_edges as _remap_merge_group_edges,
    strip_occurrence as _strip_occurrence,
)
from amussis.engine._state.schema import (
    ensure_state_defaults,
    validate_state_invariants,
)
from amussis.engine._state.scope import (
    issue_in_scan_scope as _issue_in_scan_scope,
    open_scope_breakdown as _open_scope_breakdown,
    path_scoped_issues as _path_scoped_issues,
    scan_path_of,
)


def path_scoped_issues(
    issues: dict[str, Issue],
    scan_path: str | None,
) -> dict[str, Issue]:
    """Filter issues to those within the given scan path."""
    return _path_scoped_issues(issues, scan_path)


def issue_in_scan_scope(file_path: str, scan_path: str | None) -> bool:
    """Return True when a file path belongs to the active scan scope."""
    return _issue_in_scan_scope(file_path, scan_path)


def open_scope_breakdown(
    issues: dict[str, Issue],
    scan_path: str | None,
    *,
    detector: str | None = None,
) -> dict[str, int]:
    """Return open-issue counts split by in-scope vs out-of-scope carryover."""
    return _open_scope_breakdown(
        issues,
        scan_path,
        detector=detector,
    )


_FINGERPRINT_EXCLUDED_DETAIL_KEYS = {
    "col",
    "column",
    "end_column",
    "end_line",
    "evidence_lines",
    "file",
    "filepath",
    "line",
    "path",
    "related_files",
    "source",
    # Informational-only import metadata (cross-dimension duplicate
    # visibility): never part of a finding's identity, so annotating a
    # finding cannot churn its suppression fingerprint.
    "cross_dimension_flags",
    "cross_dimension_duplicate_of",
}


def _issue_name(issue_id: str, file: str, detector: str) -> str:
    prefix = f"{detector}::{file}::"
    if issue_id.startswith(prefix):
        return issue_id[len(prefix):]
    parts = issue_id.split("::")
    return parts[-1] if len(parts) > 2 else ""


def _stable_detail(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _stable_detail(child)
            for key, child in sorted(value.items(), key=lambda item: str(item[0]))
            if str(key) not in _FINGERPRINT_EXCLUDED_DETAIL_KEYS
        }
    if isinstance(value, list):
        return [_stable_detail(child) for child in value[:20]]
    if isinstance(value, tuple):
        return [_stable_detail(child) for child in value[:20]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def issue_suppression_fingerprint(issue: Mapping[str, Any]) -> str:
    """Return a path-independent fingerprint for a detector finding."""
    issue_id = str(issue.get("id") or "")
    file = str(issue.get("file") or "")
    detector = str(issue.get("detector") or issue_id.split("::", 1)[0] or "unknown")
    payload = {
        "detector": detector,
        "name": _issue_name(issue_id, file, detector),
        "summary": str(issue.get("summary") or ""),
        "detail": _stable_detail(issue.get("detail") or {}),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def merge_group_adjacency(
    work_items: Mapping[str, Any],
    legacy_primary_of: Callable[[str], str | None] | None = None,
) -> dict[str, set[str]]:
    """Build the undirected merge edges from every row.

    Attestations point duplicates at primaries and member lists point
    primaries at members, so edges run in both directions; build this
    once per pass because reopens only advance status and never touch
    the edge sources, and legacy rows resolve through the fallback.
    """
    adjacency: dict[str, set[str]] = {}
    for node_id, node in work_items.items():
        if not isinstance(node, Mapping):
            continue
        for neighbor_id in _merge_links_for_node(node_id, node, legacy_primary_of):
            adjacency.setdefault(node_id, set()).add(neighbor_id)
            adjacency.setdefault(neighbor_id, set()).add(node_id)
    return adjacency


def merge_group_representative(
    duplicate_id: str,
    work_items: Mapping[str, Any],
    legacy_primary_of: Callable[[str], str | None] | None = None,
    adjacency: dict[str, set[str]] | None = None,
) -> str:
    """Return the open work item that still represents a merged duplicate.

    A duplicate merged by ``review --merge`` stays closed only while some
    member of its merge group is still an open, unsuppressed work item.
    Membership is the connected component of undirected merge edges:
    ``resolution_attestation.merged_into`` points a duplicate at its
    primary, and a primary's ``detail.merged_from`` lists its members,
    so edges run in both directions. Searching the whole group means a
    refresh that replaces the primary's detail cannot dissolve it --
    the duplicates' own attestations still connect them -- and a
    sibling listed only under a closed intermediate primary is still
    found. Legacy rows whose attestation has no ``merged_into`` resolve
    through ``legacy_primary_of``. Callers that decide many rows in one
    pass can build the adjacency once with ``merge_group_adjacency``
    and pass it in. Return the first open, unsuppressed
    item sorted by id -- ``""`` when nothing represents the concept
    anymore, in which case the duplicate itself should reopen as the
    group's stand-in. Targets missing from state and cycles are dead
    ends; the search is deterministic for any state shape.
    """
    if adjacency is None:
        adjacency = merge_group_adjacency(work_items, legacy_primary_of)
    component = _reachable_merge_component(duplicate_id, adjacency)
    candidates = sorted(
        nid for nid in component if _is_open_unsuppressed(work_items.get(nid))
    )
    return candidates[0] if candidates else ""

def _metadata_fingerprints(
    pattern: str,
    ignore_metadata: Mapping[str, Any] | None,
) -> set[str]:
    if not ignore_metadata:
        return set()
    raw = ignore_metadata.get(pattern)
    if not isinstance(raw, Mapping):
        return set()
    fingerprints = raw.get("fingerprints", [])
    if not isinstance(fingerprints, list):
        return set()
    return {str(value) for value in fingerprints if value}


def is_ignored(
    issue_id: str,
    file: str,
    ignore_patterns: list[str],
    *,
    issue: Mapping[str, Any] | None = None,
    ignore_metadata: Mapping[str, Any] | None = None,
) -> bool:
    """Check if a issue matches any ignore pattern (glob, ID prefix, or file path)."""
    return (
        matched_ignore_pattern(
            issue_id,
            file,
            ignore_patterns,
            issue=issue,
            ignore_metadata=ignore_metadata,
        )
        is not None
    )


class IgnoreSet:
    """An ignore-pattern list compiled once for a batch of match calls.

    ``matched_ignore_pattern`` re-anchored every path pattern with
    :func:`~amussis.base.discovery.file_paths.rel` on every call — per issue,
    per pattern — although neither the pattern list nor the project root
    changes during a merge. Compiling hoists the ``rel()`` resolution and the
    metadata-fingerprint extraction out of the loop. Pattern order, the
    first-match-wins rule and the returned *original* pattern string are
    unchanged, so ``suppression_pattern`` records exactly what it recorded
    before. The suppression fingerprint stays lazy: it is a pure function of
    the issue and computing it only when a ``::`` pattern is actually reached
    cannot change any outcome. A merge that already hashed an issue while
    rebuilding the ignore metadata can hand the result in through
    ``fingerprints`` (``issue id -> fingerprint``) so the value is computed
    once per issue per merge instead of once per consumer.
    """

    __slots__ = ("_entries", "_fingerprints")

    def __init__(
        self,
        ignore_patterns: list[str],
        ignore_metadata: Mapping[str, Any] | None = None,
        *,
        fingerprints: Mapping[str, str] | None = None,
    ) -> None:
        self._fingerprints = fingerprints
        entries: list[tuple[str, str, str | set[str] | tuple[str, ...]]] = []
        for pattern in ignore_patterns:
            if "*" in pattern:
                kind = "glob_id" if "::" in pattern else "glob_file"
                entries.append((kind, pattern, pattern))
                continue
            if "::" in pattern:
                entries.append(
                    ("prefix", pattern, _metadata_fingerprints(pattern, ignore_metadata))
                )
                continue
            raw_base = pattern.rstrip("/")
            rel_base = rel(pattern).rstrip("/")
            entries.append(
                ("path", pattern, tuple(base for base in (raw_base, rel_base) if base))
            )
        self._entries = tuple(entries)

    def match(
        self,
        issue_id: str,
        file: str,
        *,
        issue: Mapping[str, Any] | None = None,
    ) -> str | None:
        """Return the original ignore pattern that matched, if any."""
        fingerprint: str | None = None
        fingerprint_computed = False
        for kind, pattern, data in self._entries:
            if kind == "prefix":
                if issue_id.startswith(pattern):
                    return pattern
                if not fingerprint_computed:
                    fingerprint = self._cached_fingerprint(issue_id, issue)
                    fingerprint_computed = True
                if fingerprint and fingerprint in cast(set[str], data):
                    return pattern
                continue
            if self._match_non_prefix(kind, data, issue_id, file):
                return pattern
        return None

    def _cached_fingerprint(
        self,
        issue_id: str,
        issue: Mapping[str, Any] | None,
    ) -> str | None:
        cached = self._fingerprint_from_cache(issue_id, issue)
        if cached is not None:
            return cached
        if issue:
            return issue_suppression_fingerprint(issue)
        return None

    def _fingerprint_from_cache(
        self,
        issue_id: str,
        issue: Mapping[str, Any] | None,
    ) -> str | None:
        if not self._fingerprints:
            return None
        fingerprint = self._fingerprints.get(issue_id)
        if fingerprint is not None or issue is None:
            return fingerprint
        payload_id = str(issue.get("id") or "")
        if not payload_id or payload_id == issue_id:
            return None
        return self._fingerprints.get(payload_id)

    @staticmethod
    def _match_non_prefix(
        kind: str,
        data: str | set[str] | tuple[str, ...],
        issue_id: str,
        file: str,
    ) -> bool:
        if kind == "glob_id":
            return fnmatch.fnmatch(issue_id, cast(str, data))
        if kind == "glob_file":
            return fnmatch.fnmatch(file, cast(str, data))
        return any(
            file == base or file.startswith(base + "/")
            for base in cast(tuple[str, ...], data)
        )


def matched_ignore_pattern(
    issue_id: str,
    file: str,
    ignore_patterns: list[str],
    *,
    issue: Mapping[str, Any] | None = None,
    ignore_metadata: Mapping[str, Any] | None = None,
) -> str | None:
    """Return the ignore pattern that matched, if any."""
    return IgnoreSet(ignore_patterns, ignore_metadata).match(issue_id, file, issue=issue)


def remove_ignored_issues(state: StateModel, pattern: str) -> int:
    """Suppress issues matching an ignore pattern. Returns count affected."""
    ensure_state_defaults(state)
    matcher = IgnoreSet([pattern])
    matched_ids = [
        issue_id
        for issue_id, issue in state["work_items"].items()
        if matcher.match(issue_id, issue["file"]) is not None
    ]
    now = utc_now()
    for issue_id in matched_ids:
        issue = state["work_items"][issue_id]
        issue["suppressed"] = True
        issue["suppressed_at"] = now
        issue["suppression_pattern"] = pattern
    from amussis.engine._scoring.state_integration import (
        recompute_stats as _recompute_stats,
    )

    _recompute_stats(
        state,
        scan_path=scan_path_of(state),
        subjective_integrity_target=preserve_integrity_target(state),
    )
    validate_state_invariants(state)
    return len(matched_ids)


_HEX8_RE = re.compile(r'^[0-9a-f]{8}$')


def _reconcile_occurrences(existing: dict, current_ids: Iterable[str]) -> dict[str, str]:
    """Pair old occurrences by match unit (§4): index order, except a
    shrinking unit puts disposition-carrying records on the earliest slots.
    Survivors re-key in place (status/notes untouched); re-keys staged."""
    # Dedupe refreshes before grouping so a repeated id cannot evict records.
    incoming_groups = _occurrence_groups(dict.fromkeys(str(i) for i in current_ids))
    existing_groups = _occurrence_groups(existing.keys())
    disposition_ids = _disposition_issue_ids(existing)
    rekeys: list[tuple[str, str]] = []
    for unit, incoming in incoming_groups.items():
        members = existing_groups.get(unit)
        if not members:
            continue
        rekeys.extend(_occurrence_unit_pairs(incoming, members, disposition_ids))
    mapping = dict(rekeys)
    _apply_occurrence_rekeys(existing, rekeys)
    _remap_merge_group_edges(existing, mapping)
    return mapping


def _matches_issue_path(issue: dict[str, str], pattern: str) -> bool:
    """Match against the issue's detector name or file path."""
    return (
        issue.get("detector") == pattern
        or issue["file"] == pattern
        or issue["file"].startswith(pattern.rstrip("/") + "/")
    )


def _matches_issue_name_segment(issue_id: str, pattern: str) -> bool:
    """Match against the name segment; hashed ids match descriptive name.

    ``#N`` strips before compares (exact ``#N`` patterns still match)."""
    if "::" in pattern or "::" not in issue_id:
        return False
    segments = issue_id.split("::")
    name_segment = segments[-1]
    if name_segment == pattern:
        return True
    stripped_last = _strip_occurrence(name_segment)
    if stripped_last == pattern:
        return True
    if len(segments) < 3:
        return False
    if _HEX8_RE.match(stripped_last):
        return _strip_occurrence(segments[-2]) == pattern
    return bool(_HEX8_RE.match(name_segment)) and _strip_occurrence(segments[-2]) == pattern


def _matches_hex8_suffix(issue_id: str, pattern: str) -> bool:
    """Match an 8-char lowercase hex suffix against the issue id tail."""
    if not _HEX8_RE.match(pattern):
        return False
    return (
        issue_id.endswith("::" + pattern)
        or _strip_occurrence(issue_id.rsplit("::", 1)[-1]) == pattern
    )


def _matches_pattern(issue_id: str, issue: dict[str, str], pattern: str) -> bool:
    """Check if a issue matches by ID, glob, prefix, detector, suffix, or path."""
    if issue_id == pattern:
        return True
    if "*" in pattern and fnmatch.fnmatch(issue_id, pattern):
        return True
    if "::" in pattern and issue_id.startswith(pattern):
        return True
    if _matches_hex8_suffix(issue_id, pattern):
        return True
    if _matches_issue_path(issue, pattern):
        return True
    return _matches_issue_name_segment(issue_id, pattern)
