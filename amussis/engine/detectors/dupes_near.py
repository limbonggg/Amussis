"""Candidate enumeration and multiset-prefix prefilter for near-duplicate pairs.

Kept beside ``dupes.py`` so the detector module stays within its size budget.
The reference enumeration in :func:`_iter_near_pair_positions` and the
filtered enumeration in :func:`_candidate_positions` must yield the same set
of pairs.
"""

import math
import sys
import time
from collections import Counter
from collections.abc import Iterator

from amussis.engine.detectors.base import FunctionInfo

_DUPES_MAX_LOC_RATIO = 1.5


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


def _forward_pairs(
    large_idx: list[tuple[int, FunctionInfo]],
    left: int,
) -> Iterator[tuple[int, int]]:
    """Yield in-window pairs ``(left, right)`` with ``right > left``."""
    loc_left = large_idx[left][1].loc
    for right in range(left + 1, len(large_idx)):
        if large_idx[right][1].loc > loc_left * 1.5:
            break
        yield left, right


def _backward_pairs(
    large_idx: list[tuple[int, FunctionInfo]],
    left: int,
    active_indices: set[int],
) -> Iterator[tuple[int, int]]:
    """Yield in-window pairs ``(right, left)`` with ``right < left``."""
    loc_left = large_idx[left][1].loc
    for right in range(left - 1, -1, -1):
        idx_right, fn_right = large_idx[right]
        if fn_right.loc * 1.5 < loc_left:
            break
        # Two active endpoints are emitted by the lower position's forward
        # scan; yielding them here too would duplicate the pair.
        if idx_right in active_indices:
            continue
        yield right, left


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
            yield from _forward_pairs(large_idx, left)
        return

    active_positions = [
        pos for pos, (idx, _fn) in enumerate(large_idx) if idx in active_indices
    ]
    for left in active_positions:
        yield from _forward_pairs(large_idx, left)
        yield from _backward_pairs(large_idx, left, active_indices)


def _occurrence_tokens(lines: list[str]) -> list[tuple[str, int]]:
    """Expand one body's lines into occurrence tokens ``(line, k)``."""
    seen: Counter[str] = Counter()
    tokens: list[tuple[str, int]] = []
    for line in lines:
        seen[line] += 1
        tokens.append((line, seen[line]))
    return tokens


def _prefix_tokens(
    lines: list[str],
    frequency: Counter[str],
    threshold: float,
) -> tuple[tuple[str, int], ...]:
    """Rarest-first prefix of one body's occurrence tokens."""
    plen = _prefix_length(len(lines), threshold)
    ordered = sorted(
        _occurrence_tokens(lines),
        key=lambda token: (frequency[token[0]], token[0], token[1]),
    )
    return tuple(ordered[:plen])


def _prefix_index(
    large_idx: list[tuple[int, FunctionInfo]],
    normalized_lines: list[list[str]],
    threshold: float,
) -> tuple[
    list[tuple[tuple[str, int], ...]],
    dict[tuple[str, int], list[int]],
]:
    """Build per-position prefixes and the token -> positions postings map."""
    frequency: Counter[str] = Counter()
    for idx, _fn in large_idx:
        frequency.update(normalized_lines[idx])
    prefixes = [
        _prefix_tokens(normalized_lines[idx], frequency, threshold)
        for idx, _fn in large_idx
    ]
    postings: dict[tuple[str, int], list[int]] = {}
    for pos, prefix in enumerate(prefixes):
        for token in prefix:
            postings.setdefault(token, []).append(pos)
    return prefixes, postings


def _pair_can_match(
    large_idx: list[tuple[int, FunctionInfo]],
    counts: list[int],
    pair: tuple[int, int],
    threshold: float,
) -> bool:
    """Whether the LOC window and length-ratio bound admit one pair."""
    left, right = pair
    left_fn = large_idx[left][1]
    right_fn = large_idx[right][1]
    if max(left_fn.loc, right_fn.loc) > _DUPES_MAX_LOC_RATIO * min(
        left_fn.loc, right_fn.loc
    ):
        return False
    left_count = counts[left]
    right_count = counts[right]
    return not (
        2 * min(left_count, right_count)
        < math.ceil(threshold * (left_count + right_count))
    )


