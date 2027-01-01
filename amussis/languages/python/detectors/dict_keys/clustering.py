"""Prefix-index Jaccard clustering helpers for Python schema-drift detection."""

from __future__ import annotations

import bisect
import heapq
import math
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import TypeAlias

_JaccardFn: TypeAlias = Callable[[frozenset, frozenset], float]


def _jaccard_alpha_parts(threshold: float) -> tuple[int, int]:
    """Return a safe ``alpha = t / (1 + t)`` as an exact fraction.

    ``_jaccard`` compares a rounded quotient against the float ``threshold``,
    so a ratio slightly below it can still be accepted.  Stepping one ulp down
    before taking the exact ratio keeps ``alpha`` below the rounding boundary,
    and ``as_integer_ratio`` then makes the overlap bound immune to
    multiplication rounding: at ``t=0.8``, ``size=9`` the float product
    ``0.8/1.8*9`` is ``4.000000000000001`` and ``ceil`` returns 5 although the
    overlap bound is 4, which would shorten the prefix by one token and let a
    boundary pair slip through disjoint prefixes.
    """
    numerator, denominator = math.nextafter(threshold, -math.inf).as_integer_ratio()
    return numerator, numerator + denominator


def _prefix_length(size: int, alpha_numerator: int, alpha_denominator: int) -> int:
    """Return the prefix length that any similar pair must overlap within.

    Two sets with Jaccard similarity ``>= t`` share at least
    ``alpha * (|a| + |b|)`` keys, where ``alpha = t / (1 + t)``.  When both
    prefixes are disjoint every shared key would live in the suffixes, whose
    combined length is strictly below that overlap bound, so the pair could
    not have been similar after all.
    """
    overlap = -(-alpha_numerator * size // alpha_denominator)  # exact ceil
    return max(1, size - overlap + 1)


class _PrefixIndex:
    """Inverted index over rare-first token prefixes.

    Ordering tokens by ascending document frequency keeps the posting lists
    of prefix tokens short, so only literals that could possibly clear the
    Jaccard threshold are ever compared.
    """

    def __init__(self, literals: list[dict], threshold: float) -> None:
        alpha_numerator, alpha_denominator = _jaccard_alpha_parts(threshold)
        self.alpha_numerator = alpha_numerator
        self.alpha_denominator = alpha_denominator
        frequency: Counter[str] = Counter()
        for literal in literals:
            frequency.update(literal["keys"])
        order = {
            key: rank
            for rank, key in enumerate(
                sorted(frequency, key=lambda key: (frequency[key], key))
            )
        }
        self.prefixes: list[tuple[str | None, ...]] = []
        self.postings: dict[str | None, list[int]] = defaultdict(list)
        for index, literal in enumerate(literals):
            keys = literal["keys"]
            if keys:
                ranked = sorted(keys, key=order.__getitem__)
                prefix: tuple[str | None, ...] = tuple(
                    ranked[
                        : _prefix_length(
                            len(ranked), alpha_numerator, alpha_denominator
                        )
                    ]
                )
            else:
                # Empty key sets are similar only to each other (Jaccard 1.0);
                # ``None`` cannot collide with a real string key.
                prefix = (None,)
            self.prefixes.append(prefix)
            for token in prefix:
                self.postings[token].append(index)


def _index_member(
    index: _PrefixIndex,
    member_idx: int,
    member_tokens: dict[str | None, list[int]],
    member_positions: dict[str | None, list[int]],
    pointers: dict[str | None, int],
    queued: set[int],
    heap: list[int],
    assigned: list[bool],
) -> None:
    """Register a cluster member and queue the candidates its tokens enable.

    ``postings[token]`` is ascending (literals are indexed in order), so the
    first posting past *member_idx* is a binary search rather than the linear
    walk this used to do: on a common-prefix workload the same long tail was
    rescanned once per cluster root, which is the quadratic term the detector
    hit. The pointer cache is unchanged — every posting past the position is
    queued once, and a later member with the same token must not walk the tail
    again.
    """
    for position, token in enumerate(index.prefixes[member_idx]):
        member_tokens[token].append(member_idx)
        member_positions[token].append(position)
        postings = index.postings[token]
        position = pointers.get(token, 0)
        if position < len(postings) and postings[position] <= member_idx:
            position = bisect.bisect_right(postings, member_idx)
        pointers[token] = len(postings)
        fresh = [
            candidate_idx
            for candidate_idx in postings[position:]
            if not assigned[candidate_idx] and candidate_idx not in queued
        ]
        if not fresh:
            continue
        queued.update(fresh)
        heap.extend(fresh)
        heapq.heapify(heap)


def _shares_similar_member(
    candidate_idx: int,
    literals: list[dict],
    sizes: list[int],
    index: _PrefixIndex,
    member_tokens: dict[str | None, list[int]],
    member_positions: dict[str | None, list[int]],
    seen: list[int],
    threshold: float,
    *,
    jaccard: _JaccardFn,
) -> bool:
    """Whether the candidate clears the threshold against any cluster member.

    A candidate only reaches a member through its first shared prefix token.
    Any shared key before that token would have been found earlier, so all
    remaining shared keys live at or after the token in both sorted key sets.
    Their count is therefore bounded by the shorter suffix, which can reject
    a common-key pair before the Jaccard calculation. The size bound remains
    the cheaper first filter; ``seen`` is a marker array rather than a set.
    """
    candidate_keys = literals[candidate_idx]["keys"]
    candidate_size = sizes[candidate_idx]
    for candidate_pos, token in enumerate(index.prefixes[candidate_idx]):
        members = member_tokens.get(token)
        if not members:
            continue
        positions = member_positions[token]
        for offset in range(len(members) - 1, -1, -1):
            member_idx = members[offset]
            if seen[member_idx] == candidate_idx:
                continue
            seen[member_idx] = candidate_idx
            member_size = sizes[member_idx]
            # Jaccard >= t requires max(|a|, |b|) <= min(|a|, |b|) / t.
            larger = member_size if member_size > candidate_size else candidate_size
            smaller = candidate_size if member_size > candidate_size else member_size
            if larger * threshold > smaller + 1e-9:
                continue
            member_pos = positions[offset]
            suffix_overlap = min(
                member_size - member_pos, candidate_size - candidate_pos
            )
            required_overlap = -(
                -index.alpha_numerator * (member_size + candidate_size)
                // index.alpha_denominator
            )
            if suffix_overlap < required_overlap:
                continue
            if jaccard(literals[member_idx]["keys"], candidate_keys) >= threshold:
                return True
    return False


def _scope_allows(
    literal: dict, root_scope: object, respect_comparison_scope: bool
) -> bool:
    """Whether ``literal`` may join the comparison scope of its cluster root."""
    if not respect_comparison_scope:
        return True
    return literal.get("comparison_scope", "generic") == root_scope


def _compare_all_prefixes(literals: list[dict], threshold: float) -> bool:
    """Whether the prefix index would cover every key set and can be skipped."""
    if threshold > 0:
        alpha_num, alpha_den = _jaccard_alpha_parts(threshold)
        return all(
            _prefix_length(len(lit["keys"]), alpha_num, alpha_den) >= len(lit["keys"])
            for lit in literals
        )
    return True


def _any_member_similar(
    member_indices: list[int],
    literals: list[dict],
    candidate_keys: frozenset,
    threshold: float,
    jaccard: _JaccardFn,
) -> bool:
    """Whether ``candidate_keys`` clears the threshold against any member."""
    for member_idx in member_indices:
        if jaccard(literals[member_idx]["keys"], candidate_keys) >= threshold:
            return True
    return False


def _all_pairs_members(
    root_idx: int,
    literals: list[dict],
    assigned: list[bool],
    *,
    threshold: float,
    respect_comparison_scope: bool,
    jaccard: _JaccardFn,
) -> list[int]:
    """Grow the cluster rooted at ``root_idx`` with the exhaustive all-pairs scan."""
    root_scope = literals[root_idx].get("comparison_scope", "generic")
    member_indices = [root_idx]
    assigned[root_idx] = True
    for probe_idx in range(root_idx + 1, len(literals)):
        if assigned[probe_idx]:
            continue
        if not _scope_allows(
            literals[probe_idx], root_scope, respect_comparison_scope
        ):
            continue
        if _any_member_similar(
            member_indices,
            literals,
            literals[probe_idx]["keys"],
            threshold,
            jaccard,
        ):
            member_indices.append(probe_idx)
            assigned[probe_idx] = True
    return member_indices


def _indexed_members(
    root_idx: int,
    literals: list[dict],
    sizes: list[int],
    index: _PrefixIndex,
    assigned: list[bool],
    *,
    threshold: float,
    respect_comparison_scope: bool,
    jaccard: _JaccardFn,
) -> list[int]:
    """Grow the cluster rooted at ``root_idx`` through the prefix-index heap."""
    root_scope = literals[root_idx].get("comparison_scope", "generic")
    member_indices = [root_idx]
    assigned[root_idx] = True
    member_tokens: dict[str | None, list[int]] = defaultdict(list)
    member_positions: dict[str | None, list[int]] = defaultdict(list)
    seen = [-1] * len(literals)
    pointers: dict[str | None, int] = {}
    queued = {root_idx}
    heap: list[int] = []
    _index_member(
        index,
        root_idx,
        member_tokens,
        member_positions,
        pointers,
        queued,
        heap,
        assigned,
    )
    while heap:
        probe_idx = heapq.heappop(heap)
        if assigned[probe_idx] or probe_idx <= member_indices[-1]:
            continue
        if not _scope_allows(
            literals[probe_idx], root_scope, respect_comparison_scope
        ):
            continue
        if not _shares_similar_member(
            probe_idx,
            literals,
            sizes,
            index,
            member_tokens,
            member_positions,
            seen,
            threshold,
            jaccard=jaccard,
        ):
            continue
        member_indices.append(probe_idx)
        assigned[probe_idx] = True
        _index_member(
            index,
            probe_idx,
            member_tokens,
            member_positions,
            pointers,
            queued,
            heap,
            assigned,
        )
    return member_indices


def _all_pairs_clusters(
    literals: list[dict],
    *,
    threshold: float,
    respect_comparison_scope: bool,
    jaccard: _JaccardFn,
) -> list[list[dict]]:
    """Cluster every literal pair in original order without an index."""
    assigned = [False] * len(literals)
    clusters: list[list[dict]] = []
    for root_idx in range(len(literals)):
        if assigned[root_idx]:
            continue
        member_indices = _all_pairs_members(
            root_idx,
            literals,
            assigned,
            threshold=threshold,
            respect_comparison_scope=respect_comparison_scope,
            jaccard=jaccard,
        )
        clusters.append([literals[i] for i in member_indices])
    return clusters


def _indexed_clusters(
    literals: list[dict],
    index: _PrefixIndex,
    *,
    threshold: float,
    respect_comparison_scope: bool,
    jaccard: _JaccardFn,
) -> list[list[dict]]:
    """Cluster literals using the rare-first prefix index in original order."""
    sizes = [len(literal["keys"]) for literal in literals]
    assigned = [False] * len(literals)
    clusters: list[list[dict]] = []
    for root_idx in range(len(literals)):
        if assigned[root_idx]:
            continue
        member_indices = _indexed_members(
            root_idx,
            literals,
            sizes,
            index,
            assigned,
            threshold=threshold,
            respect_comparison_scope=respect_comparison_scope,
            jaccard=jaccard,
        )
        clusters.append([literals[i] for i in member_indices])
    return clusters


def _cluster_literals(
    literals: list[dict],
    *,
    threshold: float,
    respect_comparison_scope: bool,
    jaccard: _JaccardFn,
    prefix_index: Callable[[list[dict], float], _PrefixIndex],
) -> list[list[dict]]:
    """Dispatch literal clustering to the all-pairs or prefix-index scan."""
    if len(literals) < 2:
        return [[literal] for literal in literals]
    if _compare_all_prefixes(literals, threshold):
        return _all_pairs_clusters(
            literals,
            threshold=threshold,
            respect_comparison_scope=respect_comparison_scope,
            jaccard=jaccard,
        )
    index = prefix_index(literals, threshold)
    return _indexed_clusters(
        literals,
        index,
        threshold=threshold,
        respect_comparison_scope=respect_comparison_scope,
        jaccard=jaccard,
    )
