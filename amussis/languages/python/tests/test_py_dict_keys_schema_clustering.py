"""Clustering correctness and candidate-generation guards for schema drift.

The detector used to score every literal against every later literal. The
prefix-index implementation must return the identical greedy clusters while
scoring far fewer pairs, so the pre-optimization scan is kept here as oracle.
"""

from __future__ import annotations

import os
import platform
import random
import statistics
import sys
import time

import pytest

from amussis.languages.python.detectors.dict_keys import schema as schema_mod


def _reference_jaccard(a: frozenset, b: frozenset) -> float:
    """The pre-optimization Jaccard, kept independent of the production formula."""
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def _exhaustive_clusters(
    literals: list[dict],
    *,
    threshold: float = 0.8,
    respect_comparison_scope: bool = True,
) -> list[list[dict]]:
    """The pre-optimization all-pairs greedy scan, kept as the oracle."""
    clusters: list[list[dict]] = []
    assigned = [False] * len(literals)

    for index, literal in enumerate(literals):
        if assigned[index]:
            continue
        cluster = [literal]
        assigned[index] = True
        for probe_idx in range(index + 1, len(literals)):
            if assigned[probe_idx]:
                continue
            candidate = literals[probe_idx]
            if respect_comparison_scope and candidate.get(
                "comparison_scope", "generic"
            ) != literal.get("comparison_scope", "generic"):
                continue
            if any(
                _reference_jaccard(member["keys"], candidate["keys"]) >= threshold
                for member in cluster
            ):
                cluster.append(candidate)
                assigned[probe_idx] = True
        clusters.append(cluster)

    return clusters


def _literal(index: int, keys: set[str] | frozenset[str], scope: str = "generic") -> dict:
    return {
        "file": f"m{index % 7}.py",
        "line": index,
        "keys": frozenset(keys),
        "comparison_scope": scope,
    }


def _fixture() -> list[dict]:
    rng = random.Random(11)
    pool = [f"k{index:02d}" for index in range(30)]
    literals: list[dict] = []
    for index in range(90):
        if index % 3 == 0:
            picked = {"name", "email", "count", rng.choice(pool)}
        elif index % 3 == 1:
            picked = set(rng.sample(pool, rng.randint(3, 7)))
        else:
            picked = {"event_id", "payload", "options"}
        scope = (
            "schema-constructor:ValidationSchema" if index % 11 == 0 else "generic"
        )
        literals.append(_literal(index, picked, scope))
    return literals


def test_candidate_generation_preserves_the_exhaustive_greedy_clusters() -> None:
    literals = _fixture()

    for threshold, respect_scope in ((0.8, True), (0.8, False), (0.5, True)):
        assert schema_mod._cluster_by_jaccard(
            literals, threshold=threshold, respect_comparison_scope=respect_scope
        ) == _exhaustive_clusters(
            literals, threshold=threshold, respect_comparison_scope=respect_scope
        )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        pytest.param(frozenset(), frozenset(), id="empty-empty"),
        pytest.param(frozenset(), frozenset({"a"}), id="empty-nonempty"),
        pytest.param(frozenset({"a", "b"}), frozenset({"c", "d"}), id="disjoint"),
        pytest.param(
            frozenset({"a", "b", "c"}),
            frozenset({"a", "b", "c"}),
            id="identical",
        ),
        pytest.param(
            frozenset({"a", "b"}),
            frozenset({"a", "b", "c", "d"}),
            id="subset",
        ),
    ],
)
def test_jaccard_matches_the_reference_formula_on_edge_pairs(
    left: frozenset, right: frozenset
) -> None:
    assert schema_mod._jaccard(left, right) == _reference_jaccard(left, right)


@pytest.mark.parametrize(
    ("size", "shared", "threshold"),
    [(63, 56, 0.8), (117, 104, 0.8), (126, 112, 0.8), (133, 126, 0.9)],
)
def test_jaccard_matches_the_reference_formula_on_exact_threshold_pairs(
    size: int, shared: int, threshold: float
) -> None:
    common = frozenset(f"k{index:03d}" for index in range(shared))
    left = common | frozenset(f"k{index:03d}" for index in range(shared, size))
    right = common | frozenset(
        f"k{index:03d}" for index in range(size, 2 * size - shared)
    )

    assert _reference_jaccard(left, right) == pytest.approx(threshold)
    assert schema_mod._jaccard(left, right) == _reference_jaccard(left, right)


def test_boundary_similarity_pairs_still_cluster() -> None:
    """Pairs whose Jaccard is exactly the threshold, at boundary sizes.

    ``8 * size // 9`` shared keys give Jaccard exactly 0.8 for sets of that
    size. Sizes 63, 117 and 126 are where ``0.8/1.8*size`` rounds above the
    exact overlap bound, so a float-derived prefix is one token too short.
    """
    rng = random.Random(29)
    pool = [f"b{index:03d}" for index in range(600)]
    literals: list[dict] = []
    for size in (9, 18, 63, 117, 126):
        overlap = 8 * size // 9
        base = set(rng.sample(pool, size))
        remainder = [key for key in pool if key not in base]
        for _ in range(4):
            keys = set(rng.sample(sorted(base), overlap))
            keys |= set(rng.sample(remainder, size - overlap))
            literals.append(_literal(len(literals), keys))

    assert schema_mod._cluster_by_jaccard(literals) == _exhaustive_clusters(literals)


