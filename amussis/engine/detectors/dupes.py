"""Duplicate / near-duplicate function detection via body hashing + difflib similarity.

Output is clustered: N similar functions produce 1 entry (not N^2/2 pairwise entries).
Each entry contains a representative pair for display plus the full cluster membership.
"""

from __future__ import annotations

import difflib
import os
import time
from collections.abc import Iterator
from typing import TypeAlias, TypedDict

from amussis.engine.detectors.base import FunctionInfo
from amussis.engine.detectors.dupes_near import (
    _candidate_positions,
    _print_near_done_if_debug,
    _print_near_progress_if_due,
    _print_near_start_if_debug,
)

PairKey: TypeAlias = tuple[str, str]
MatchedPair: TypeAlias = tuple[int, int, float, str]

_DUPES_CACHE_VERSION = 2
_DUPES_CACHE_MAX_NEAR_PAIRS = 20_000
_DUPES_AUTOJUNK_MIN_LINES = 80
_DUPES_MIN_NEAR_LOC = 15
_TRUNCATION_PREFIX = "truncated_pair_count"
_TRUNCATION_TOTAL_KEY = "truncated_pairs_total"


class DuplicateMember(TypedDict):
    file: str
    name: str
    line: int
    loc: int


class DuplicateEntry(TypedDict):
    fn_a: DuplicateMember
    fn_b: DuplicateMember
    similarity: float
    kind: str
    cluster_size: int
    cluster: list[DuplicateMember]


class _CachedFunctionMeta(TypedDict):
    body_hash: str
    loc: int


class _CachedNearPair(TypedDict):
    a: str
    b: str
    similarity: float


def _build_clusters(
    pairs: list[MatchedPair], n: int
) -> list[list[int]]:
    """Union-find clustering from pairwise matches. Returns list of clusters (size >= 2)."""
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for i, j, _, _ in pairs:
        union(i, j)

    clusters: dict[int, list[int]] = {}
    for i in range(n):
        r = find(i)
        clusters.setdefault(r, []).append(i)
    return [c for c in clusters.values() if len(c) >= 2]


