"""Duplicate / near-duplicate function detection via body hashing + difflib similarity.

Output is clustered: N similar functions produce 1 entry (not N^2/2 pairwise entries).
Each entry contains a representative pair for display plus the full cluster membership.
"""

from __future__ import annotations

import difflib
import math
import os
import sys
import time
from collections import Counter
from collections.abc import Iterator
from typing import TypeAlias, TypedDict

from amussis.engine.detectors.base import FunctionInfo

PairKey: TypeAlias = tuple[str, str]
MatchedPair: TypeAlias = tuple[int, int, float, str]

_DUPES_CACHE_VERSION = 2
_DUPES_CACHE_MAX_NEAR_PAIRS = 20_000
_DUPES_AUTOJUNK_MIN_LINES = 80
_DUPES_MIN_NEAR_LOC = 15
_DUPES_MAX_LOC_RATIO = 1.5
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
    if cache.get("version") != _DUPES_CACHE_VERSION:
        return [], None

    cached_threshold = cache.get("threshold")
    if not isinstance(cached_threshold, int | float):
        return [], None
    if float(cached_threshold) != float(threshold):
        return [], None

    cached_functions = cache.get("functions")
    cached_near_pairs = cache.get("near_pairs")
    if not isinstance(cached_functions, dict) or not isinstance(cached_near_pairs, list):
        return [], None

    changed_ids: set[str] = set()
    for func_id, meta in function_meta.items():
        previous = cached_functions.get(func_id)
        if not isinstance(previous, dict):
            changed_ids.add(func_id)
            continue
        if previous.get("body_hash") != meta["body_hash"]:
            changed_ids.add(func_id)
            continue
        prev_loc = previous.get("loc")
        if not isinstance(prev_loc, int):
            changed_ids.add(func_id)
            continue
        if prev_loc != meta["loc"]:
            changed_ids.add(func_id)

    reusable_pairs: list[MatchedPair] = []
    for raw_pair in cached_near_pairs:
        if not isinstance(raw_pair, dict):
            continue
        left_id = raw_pair.get("a")
        right_id = raw_pair.get("b")
        similarity = raw_pair.get("similarity")
        if (
            not isinstance(left_id, str)
            or not isinstance(right_id, str)
            or not isinstance(similarity, int | float)
        ):
            continue
        if left_id in changed_ids or right_id in changed_ids:
            continue
        left_idx = index_by_id.get(left_id)
        right_idx = index_by_id.get(right_id)
        if left_idx is None or right_idx is None or left_idx == right_idx:
            continue

        left_fn = functions[left_idx]
        right_fn = functions[right_idx]
        if _overlapping_source_spans(left_fn, right_fn):
            continue
        if left_fn.body_hash == right_fn.body_hash:
            continue
        pair_key = _pair_key(left_fn, right_fn)
        if pair_key in seen_pairs:
            continue
        seen_pairs.add(pair_key)
        reusable_pairs.append((left_idx, right_idx, float(similarity), "near-duplicate"))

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
        if len(idxs) < 2:
            continue
        for i_pos in range(len(idxs)):
            for j_pos in range(i_pos + 1, len(idxs)):
                left_idx = idxs[i_pos]
                right_idx = idxs[j_pos]
                if _overlapping_source_spans(functions[left_idx], functions[right_idx]):
                    continue
                pair_key = _pair_key(functions[left_idx], functions[right_idx])
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                exact_pairs.append((left_idx, right_idx, 1.0, "exact"))
    return exact_pairs