def _probe_pairs(
    left: int,
    probes: list[int],
    *,
    large_idx: list[tuple[int, FunctionInfo]],
    counts: list[int],
    threshold: float,
    emitted: set[tuple[int, int]],
) -> Iterator[tuple[int, int]]:
    """Probe one left position against candidate right positions."""
    for right in probes:
        if right == left:
            continue
        pair = (left, right) if left < right else (right, left)
        if pair in emitted:
            continue
        if not _pair_can_match(large_idx, counts, pair, threshold):
            continue
        emitted.add(pair)
        yield pair


def _bucket_candidates(
    positions: list[int],
    *,
    large_idx: list[tuple[int, FunctionInfo]],
    counts: list[int],
    threshold: float,
    emitted: set[tuple[int, int]],
) -> Iterator[tuple[int, int]]:
    """Probe one token posting list in the reference pair order."""
    yield from _probe_pairs(
        positions[0],
        positions,
        large_idx=large_idx,
        counts=counts,
        threshold=threshold,
        emitted=emitted,
    )
    for left in positions[1:]:
        yield from _probe_pairs(
            left,
            positions,
            large_idx=large_idx,
            counts=counts,
            threshold=threshold,
            emitted=emitted,
        )


def _incremental_candidates(
    large_idx: list[tuple[int, FunctionInfo]],
    prefixes: list[tuple[tuple[str, int], ...]],
    postings: dict[tuple[str, int], list[int]],
    active_positions: set[int],
    *,
    counts: list[int],
    threshold: float,
    emitted: set[tuple[int, int]],
) -> Iterator[tuple[int, int]]:
    """Probe only changed functions' prefixes in ascending discovery order."""
    for left in _ascending_doc_positions(large_idx):
        if left not in active_positions:
            continue
        probes: set[int] = set()
        for token in prefixes[left]:
            probes.update(postings[token])
        yield from _probe_pairs(
            left,
            sorted(probes),
            large_idx=large_idx,
            counts=counts,
            threshold=threshold,
            emitted=emitted,
        )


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

    prefixes, postings = _prefix_index(large_idx, normalized_lines, threshold)
    emitted: set[tuple[int, int]] = set()
    if active_positions is None:
        for positions in postings.values():
            yield from _bucket_candidates(
                positions,
                large_idx=large_idx,
                counts=counts,
                threshold=threshold,
                emitted=emitted,
            )
        return

    # Incremental mode: probe only from changed functions, so an
    # unchanged pair never reaches the matcher even when its tokens
    # are ubiquitous skeleton lines.
    yield from _incremental_candidates(
        large_idx,
        prefixes,
        postings,
        active_positions,
        counts=counts,
        threshold=threshold,
        emitted=emitted,
    )


def _print_near_start_if_debug(
    *,
    debug: bool,
    total_functions: int,
    candidates_by_loc: int,
    threshold: float,
) -> None:
    if not debug:
        return
    print(
        f"[dupes] start near pass: total_functions={total_functions} "
        f"candidates_by_loc={candidates_by_loc} threshold={threshold:.2f}",
        file=sys.stderr,
    )


def _print_near_progress_if_due(
    *,
    debug: bool,
    last_left: int | None,
    debug_every: int,
    total: int,
    candidates: int,
    ratio_calls: int,
    matches: int,
    near_start: float,
) -> None:
    if not debug or last_left is None or not last_left:
        return
    if last_left % debug_every != 0:
        return
    elapsed = time.perf_counter() - near_start
    print(
        f"[dupes] progress i={last_left}/{total} "
        f"candidate_pairs={candidates} "
        f"ratio_calls={ratio_calls} "
        f"matches={matches} elapsed={elapsed:.2f}s",
        file=sys.stderr,
    )


def _print_near_done_if_debug(
    *,
    debug: bool,
    candidates: int,
    ratio_calls: int,
    pruned_by_length: int,
    matches: int,
    near_start: float,
) -> None:
    if not debug:
        return
    elapsed = time.perf_counter() - near_start
    print(
        f"[dupes] done near pass: candidate_pairs={candidates} "
        f"ratio_calls={ratio_calls} "
        f"pruned_by_length={pruned_by_length} "
        f"matches={matches} elapsed={elapsed:.2f}s",
        file=sys.stderr,
    )