def _dupes_debug_settings() -> tuple[bool, int]:
    """Read dupes debug flags from environment."""
    debug = os.getenv("AMUSSIS_DUPES_DEBUG", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    try:
        debug_every = max(
            1, int(os.getenv("AMUSSIS_DUPES_DEBUG_EVERY", "100") or "100")
        )
    except ValueError:
        debug_every = 100
    return debug, debug_every


def _pair_key(fn_a: FunctionInfo, fn_b: FunctionInfo) -> PairKey:
    """Build a stable pair key for duplicate tracking."""
    return (_function_identity(fn_a), _function_identity(fn_b))


def _overlapping_source_spans(fn_a: FunctionInfo, fn_b: FunctionInfo) -> bool:
    """Whether two functions in one file claim overlapping valid source lines."""
    if fn_a.file != fn_b.file:
        return False
    a_start, a_end = fn_a.line, fn_a.end_line
    b_start, b_end = fn_b.line, fn_b.end_line
    if not isinstance(a_end, int) or not isinstance(b_end, int):
        return False
    if a_start < 1 or b_start < 1 or a_end < a_start or b_end < b_start:
        return False
    return max(a_start, b_start) < min(a_end, b_end)


def _function_identity(fn: FunctionInfo) -> str:
    """Build a stable identity token for one function."""
    end_line = fn.end_line
    if not isinstance(end_line, int):
        end_line = fn.line + fn.loc
    return f"{fn.file}:{fn.name}:{fn.line}:{end_line}"


def _build_function_cache_map(
    functions: list[FunctionInfo],
) -> tuple[dict[str, _CachedFunctionMeta], dict[str, int]]:
    """Build cache metadata and index map for function identities."""
    meta_by_id: dict[str, _CachedFunctionMeta] = {}
    index_by_id: dict[str, int] = {}
    for idx, fn in enumerate(functions):
        func_id = _function_identity(fn)
        meta_by_id[func_id] = {
            "body_hash": fn.body_hash,
            "loc": int(fn.loc),
        }
        index_by_id[func_id] = idx
    return meta_by_id, index_by_id


def _cached_function_unchanged(
    previous: object,
    meta: _CachedFunctionMeta,
) -> bool:
    if not isinstance(previous, dict):
        return False
    if previous.get("body_hash") != meta["body_hash"]:
        return False
    prev_loc = previous.get("loc")
    return isinstance(prev_loc, int) and prev_loc == meta["loc"]


def _changed_function_ids(
    function_meta: dict[str, _CachedFunctionMeta],
    cached_functions: dict[object, object],
) -> set[str]:
    return {
        func_id
        for func_id, meta in function_meta.items()
        if not _cached_function_unchanged(cached_functions.get(func_id), meta)
    }


def _cached_payload(
    cache: dict[str, object],
    threshold: float,
) -> tuple[dict[object, object], list[object]] | None:
    if cache.get("version") != _DUPES_CACHE_VERSION:
        return None
    cached_threshold = cache.get("threshold")
    if not isinstance(cached_threshold, int | float):
        return None
    if float(cached_threshold) != float(threshold):
        return None
    cached_functions = cache.get("functions")
    cached_near_pairs = cache.get("near_pairs")
    if not isinstance(cached_functions, dict) or not isinstance(cached_near_pairs, list):
        return None
    return cached_functions, cached_near_pairs


def _valid_cached_pair_fields(
    raw_pair: object,
    changed_ids: set[str],
) -> tuple[str, str, float] | None:
    if not isinstance(raw_pair, dict):
        return None
    left_id = raw_pair.get("a")
    right_id = raw_pair.get("b")
    similarity = raw_pair.get("similarity")
    if (
        not isinstance(left_id, str)
        or not isinstance(right_id, str)
        or not isinstance(similarity, int | float)
    ):
        return None
    if left_id in changed_ids or right_id in changed_ids:
        return None
    return left_id, right_id, float(similarity)


def _cached_pair_endpoints(
    left_id: str,
    right_id: str,
    index_by_id: dict[str, int],
) -> tuple[int, int] | None:
    left_idx = index_by_id.get(left_id)
    right_idx = index_by_id.get(right_id)
    if left_idx is None or right_idx is None or left_idx == right_idx:
        return None
    return left_idx, right_idx


def _restore_reusable_pairs(
    *,
    cached_near_pairs: list[object],
    changed_ids: set[str],
    functions: list[FunctionInfo],
    index_by_id: dict[str, int],
    seen_pairs: set[PairKey],
) -> list[MatchedPair]:
    reusable_pairs: list[MatchedPair] = []
    for raw_pair in cached_near_pairs:
        fields = _valid_cached_pair_fields(raw_pair, changed_ids)
        if fields is None:
            continue
        left_id, right_id, similarity = fields
        endpoints = _cached_pair_endpoints(left_id, right_id, index_by_id)
        if endpoints is None:
            continue
        left_idx, right_idx = endpoints
        left_fn = functions[left_idx]
        right_fn = functions[right_idx]
        if (
            _overlapping_source_spans(left_fn, right_fn)
            or left_fn.body_hash == right_fn.body_hash
        ):
            continue
        pair_key = _pair_key(left_fn, right_fn)
        if pair_key in seen_pairs:
            continue
        seen_pairs.add(pair_key)
        reusable_pairs.append((left_idx, right_idx, similarity, "near-duplicate"))
    return reusable_pairs


def _load_cached_near_pairs(
    *,
    cache: dict[str, object],
    threshold: float,
    functions: list[FunctionInfo],
    function_meta: dict[str, _CachedFunctionMeta],
    index_by_id: dict[str, int],
    seen_pairs: set[PairKey],
) -> tuple[list[MatchedPair], set[str] | None]:
    """Return reusable near-duplicate pairs and changed function identities.

    Returns ``([], None)`` when cache is missing/incompatible, signaling that
    near-duplicate pass should run in full mode.
    """
    payload = _cached_payload(cache, threshold)
    if payload is None:
        return [], None
    cached_functions, cached_near_pairs = payload
    changed_ids = _changed_function_ids(function_meta, cached_functions)
    reusable_pairs = _restore_reusable_pairs(
        cached_near_pairs=cached_near_pairs,
        changed_ids=changed_ids,
        functions=functions,
        index_by_id=index_by_id,
        seen_pairs=seen_pairs,
    )
    return reusable_pairs, changed_ids


def _store_dupes_cache(
    *,
    cache: dict[str, object],
    threshold: float,
    functions: list[FunctionInfo],
    function_meta: dict[str, _CachedFunctionMeta],
    pairs: list[MatchedPair],
) -> None:
    """Persist near-duplicate cache payload for reuse on next scan."""
    near_pairs: list[_CachedNearPair] = []
    for left_idx, right_idx, similarity, kind in pairs:
        if kind != "near-duplicate":
            continue
        left_id = _function_identity(functions[left_idx])
        right_id = _function_identity(functions[right_idx])
        near_pairs.append(
            {
                "a": left_id,
                "b": right_id,
                "similarity": round(float(similarity), 6),
            }
        )

    near_pairs.sort(key=lambda pair: (-pair["similarity"], pair["a"], pair["b"]))
    truncated = 0
    if len(near_pairs) > _DUPES_CACHE_MAX_NEAR_PAIRS:
        truncated = len(near_pairs) - _DUPES_CACHE_MAX_NEAR_PAIRS
        near_pairs = near_pairs[:_DUPES_CACHE_MAX_NEAR_PAIRS]

    cache.clear()
    cache.update(
        {
            "version": _DUPES_CACHE_VERSION,
            "threshold": float(threshold),
            "functions": function_meta,
            "near_pairs": near_pairs,
            _TRUNCATION_PREFIX: truncated,
        }
    )


def _exact_pairs_for_hash_group(
    idxs: list[int],
    functions: list[FunctionInfo],
    seen_pairs: set[PairKey],
) -> list[MatchedPair]:
    pairs: list[MatchedPair] = []
    for i_pos, left_idx in enumerate(idxs):
        for j_pos in range(i_pos + 1, len(idxs)):
            right_idx = idxs[j_pos]
            if _overlapping_source_spans(functions[left_idx], functions[right_idx]):
                continue
            pair_key = _pair_key(functions[left_idx], functions[right_idx])
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            pairs.append((left_idx, right_idx, 1.0, "exact"))
    return pairs


def _collect_exact_duplicate_pairs(
    functions: list[FunctionInfo],
    seen_pairs: set[PairKey],
) -> list[MatchedPair]:
    """Collect exact duplicate pairs (same normalized body hash)."""
    by_hash: dict[str, list[int]] = {}
    for idx, fn in enumerate(functions):
        by_hash.setdefault(fn.body_hash, []).append(idx)

    exact_pairs: list[MatchedPair] = []
    for idxs in by_hash.values():
        if len(idxs) >= 2:
            exact_pairs.extend(_exact_pairs_for_hash_group(idxs, functions, seen_pairs))
    return exact_pairs


class _NearPassCounters:
    __slots__ = ("candidates", "ratio_calls", "pruned_by_length")

    def __init__(self) -> None:
        self.candidates = 0
        self.ratio_calls = 0
        self.pruned_by_length = 0


def _near_pass_candidates(
    functions: list[FunctionInfo],
) -> list[tuple[int, FunctionInfo]]:
    candidates = [
        (idx, fn) for idx, fn in enumerate(functions) if fn.loc >= _DUPES_MIN_NEAR_LOC
    ]
    candidates.sort(
        key=lambda item: (
            item[1].loc,
            item[1].file,
            item[1].name,
            int(item[1].line),
        )
    )
    return candidates


def _near_pair_length_ok(
    normalized_line_counts: list[int],
    idx_a: int,
    idx_b: int,
    threshold: float,
) -> bool:
    len_a = normalized_line_counts[idx_a]
    len_b = normalized_line_counts[idx_b]
    if not len_a or not len_b:
        return False
    max_possible = (2 * min(len_a, len_b)) / (len_a + len_b)
    return not (max_possible < threshold)


def _near_match_ratio(
    lines_a: list[str],
    lines_b: list[str],
    threshold: float,
) -> tuple[bool, float | None]:
    """Return ``(ratio_called, accepted_ratio)`` for one candidate pair."""
    matcher = difflib.SequenceMatcher(
        None,
        lines_a,
        lines_b,
        autojunk=(
            len(lines_a) >= _DUPES_AUTOJUNK_MIN_LINES
            and len(lines_b) >= _DUPES_AUTOJUNK_MIN_LINES
        ),
    )
    if matcher.real_quick_ratio() < threshold:
        return False, None
    if matcher.quick_ratio() < threshold:
        return False, None
    ratio = matcher.ratio()
    if ratio >= threshold:
        return True, ratio
    return True, None


def _evaluate_near_pair(
    *,
    fn_a: FunctionInfo,
    fn_b: FunctionInfo,
    idx_a: int,
    idx_b: int,
    pair_key: PairKey,
    normalized_lines: list[list[str]],
    normalized_line_counts: list[int],
    threshold: float,
    seen_pairs: set[PairKey],
    counters: _NearPassCounters,
) -> MatchedPair | None:
    if _overlapping_source_spans(fn_a, fn_b):
        return None
    if pair_key in seen_pairs or fn_a.body_hash == fn_b.body_hash:
        return None
    if not _near_pair_length_ok(normalized_line_counts, idx_a, idx_b, threshold):
        counters.pruned_by_length += 1
        return None
    ratio_called, ratio = _near_match_ratio(
        normalized_lines[idx_a], normalized_lines[idx_b], threshold
    )
    if ratio_called:
        counters.ratio_calls += 1
    if ratio is None:
        return None
    seen_pairs.add(pair_key)
    return (idx_a, idx_b, ratio, "near-duplicate")


def _scan_near_candidates(
    large_idx: list[tuple[int, FunctionInfo]],
    normalized_lines: list[list[str]],
    normalized_line_counts: list[int],
    threshold: float,
    *,
    seen_pairs: set[PairKey],
    active_indices: set[int] | None,
    debug: bool,
    debug_every: int,
    near_start: float,
    counters: _NearPassCounters,
) -> list[MatchedPair]:
    near_pairs: list[MatchedPair] = []
    last_left: int | None = None
    for i_pos, j_pos in sorted(
        _candidate_positions(
            large_idx, normalized_lines, threshold, active_indices=active_indices
        )
    ):
        if i_pos != last_left:
            _print_near_progress_if_due(
                debug=debug,
                last_left=last_left,
                debug_every=debug_every,
                total=len(large_idx),
                candidates=counters.candidates,
                ratio_calls=counters.ratio_calls,
                matches=len(near_pairs),
                near_start=near_start,
            )
            last_left = i_pos
        idx_a, fn_a = large_idx[i_pos]
        idx_b, fn_b = large_idx[j_pos]
        counters.candidates += 1

        # Incremental iteration yielded only pairs touching an active
        # (changed/fingerprint) function, so the active gate already ran
        # before this pair key is built.
        pair_key = _pair_key(fn_a, fn_b)
        matched = _evaluate_near_pair(
            fn_a=fn_a,
            fn_b=fn_b,
            idx_a=idx_a,
            idx_b=idx_b,
            pair_key=pair_key,
            normalized_lines=normalized_lines,
            normalized_line_counts=normalized_line_counts,
            threshold=threshold,
            seen_pairs=seen_pairs,
            counters=counters,
        )
        if matched is not None:
            near_pairs.append(matched)
    return near_pairs


def _collect_near_duplicate_pairs(
    functions: list[FunctionInfo],
    threshold: float,
    *,
    seen_pairs: set[PairKey],
    active_indices: set[int] | None,
    debug: bool,
    debug_every: int,
) -> list[MatchedPair]:
    """Collect near-duplicate pairs using SequenceMatcher with pruning."""
    if active_indices is not None and not active_indices:
        return []
    large_idx = _near_pass_candidates(functions)
    normalized_lines = [fn.normalized.splitlines() for fn in functions]
    normalized_line_counts = [len(lines) for lines in normalized_lines]
    counters = _NearPassCounters()
    near_start = time.perf_counter()
    _print_near_start_if_debug(
        debug=debug,
        total_functions=len(functions),
        candidates_by_loc=len(large_idx),
        threshold=threshold,
    )
    near_pairs = _scan_near_candidates(
        large_idx,
        normalized_lines,
        normalized_line_counts,
        threshold,
        seen_pairs=seen_pairs,
        active_indices=active_indices,
        debug=debug,
        debug_every=debug_every,
        near_start=near_start,
        counters=counters,
    )
    _print_near_done_if_debug(
        debug=debug,
        candidates=counters.candidates,
        ratio_calls=counters.ratio_calls,
        pruned_by_length=counters.pruned_by_length,
        matches=len(near_pairs),
        near_start=near_start,
    )
    return near_pairs


def _member_order_key(fn: FunctionInfo) -> tuple[str, str, int]:
    """Total order over function members, independent of discovery order."""
    return (fn.file, fn.name, int(fn.line))


def _member_order_key_dict(member: DuplicateMember) -> tuple[str, str, int]:
    """Total order over a serialized duplicate member."""
    return (member["file"], member["name"], int(member["line"]))


def _duplicate_member(functions: list[FunctionInfo], idx: int) -> DuplicateMember:
    fn = functions[idx]
    return {
        "file": fn.file,
        "name": fn.name,
        "line": fn.line,
        "loc": fn.loc,
    }


def _iter_cluster_pair_choices(
    cluster: list[int],
    pair_lookup: dict[int, dict[int, tuple[float, str]]],
    functions: list[FunctionInfo],
) -> Iterator[tuple[float, PairKey, str, int, int]]:
    for left in cluster:
        for right, (similarity, kind) in pair_lookup.get(left, {}).items():
            if right not in cluster:
                continue
            left_id = _function_identity(functions[left])
            right_id = _function_identity(functions[right])
            pair_key: PairKey = (
                (left_id, right_id) if left_id <= right_id else (right_id, left_id)
            )
            yield similarity, pair_key, kind, left, right


def _pair_choice_is_better(
    similarity: float,
    pair_key: PairKey,
    best_similarity: float,
    best_key: PairKey | None,
) -> bool:
    if similarity < best_similarity:
        return False
    if similarity == best_similarity and best_key is not None:
        return pair_key < best_key
    return True


def _best_cluster_pair(
    cluster: list[int],
    pair_lookup: dict[int, dict[int, tuple[float, str]]],
    functions: list[FunctionInfo],
) -> tuple[int, int, float, str]:
    best_similarity = 0.0
    best_kind = "near-duplicate"
    best_a = best_b = cluster[0]
    best_key: PairKey | None = None
    for similarity, pair_key, kind, left, right in _iter_cluster_pair_choices(
        cluster, pair_lookup, functions
    ):
        if not _pair_choice_is_better(
            similarity, pair_key, best_similarity, best_key
        ):
            continue
        best_similarity = similarity
        best_kind = kind
        best_key = pair_key
        if _member_order_key(functions[left]) <= _member_order_key(functions[right]):
            best_a, best_b = left, right
        else:
            best_a, best_b = right, left
    return best_a, best_b, best_similarity, best_kind


def _build_duplicate_entries(
    functions: list[FunctionInfo],
    pairs: list[MatchedPair],
    clusters: list[list[int]],
) -> list[DuplicateEntry]:
    """Build cluster entries from matched duplicate pairs."""
    pair_lookup: dict[int, dict[int, tuple[float, str]]] = {}
    for i, j, similarity, kind in pairs:
        pair_lookup.setdefault(i, {})[j] = (similarity, kind)
        pair_lookup.setdefault(j, {})[i] = (similarity, kind)

    entries: list[DuplicateEntry] = []
    for cluster in clusters:
        best_a, best_b, best_similarity, best_kind = _best_cluster_pair(
            cluster, pair_lookup, functions
        )
        members: list[DuplicateMember] = [
            _duplicate_member(functions, idx)
            for idx in sorted(
                cluster,
                key=lambda idx: (
                    _member_order_key(functions[idx]),
                    _function_identity(functions[idx]),
                ),
            )
        ]
        entries.append(
            {
                "fn_a": _duplicate_member(functions, best_a),
                "fn_b": _duplicate_member(functions, best_b),
                "similarity": round(best_similarity, 3),
                "kind": best_kind,
                "cluster_size": len(cluster),
                "cluster": members,
            }
        )
    return entries


def _truncated_pair_count(cache: dict[str, object] | None) -> int:
    """Pairs dropped by the cache cap on the previous store, if recorded."""
    if not isinstance(cache, dict):
        return 0
    value = cache.get(_TRUNCATION_PREFIX)
    return int(value) if isinstance(value, int) and value > 0 else 0


def _classify_truncation(
    *,
    cache_before: dict[str, object] | None,
    pairs: list[MatchedPair],
    functions: list[FunctionInfo],
) -> tuple[int, int]:
    """Return ``(dropped_now, dropped_before)`` for the cap accounting.

    ``dropped_before`` is what the warm replay could not restore: pairs
    the previous store truncated away. ``dropped_now`` is what the cold
    pass found beyond the cap this run. The min of the two is the
    cold/warm divergence the coverage record names.
    """
    before = _truncated_pair_count(cache_before)
    now_pairs = sum(1 for _i, _j, _s, kind in pairs if kind == "near-duplicate")
    now = max(0, now_pairs - _DUPES_CACHE_MAX_NEAR_PAIRS)
    return now, before


def detect_duplicates(
    functions: list[FunctionInfo],
    threshold: float = 0.9,
    *,
    cache: dict[str, object] | None = None,
    scan_stats: dict[str, object] | None = None,
) -> tuple[list[DuplicateEntry], int]:
    """Find duplicate or near-duplicate functions clustered by similarity.

    ``scan_stats`` (optional, caller-owned) receives ``truncated_pairs``
    — the cache-cap divergence count — so the phase runner can surface it
    as reduced coverage instead of silently reporting a partial cluster
    set. The cache payload records the same count under
    ``truncated_pair_count`` so warm replays stay honest.
    """
    if not functions:
        return [], 0
    cache_before = dict(cache) if isinstance(cache, dict) else None
    debug, debug_every = _dupes_debug_settings()
    seen_pairs: set[PairKey] = set()

    pairs = _collect_exact_duplicate_pairs(functions, seen_pairs)
    function_meta, index_by_id = _build_function_cache_map(functions)
    active_indices: set[int] | None = None
    if isinstance(cache, dict):
        cached_pairs, changed_ids = _load_cached_near_pairs(
            cache=cache,
            threshold=threshold,
            functions=functions,
            function_meta=function_meta,
            index_by_id=index_by_id,
            seen_pairs=seen_pairs,
        )
        pairs.extend(cached_pairs)
        if changed_ids is not None:
            active_indices = {
                index_by_id[func_id]
                for func_id in changed_ids
                if func_id in index_by_id
            }

    pairs.extend(
        _collect_near_duplicate_pairs(
            functions,
            threshold,
            seen_pairs=seen_pairs,
            active_indices=active_indices,
            debug=debug,
            debug_every=debug_every,
        )
    )

    if scan_stats is not None:
        dropped_now, dropped_before = _classify_truncation(
            cache_before=cache_before, pairs=pairs, functions=functions
        )
        # Cold scans compute every pair but persist only the cap; warm
        # scans replay the capped set. Either way the number of pairs a
        # scan cannot faithfully report-and-replay is the larger loss.
        scan_stats["truncated_pairs"] = max(dropped_now, dropped_before)
        scan_stats["truncated_pairs_now"] = dropped_now
        scan_stats["truncated_pairs_cached"] = dropped_before

    clusters = _build_clusters(pairs, len(functions))
    entries = _build_duplicate_entries(functions, pairs, clusters)
    if isinstance(cache, dict):
        _store_dupes_cache(
            cache=cache,
            threshold=threshold,
            functions=functions,
            function_meta=function_meta,
            pairs=pairs,
        )
    return sorted(
        entries,
        key=lambda e: (
            -e["similarity"],
            -e["cluster_size"],
            _member_order_key_dict(e["fn_a"]),
            _member_order_key_dict(e["fn_b"]),
        ),
    ), len(functions)