def _prefix_length(line_count: int, threshold: float) -> int:
    """Occurrence tokens in the multiset prefix index for one function.

    ``SequenceMatcher.ratio()`` is ``2*M/(a+b)`` where ``M`` matches, so a
    pair of lengths ``a, b`` reaching threshold ``t`` shares at least
    ``ceil(t*(a+b)/2)`` matched lines. The classic prefix filter (fixed
    global token order over *occurrence* tokens ``(line, k)``) then
    guarantees the two indexed prefixes share a token when each side
    indexes ``len - ceil(t*len/2) + 1`` tokens: for every feasible pair,
    ``plen(a) + plen(b) = a + b - (ceil(ta/2) + ceil(tb/2)) + 2`` exceeds
    ``a + b - ceil(t*(a+b)/2)`` because ``ceil(x) + ceil(y) <=
    ceil(x+y) + 1``, so the pigeonhole bound ``plen(a)+plen(b) >
    (a - overlap) + (b - overlap)`` holds for unequal lengths too. A
    per-side ``t*len`` overlap bound under-indexes the longer body and
    is unsound (verified exhaustively over length pairs 1..300).
    """
    if line_count <= 0:
        return 0
    return line_count - math.ceil(threshold * line_count / 2.0) + 1


def _ascending_doc_positions(
    large_idx: list[tuple[int, FunctionInfo]],
) -> list[int]:
    """Positions sorted by function index (discovery order)."""
    return sorted(range(len(large_idx)), key=lambda pos: large_idx[pos][0])


def _iter_near_pair_positions(
    large_idx: list[tuple[int, FunctionInfo]],
    active_indices: set[int] | None,
) -> Iterator[tuple[int, int]]:
    """Yield near-pass candidate positions ``(left, right)`` with ``left < right``.

    The LOC window matches the full pass: a pair is eligible when the larger
    function is at most 1.5x the smaller one. In incremental mode only pairs
    touching an active (changed) function are yielded, so unchanged pairs never
    reach ``_pair_key`` or the similarity matcher.

    Kept as the reference enumeration; ``_collect_near_duplicate_pairs``
    pre-filters through ``_candidate_positions`` and only touches this
    iterator for the short-body tail the multiset filter cannot prove.
    """
    if active_indices is None:
        for left in range(len(large_idx)):
            loc_left = large_idx[left][1].loc
            for right in range(left + 1, len(large_idx)):
                if large_idx[right][1].loc > loc_left * 1.5:
                    break
                yield left, right
        return

    active_positions = [
        pos for pos, (idx, _fn) in enumerate(large_idx) if idx in active_indices
    ]
    for left in active_positions:
        loc_left = large_idx[left][1].loc
        for right in range(left + 1, len(large_idx)):
            if large_idx[right][1].loc > loc_left * 1.5:
                break
            yield left, right
        for right in range(left - 1, -1, -1):
            idx_right, fn_right = large_idx[right]
            if fn_right.loc * 1.5 < loc_left:
                break
            # Two active endpoints are emitted by the lower position's forward
            # scan; yielding them here too would duplicate the pair.
            if idx_right in active_indices:
                continue
            yield right, left


