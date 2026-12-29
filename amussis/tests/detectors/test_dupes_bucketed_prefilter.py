"""Bucketed-prefilter parity, matcher-skip and truncation pins for dupes.

The near pass must produce the same clusters as a brute-force O(n^2)
SequenceMatcher reference while only running the matcher on pairs that
share a token-prefix bucket, and cache-cap truncation must be surfaced
in scan stats instead of silently diverging cold vs warm results.
"""

from __future__ import annotations

import difflib
import hashlib
import random

import amussis.engine.detectors.dupes as dupes_mod
from amussis.engine.detectors.base import FunctionInfo
from amussis.engine.detectors.dupes import detect_duplicates
from amussis.tests._dupes_helpers import counting_sequence_matcher


def _make_fn(name: str, file: str, lines: list[str], *, loc: int | None = None) -> FunctionInfo:
    normalized = "\n".join(line.strip() for line in lines)
    actual_loc = loc if loc is not None else len(lines)
    return FunctionInfo(
        name=name,
        file=file,
        line=1,
        end_line=actual_loc + 1,
        loc=actual_loc,
        body="\n".join(lines),
        normalized=normalized,
        body_hash=hashlib.sha256(normalized.encode()).hexdigest(),
    )


def _member_key(fn: FunctionInfo) -> tuple[str, str, int]:
    return (fn.file, fn.name, fn.line)


def _entry_partition(entries: list[dict]) -> set[frozenset[tuple[str, str, int]]]:
    return {
        frozenset((m["file"], m["name"], m["line"]) for m in entry["cluster"])
        for entry in entries
    }


def _comparable_pair(fn_a: FunctionInfo, fn_b: FunctionInfo) -> bool:
    if fn_a.loc < 15 or fn_b.loc < 15:
        return False
    if max(fn_a.loc, fn_b.loc) > 1.5 * min(fn_a.loc, fn_b.loc):
        return False
    if dupes_mod._overlapping_source_spans(fn_a, fn_b):
        return False
    return fn_a.body_hash != fn_b.body_hash


def _near_pair_matches(
    fn_a: FunctionInfo,
    fn_b: FunctionInfo,
    normalized_a: list[str],
    normalized_b: list[str],
    threshold: float,
) -> bool:
    if not _comparable_pair(fn_a, fn_b):
        return False
    len_a, len_b = len(normalized_a), len(normalized_b)
    if not len_a or not len_b:
        return False
    if (2 * min(len_a, len_b)) / (len_a + len_b) < threshold:
        return False
    matcher = difflib.SequenceMatcher(
        None,
        normalized_a,
        normalized_b,
        autojunk=len_a >= 80 and len_b >= 80,
    )
    if matcher.real_quick_ratio() < threshold:
        return False
    if matcher.quick_ratio() < threshold:
        return False
    return matcher.ratio() >= threshold


def _union_find_find(parent: list[int], x: int) -> int:
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def _union_find_union(parent: list[int], a: int, b: int) -> None:
    ra, rb = _union_find_find(parent, a), _union_find_find(parent, b)
    if ra != rb:
        parent[ra] = rb


def _reference_partition(functions: list[FunctionInfo], threshold: float) -> set[frozenset]:
    """Independent brute-force near-pair reference (legacy enumeration)."""
    normalized = [fn.normalized.splitlines() for fn in functions]
    parent = list(range(len(functions)))

    for i, fn_a in enumerate(functions):
        for j in range(i + 1, len(functions)):
            if _near_pair_matches(
                fn_a, functions[j], normalized[i], normalized[j], threshold
            ):
                _union_find_union(parent, i, j)

    clusters: dict[int, set] = {}
    for idx, fn in enumerate(functions):
        clusters.setdefault(_union_find_find(parent, idx), set()).add(
            _member_key(fn)
        )
    return {frozenset(members) for members in clusters.values() if len(members) >= 2}


def _corpus(seed: int = 42) -> list[FunctionInfo]:
    rng = random.Random(seed)
    functions: list[FunctionInfo] = []
    # Families: shared template + small mutations (true near pairs).
    for family in range(12):
        size = rng.randint(15, 40)
        template = [f"fam{family}_stmt_{k} = compute_{k}(in{family})" for k in range(size)]
        for variant in range(rng.randint(2, 4)):
            lines = template[:]
            for _ in range(rng.randint(0, 3)):
                lines[rng.randrange(size)] = f"fam{family}_alt_{rng.randint(0, 999)}(x)"
            functions.append(
                _make_fn(f"fam{family}_v{variant}", f"fam{family}.py", lines)
            )
    # Unique fillers sharing no lines with anything.
    for index in range(40):
        lines = [f"uniq{index}_only_{k} = solo({k})" for k in range(rng.randint(15, 30))]
        functions.append(_make_fn(f"uniq{index}", f"uniq{index}.py", lines))
    # Below the 15-LOC near-pass floor.
    for index in range(6):
        lines = [f"tiny{index}_stmt_{k} = x" for k in range(8)]
        functions.append(_make_fn(f"tiny{index}", f"tiny{index}.py", lines))
    # Repeated-line body.
    functions.append(
        _make_fn("rep_a", "rep_a.py", ["tick()"] * 20)
    )
    functions.append(
        _make_fn("rep_b", "rep_b.py", ["tick()"] * 19 + ["tock()"])
    )
    # Empty normalized body.
    functions.append(_make_fn("empty_a", "empty_a.py", []))
    return functions