@pytest.mark.parametrize(
    ("threshold", "size"),
    [(0.8, 63), (0.8, 117), (0.8, 126), (0.9, 133), (0.2, 18)],
)
def test_prefix_length_never_rounds_the_overlap_bound_up(
    threshold: float, size: int
) -> None:
    """The suffix must stay strictly below the exact overlap bound.

    At t=0.8, size=63 the float product ``0.8/1.8*63`` is
    ``28.000000000000004``, so ``ceil`` returns 29 although the bound is 28.
    The resulting prefix of 35 instead of 36 can let a pair with Jaccard
    exactly 0.8 slip through disjoint prefixes.
    """
    alpha_numerator, alpha_denominator = schema_mod._jaccard_alpha_parts(threshold)
    prefix = schema_mod._prefix_length(size, alpha_numerator, alpha_denominator)
    suffix = size - prefix

    assert suffix * alpha_denominator < alpha_numerator * size


def test_duplicate_heavy_literals_cluster_identically() -> None:
    literals = [
        _literal(index, {"a", "b", "c"} if index % 4 else {"a", "b", "c", "d"})
        for index in range(40)
    ]

    assert schema_mod._cluster_by_jaccard(literals) == _exhaustive_clusters(literals)


def test_empty_keysets_are_only_similar_to_each_other() -> None:
    literals = [
        _literal(0, set()),
        _literal(1, set()),
        _literal(2, {"a", "b", "c"}),
        _literal(3, set()),
    ]

    clusters = schema_mod._cluster_by_jaccard(literals)

    assert clusters == _exhaustive_clusters(literals)
    assert [len(cluster) for cluster in clusters] == [3, 1]


def test_clustering_scores_far_fewer_pairs_than_the_all_pairs_scan(
    monkeypatch,
) -> None:
    rng = random.Random(23)
    pool = [f"key_{index:02d}" for index in range(200)]
    literals = [
        _literal(index, set(rng.sample(pool, rng.randint(3, 6))))
        for index in range(600)
    ]
    expected = _exhaustive_clusters(literals)

    calls = 0
    real_jaccard = schema_mod._jaccard

    def counting_jaccard(a: frozenset, b: frozenset) -> float:
        nonlocal calls
        calls += 1
        return real_jaccard(a, b)

    monkeypatch.setattr(schema_mod, "_jaccard", counting_jaccard)
    clusters = schema_mod._cluster_by_jaccard(literals)

    assert clusters == expected
    # The all-pairs scan would score at least one pair per literal pair.
    assert calls < len(literals) * (len(literals) - 1) // 20


def test_common_key_clustering_performance_regression(
    monkeypatch, record_property
) -> None:
    """Keep the common-key workload correct and report its cost.

    Every literal shares two keys and has one unique key, so every pair has
    Jaccard 0.5 and the default threshold produces singletons. The candidate
    size and suffix-overlap bounds prune every candidate before a Jaccard
    comparison runs. The exhaustive reference remains the correctness oracle;
    timing is reported rather than asserted against a machine-dependent
    threshold.
    """
    n = 200
    literals = [_literal(index, {"a", "b", f"key{index}"}) for index in range(n)]
    expected = _exhaustive_clusters(literals)
    calls = 0
    real_jaccard = schema_mod._jaccard

    def counting_jaccard(a: frozenset, b: frozenset) -> float:
        nonlocal calls
        calls += 1
        return real_jaccard(a, b)

    monkeypatch.setattr(schema_mod, "_jaccard", counting_jaccard)
    samples: list[float] = []
    for _ in range(3):
        calls = 0
        started = time.perf_counter()
        clusters = schema_mod._cluster_by_jaccard(literals)
        samples.append(time.perf_counter() - started)
        assert clusters == expected
        assert len(clusters) == n
        assert all(len(cluster) == 1 for cluster in clusters)

    reference_started = time.perf_counter()
    reference = _exhaustive_clusters(literals)
    reference_elapsed = time.perf_counter() - reference_started
    assert reference == expected
    assert calls == 0

    record_property("input_literals", n)
    record_property("jaccard_calls", calls)
    record_property("median_seconds", f"{statistics.median(samples):.6f}")
    record_property("reference_seconds", f"{reference_elapsed:.6f}")
    record_property("python", sys.version.split()[0])
    record_property("platform", platform.platform())
    record_property("cpu_count", os.cpu_count() or 0)


@pytest.mark.parametrize("threshold", [0.0, -0.5])
def test_nonpositive_thresholds_match_the_exhaustive_clusters(
    threshold: float,
) -> None:
    literals = [
        _literal(0, {"a", "b", "c"}),
        _literal(1, {"d", "e", "f"}),
        _literal(2, set()),
        _literal(3, {"g", "h"}, "schema-constructor:ValidationSchema"),
        _literal(4, {"i", "j"}),
    ]

    clusters = schema_mod._cluster_by_jaccard(literals, threshold=threshold)

    assert clusters == _exhaustive_clusters(literals, threshold=threshold)
    assert sorted(len(cluster) for cluster in clusters) == [1, 4]


def test_full_prefix_keysets_skip_the_prefix_index(monkeypatch) -> None:
    literals = [_literal(index, {"common", f"k{index}"}) for index in range(50)]

    def _forbidden_index(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("prefix index should be skipped for full prefixes")

    monkeypatch.setattr(schema_mod, "_PrefixIndex", _forbidden_index)

    assert schema_mod._cluster_by_jaccard(literals) == _exhaustive_clusters(literals)