def _candidate_positions(
    large_idx: list[tuple[int, FunctionInfo]],
    normalized_lines: list[list[str]],
    threshold: float,
    *,
    active_indices: set[int] | None,
) -> Iterator[tuple[int, int]]:
    """Yield exactly the pairs ``_iter_near_pair_positions`` would yield and
    that can still reach ``threshold`` after the multiset prefix filter.

    A pair reaching the threshold has at least ``ceil(t*(a+b)/2)`` matched
    lines by the ``ratio() = 2*M/(a+b)`` identity; the concatenated
    multiset-prefix argument then guarantees the two functions share at
    least one line inside each side's indexed prefix, which the inverted
    index below turns into candidate generation. Pairs where either side
    has an empty prefix (``t`` near 1) fall back to full enumeration so
    the filter stays sound at every threshold, and the 1.5x LOC window
    plus length-ratio prune are preserved verbatim from the reference.

    The index expands each body to occurrence tokens ``(line, k)`` —
    the k-th occurrence of a line — ordered by corpus frequency
    (rarest line first, then occurrence number); the prefix bound holds
    under any fixed global token order, and rarest-first keeps posting
    lists short on templated corpora where skeleton lines saturate
    every body. A pair sharing no prefix occurrence token has multiset
    overlap below the threshold requirement, so ``SequenceMatcher``
    never runs on it. Bodies with an empty normalized text contribute
    no tokens and no candidates (the collector's length prune excludes
    them too).
    """
    active_positions = (
        None
        if active_indices is None
        else {
            pos
            for pos, (idx, _fn) in enumerate(large_idx)
            if idx in active_indices
        }
    )
    counts = [len(normalized_lines[idx]) for idx, _fn in large_idx]
    if threshold < 0 or any(count == 0 for count in counts):
        # A non-positive threshold admits every in-band pair (the bound
        # degenerates), and an empty body has no tokens to index; both
        # fall back to the reference enumeration, which the collector's
        # own prunes then handle exactly as before.
        yield from _iter_near_pair_positions(large_idx, active_indices)
        return

    frequency: Counter[str] = Counter()
    for idx, _fn in large_idx:
        frequency.update(normalized_lines[idx])

    def occurrence_tokens(lines: list[str]) -> list[tuple[str, int]]:
        seen: Counter[str] = Counter()
        tokens: list[tuple[str, int]] = []
        for line in lines:
            seen[line] += 1
            tokens.append((line, seen[line]))
        return tokens

    prefixes: list[tuple[tuple[str, int], ...]] = []
    for idx, _fn in large_idx:
        lines = normalized_lines[idx]
        plen = _prefix_length(len(lines), threshold)
        ordered = sorted(
            occurrence_tokens(lines),
            key=lambda token: (frequency[token[0]], token[0], token[1]),
        )
        prefixes.append(tuple(ordered[:plen]))

    postings: dict[tuple[str, int], list[int]] = {}
    for pos, prefix in enumerate(prefixes):
        for token in prefix:
            postings.setdefault(token, []).append(pos)

    emitted: set[tuple[int, int]] = set()

    def _probe(left: int, probes: list[int]) -> Iterator[tuple[int, int]]:
        left_fn = large_idx[left][1]
        left_count = counts[left]
        for right in probes:
            if right == left:
                continue
            right_fn = large_idx[right][1]
            pair = (left, right) if left < right else (right, left)
            if pair in emitted:
                continue
            if max(left_fn.loc, right_fn.loc) > _DUPES_MAX_LOC_RATIO * min(
                left_fn.loc, right_fn.loc
            ):
                continue
            right_count = counts[right]
            if (
                2 * min(left_count, right_count)
                < math.ceil(threshold * (left_count + right_count))
            ):
                continue
            emitted.add(pair)
            yield pair

    if active_positions is None:
        for token, positions in postings.items():
            yield from _probe(positions[0], positions)
            for left in positions[1:]:
                yield from _probe(left, positions)
    else:
        # Incremental mode: probe only from changed functions, so an
        # unchanged pair never reaches the matcher even when its tokens
        # are ubiquitous skeleton lines.
        for left in _ascending_doc_positions(large_idx):
            if left not in active_positions:
                continue
            probes: set[int] = set()
            for token in prefixes[left]:
                probes.update(postings[token])
            yield from _probe(left, sorted(probes))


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
    large_idx = [
        (idx, fn) for idx, fn in enumerate(functions) if fn.loc >= _DUPES_MIN_NEAR_LOC
    ]
    large_idx.sort(
        key=lambda item: (
            item[1].loc,
            item[1].file,
            item[1].name,
            int(item[1].line),
        )
    )
    normalized_lines = [fn.normalized.splitlines() for fn in functions]
    normalized_line_counts = [len(lines) for lines in normalized_lines]

    near_pairs: list[MatchedPair] = []
    near_candidates = 0
    near_ratio_calls = 0
    near_pruned_by_length = 0
    near_start = time.perf_counter()

    if debug:
        print(
            f"[dupes] start near pass: total_functions={len(functions)} "
            f"candidates_by_loc={len(large_idx)} threshold={threshold:.2f}",
            file=sys.stderr,
        )

    last_left: int | None = None
    for i_pos, j_pos in sorted(
        _candidate_positions(
            large_idx, normalized_lines, threshold, active_indices=active_indices
        )
    ):
        if i_pos != last_left:
            if (
                debug
                and last_left is not None
                and last_left
                and last_left % debug_every == 0
            ):
                elapsed = time.perf_counter() - near_start
                print(
                    f"[dupes] progress i={last_left}/{len(large_idx)} "
                    f"candidate_pairs={near_candidates} "
                    f"ratio_calls={near_ratio_calls} "
                    f"matches={len(near_pairs)} elapsed={elapsed:.2f}s",
                    file=sys.stderr,
                )
            last_left = i_pos
        idx_a, fn_a = large_idx[i_pos]
        idx_b, fn_b = large_idx[j_pos]
        near_candidates += 1

        # Incremental iteration yielded only pairs touching an active
        # (changed/fingerprint) function, so the active gate already ran
        # before this pair key is built.
        pair_key = _pair_key(fn_a, fn_b)
        if _overlapping_source_spans(fn_a, fn_b):
            continue
        if pair_key in seen_pairs or fn_a.body_hash == fn_b.body_hash:
            continue

        len_a = normalized_line_counts[idx_a]
        len_b = normalized_line_counts[idx_b]
        if not len_a or not len_b:
            near_pruned_by_length += 1
            continue
        max_possible = (2 * min(len_a, len_b)) / (len_a + len_b)
        if max_possible < threshold:
            near_pruned_by_length += 1
            continue

        matcher = difflib.SequenceMatcher(
            None,
            normalized_lines[idx_a],
            normalized_lines[idx_b],
            autojunk=len_a >= _DUPES_AUTOJUNK_MIN_LINES and len_b >= _DUPES_AUTOJUNK_MIN_LINES,
        )
        if matcher.real_quick_ratio() < threshold:
            continue
        if matcher.quick_ratio() < threshold:
            continue

        near_ratio_calls += 1
        ratio = matcher.ratio()
        if ratio >= threshold:
            seen_pairs.add(pair_key)
            near_pairs.append((idx_a, idx_b, ratio, "near-duplicate"))

    if debug:
        elapsed = time.perf_counter() - near_start
        print(
            f"[dupes] done near pass: candidate_pairs={near_candidates} "
            f"ratio_calls={near_ratio_calls} pruned_by_length={near_pruned_by_length} "
            f"matches={len(near_pairs)} elapsed={elapsed:.2f}s",
            file=sys.stderr,
        )

    return near_pairs