def test_bucketed_prefilter_matches_brute_force_reference() -> None:
    functions = _corpus()
    for threshold in (0.5, 0.8, 0.9):
        entries, total = detect_duplicates(functions, threshold=threshold)
        assert total == len(functions)
        assert _entry_partition(entries) == _reference_partition(functions, threshold)


def test_prefilter_is_sound_for_uneven_line_counts() -> None:
    # 20 shared lines + 9 extras sorting after them: ratio 40/49 ~= 0.816.
    shared = [f"shared_stmt_{k} = compute({k})" for k in range(20)]
    extras = [f"zzzz_extra_{k} = tail({k})" for k in range(9)]
    fn_a = _make_fn("a", "a.py", shared)
    fn_b = _make_fn("b", "b.py", shared + extras)
    entries, _ = detect_duplicates([fn_a, fn_b], threshold=0.8)
    assert len(entries) == 1
    assert {m["name"] for m in entries[0]["cluster"]} == {"a", "b"}


def test_disjoint_corpus_never_constructs_sequence_matcher(monkeypatch) -> None:
    functions = [
        _make_fn(
            f"fn{index}",
            f"f{index}.py",
            [f"disjoint{index}_line_{k} = work_{index}({k})" for k in range(20)],
        )
        for index in range(300)
    ]
    calls = counting_sequence_matcher(monkeypatch)
    entries, total = detect_duplicates(functions, threshold=0.8)
    assert total == 300
    assert entries == []
    assert calls["count"] == 0


def _disjoint_pairs(count: int) -> list[FunctionInfo]:
    functions = []
    for pair_index in range(count):
        base = [
            f"pair{pair_index}_stmt_{k} = compute({k})" for k in range(20)
        ]
        functions.append(_make_fn(f"p{pair_index}a", f"p{pair_index}a.py", base))
        mutated = base[:]
        mutated[-1] = f"pair{pair_index}_stmt_last = compute(other_{pair_index})"
        functions.append(_make_fn(f"p{pair_index}b", f"p{pair_index}b.py", mutated))
    return functions


def test_truncation_is_surfaced_with_cold_warm_divergence_named(monkeypatch) -> None:
    monkeypatch.setattr(dupes_mod, "_DUPES_CACHE_MAX_NEAR_PAIRS", 3)
    functions = _disjoint_pairs(5)
    cache: dict[str, object] = {}
    stats: dict[str, object] = {}

    cold_entries, _ = detect_duplicates(
        functions, threshold=0.8, cache=cache, scan_stats=stats
    )

    assert stats["truncated_pairs"] == 2
    assert cache["truncated_pair_count"] == 2
    assert len(cache["near_pairs"]) == 3  # type: ignore[arg-type]
    # Cold scans report every computed pair; only persistence is capped.
    assert len(cold_entries) == 5

    warm_stats: dict[str, object] = {}
    warm_entries, _ = detect_duplicates(
        functions, threshold=0.8, cache=cache, scan_stats=warm_stats
    )
    # Warm replays only the stored pairs — the divergence the coverage
    # record names. Both scans surface the same truncated count.
    assert len(warm_entries) == 3
    assert warm_stats["truncated_pairs"] == 2


def test_incremental_change_on_disjoint_corpus_stays_bounded(monkeypatch) -> None:
    functions = [
        _make_fn(
            f"fn{index}",
            f"f{index}.py",
            [f"solo{index}_line_{k} = work({k})" for k in range(20)],
        )
        for index in range(200)
    ]
    cache: dict[str, object] = {}
    detect_duplicates(functions, threshold=0.8, cache=cache)

    functions[0] = _make_fn(
        "fn0",
        "f0.py",
        [f"solo0_line_{k} = work({k})" for k in range(19)] + ["solo0_changed = work(99)"],
    )

    calls = counting_sequence_matcher(monkeypatch)
    incremental_entries, _ = detect_duplicates(
        functions, threshold=0.8, cache=cache
    )
    full_entries, _ = detect_duplicates(functions, threshold=0.8)

    assert incremental_entries == full_entries
    assert calls["count"] < 20