def _member_order_key(fn: FunctionInfo) -> tuple[str, str, int]:
    """Total order over function members, independent of discovery order."""
    return (fn.file, fn.name, int(fn.line))


def _member_order_key_dict(member: DuplicateMember) -> tuple[str, str, int]:
    """Total order over a serialized duplicate member."""
    return (member["file"], member["name"], int(member["line"]))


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
        best_similarity = 0.0
        best_kind = "near-duplicate"
        best_a = best_b = cluster[0]
        best_key: tuple[str, str] | None = None
        for left in cluster:
            for right, (similarity, kind) in pair_lookup.get(left, {}).items():
                if right not in cluster:
                    continue
                left_id = _function_identity(functions[left])
                right_id = _function_identity(functions[right])
                pair_key: PairKey = (
                    (left_id, right_id) if left_id <= right_id else (right_id, left_id)
                )
                if similarity < best_similarity:
                    continue
                if similarity == best_similarity and best_key is not None:
                    if pair_key >= best_key:
                        continue
                best_similarity = similarity
                best_kind = kind
                best_key = pair_key
                if _member_order_key(functions[left]) <= _member_order_key(
                    functions[right]
                ):
                    best_a, best_b = left, right
                else:
                    best_a, best_b = right, left

        fn_a, fn_b = functions[best_a], functions[best_b]
        members: list[DuplicateMember] = [
            {
                "file": functions[idx].file,
                "name": functions[idx].name,
                "line": functions[idx].line,
                "loc": functions[idx].loc,
            }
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
                "fn_a": {
                    "file": fn_a.file,
                    "name": fn_a.name,
                    "line": fn_a.line,
                    "loc": fn_a.loc,
                },
                "fn_b": {
                    "file": fn_b.file,
                    "name": fn_b.name,
                    "line": fn_b.line,
                    "loc": fn_b.loc,
                },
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
