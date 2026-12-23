"""Schema-drift clustering for Python dict literals."""

from __future__ import annotations

import ast
import heapq
import logging
import math
from collections import Counter, defaultdict
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_py_files

from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import parse_python_ast, walk_nodes
from .shared import _is_singular_plural, _levenshtein

logger = logging.getLogger(__name__)

_SCHEMA_CONSTRUCTOR_SCOPE_CORRECTION_RULE = (
    "python.dict_keys.schema_drift.schema_constructor_scope.v1"
)


def _jaccard(a: frozenset, b: frozenset) -> float:
    if not a and not b:
        return 1.0
    shared = len(a & b)
    # |a ∪ b| == |a| + |b| - |a ∩ b|, and this avoids materializing the union.
    return shared / (len(a) + len(b) - shared)


def _read_python_file(filepath: str) -> str | None:
    file_path = (
        Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
    )
    return read_python_source(str(file_path))


def _parse_python_ast(source: str, *, filepath: str) -> ast.AST | None:
    try:
        return parse_python_ast(source, filename=filepath)
    except SyntaxError as exc:
        logger.debug(
            "Skipping unparseable python file %s in schema-drift pass: %s",
            filepath,
            exc,
        )
        return None


def _extract_literal_keyset(node: ast.Dict) -> frozenset[str] | None:
    if len(node.keys) < 3:
        return None
    if any(key is None for key in node.keys):
        return None
    literal_keys: list[str] = []
    for key in node.keys:
        if key is None:
            continue
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            return None
        literal_keys.append(key.value)
    return frozenset(literal_keys)


def _call_context_name(node: ast.Call) -> str:
    """Return a stable callee label for a call containing a dict literal."""

    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return "<dynamic>"


def _literal_comparison_scope(node: ast.Dict, parents: dict[ast.AST, ast.AST]) -> str:
    """Return the drift-comparison scope for a dict literal.

    A dict passed to a named ``*Schema`` constructor declares a validation
    contract, whereas ordinary dict literals commonly carry runtime payloads.
    Keep each schema constructor family out of the generic payload cluster;
    preserve the detector's historical global comparison for every other
    literal.
    """

    parent = parents.get(node)
    if isinstance(parent, ast.Call):
        callee_name = _call_context_name(parent)
        if callee_name.endswith("Schema"):
            return f"schema-constructor:{callee_name}"
    return "generic"


def _collect_schema_literals(files: list[str]) -> list[dict]:
    literals: list[dict] = []
    for filepath in files:
        source = _read_python_file(filepath)
        if source is None:
            continue
        tree = _parse_python_ast(source, filepath=filepath)
        if tree is None:
            continue
        parents = {
            child: parent
            for parent in walk_nodes(tree)
            for child in ast.iter_child_nodes(parent)
        }

        for node in walk_nodes(tree):
            if not isinstance(node, ast.Dict):
                continue
            keyset = _extract_literal_keyset(node)
            if keyset is None:
                continue
            literals.append(
                {
                    "file": filepath,
                    "line": node.lineno,
                    "keys": keyset,
                    "comparison_scope": _literal_comparison_scope(node, parents),
                }
            )
    return literals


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
    pointers: dict[str | None, int],
    queued: set[int],
    heap: list[int],
    assigned: list[bool],
) -> None:
    """Register a cluster member and queue the candidates its tokens enable."""
    for token in index.prefixes[member_idx]:
        member_tokens[token].append(member_idx)
        postings = index.postings[token]
        position = pointers.get(token, 0)
        while position < len(postings) and postings[position] <= member_idx:
            position += 1
        for offset in range(position, len(postings)):
            candidate_idx = postings[offset]
            if assigned[candidate_idx] or candidate_idx in queued:
                continue
            queued.add(candidate_idx)
            heapq.heappush(heap, candidate_idx)
        # Every posting past ``position`` is now queued; a later member with
        # the same token must not walk the tail again.
        pointers[token] = len(postings)


def _shares_similar_member(
    candidate_idx: int,
    literals: list[dict],
    sizes: list[int],
    index: _PrefixIndex,
    member_tokens: dict[str | None, list[int]],
    threshold: float,
) -> bool:
    """Whether the candidate clears the threshold against any cluster member."""
    candidate_keys = literals[candidate_idx]["keys"]
    candidate_size = sizes[candidate_idx]
    seen: set[int] = set()
    seen_add = seen.add
    for token in index.prefixes[candidate_idx]:
        members = member_tokens.get(token)
        if not members:
            continue
        for member_idx in reversed(members):
            if member_idx in seen:
                continue
            seen_add(member_idx)
            member_size = sizes[member_idx]
            # Jaccard >= t requires max(|a|, |b|) <= min(|a|, |b|) / t.
            larger = member_size if member_size > candidate_size else candidate_size
            smaller = candidate_size if member_size > candidate_size else member_size
            if larger * threshold > smaller + 1e-9:
                continue
            if _jaccard(literals[member_idx]["keys"], candidate_keys) >= threshold:
                return True
    return False


def _cluster_by_jaccard(
    literals: list[dict],
    *,
    threshold: float = 0.8,
    respect_comparison_scope: bool = True,
) -> list[list[dict]]:
    """Greedy single-linkage clustering by Jaccard similarity threshold.

    Candidate pairs come from a rare-first prefix index instead of an
    all-pairs scan: a pair above the threshold must share a token inside both
    prefixes, so only those pairs are ever scored.  Cluster discovery still
    visits literals in their original order, preserving the exact greedy
    assignment of the exhaustive scan. A non-positive threshold or a prefix
    that covers every key set falls back to the plain all-pairs scan.
    """
    if len(literals) < 2:
        return [[literal] for literal in literals]
    if threshold > 0:
        alpha_num, alpha_den = _jaccard_alpha_parts(threshold)
        compare_all = all(
            _prefix_length(len(lit["keys"]), alpha_num, alpha_den) >= len(lit["keys"])
            for lit in literals
        )
    else:
        compare_all = True
    index = None if compare_all else _PrefixIndex(literals, threshold)
    sizes = [len(literal["keys"]) for literal in literals]
    clusters: list[list[dict]] = []
    assigned = [False] * len(literals)

    for root_idx in range(len(literals)):
        if assigned[root_idx]:
            continue
        root_scope = literals[root_idx].get("comparison_scope", "generic")
        member_indices = [root_idx]
        assigned[root_idx] = True
        if compare_all:
            for probe_idx in range(root_idx + 1, len(literals)):
                if assigned[probe_idx]:
                    continue
                if respect_comparison_scope and literals[probe_idx].get(
                    "comparison_scope", "generic"
                ) != root_scope:
                    continue
                if any(
                    _jaccard(literals[m]["keys"], literals[probe_idx]["keys"])
                    >= threshold
                    for m in member_indices
                ):
                    member_indices.append(probe_idx)
                    assigned[probe_idx] = True
            clusters.append([literals[i] for i in member_indices])
            continue
        member_tokens: dict[str | None, list[int]] = defaultdict(list)
        pointers: dict[str | None, int] = {}
        queued = {root_idx}
        heap: list[int] = []
        _index_member(
            index, root_idx, member_tokens, pointers, queued, heap, assigned
        )
        while heap:
            probe_idx = heapq.heappop(heap)
            if assigned[probe_idx] or probe_idx <= member_indices[-1]:
                continue
            if respect_comparison_scope and literals[probe_idx].get(
                "comparison_scope", "generic"
            ) != root_scope:
                continue
            if not _shares_similar_member(
                probe_idx, literals, sizes, index, member_tokens, threshold
            ):
                continue
            member_indices.append(probe_idx)
            assigned[probe_idx] = True
            _index_member(
                index, probe_idx, member_tokens, pointers, queued, heap, assigned
            )
        clusters.append([literals[member_idx] for member_idx in member_indices])

    return clusters


def _cluster_key_frequency(cluster: list[dict]) -> dict[str, int]:
    freq: dict[str, int] = defaultdict(int)
    for member in cluster:
        for key in member["keys"]:
            freq[key] += 1
    return freq


def _closest_consensus_key(outlier_key: str, consensus: set[str]) -> str | None:
    """The nearest consensus key, or None when none is close enough.

    Iterating ``consensus`` returned whichever qualifying key hash order yielded
    first, so the suggested spelling changed between runs: ``_closest_consensus_key(
    "nam", {"name", "nums", "note"})`` answered ``nums`` on PYTHONHASHSEED 1/2 and
    ``name`` on 3/4. Ranking by ``(distance, key)`` makes the answer stable *and*
    picks the closest match instead of an arbitrary one that merely qualified.
    """
    candidates: list[tuple[int, str]] = []
    for key in consensus:
        distance = _levenshtein(outlier_key, key)
        if distance <= 2 or _is_singular_plural(outlier_key, key):
            candidates.append((distance, key))
    return min(candidates)[1] if candidates else None


def _build_schema_drift_issues(clusters: list[list[dict]]) -> list[dict]:
    issues: list[dict] = []
    for cluster in clusters:
        if len(cluster) < 3:
            continue

        key_freq = _cluster_key_frequency(cluster)
        threshold = 0.3 * len(cluster)
        consensus = {key for key, count in key_freq.items() if count >= threshold}

        for member in cluster:
            outlier_keys = member["keys"] - consensus
            for outlier_key in sorted(outlier_keys):
                close_match = _closest_consensus_key(outlier_key, consensus)
                present = key_freq[outlier_key]
                tier = 2 if len(cluster) >= 5 else 3
                confidence = "high" if len(cluster) >= 5 else "medium"
                suggestion = f' Did you mean "{close_match}"?' if close_match else ""
                issues.append(
                    {
                        "file": member["file"],
                        "kind": "schema_drift",
                        "key": outlier_key,
                        "line": member["line"],
                        "tier": tier,
                        "confidence": confidence,
                        "summary": (
                            f"Schema drift: {len(cluster) - present}/{len(cluster)} dict literals use different "
                            f'key, but {member["file"]}:{member["line"]} uses "{outlier_key}".{suggestion}'
                        ),
                        "detail": (
                            f'Cluster of {len(cluster)} similar dict literals. Key "{outlier_key}" appears in '
                            f"only {present}. Consensus keys: {sorted(consensus)}"
                        ),
                    }
                )
    return issues


def _issue_locator(issue: dict) -> tuple[str, int, str]:
    """Return the stable locator shared by schema-drift findings and literals."""

    return str(issue["file"]), int(issue["line"]), str(issue["key"])


def _semantic_correction_entries(
    literals: list[dict],
    scoped_issues: list[dict],
) -> list[dict]:
    """Identify legacy-only findings invalidated by schema-constructor scope.

    Recreate only direct cross-scope clusters rooted at schema constructors.
    That proves the legacy global comparison would have joined the literals
    without repeating a second quadratic cluster pass over every generic
    runtime payload in the repository.
    """

    scoped_locators = {_issue_locator(issue) for issue in scoped_issues}
    corrections: list[dict] = []
    schema_indices = [
        literal_idx
        for literal_idx, literal in enumerate(literals)
        if literal.get("comparison_scope", "generic").startswith(
            "schema-constructor:"
        )
    ]
    if not schema_indices:
        return corrections
    index = _PrefixIndex(literals, 0.8)

    for literal_idx in schema_indices:
        literal = literals[literal_idx]
        comparison_scope = literal.get("comparison_scope", "generic")
        cross_scope_indices = sorted(
            {
                candidate_idx
                for token in index.prefixes[literal_idx]
                for candidate_idx in index.postings[token]
                if candidate_idx != literal_idx
                and literals[candidate_idx].get("comparison_scope", "generic")
                != comparison_scope
                and _jaccard(literal["keys"], literals[candidate_idx]["keys"]) >= 0.8
            }
        )
        if len(cross_scope_indices) < 2:
            # A cluster needs three members before it can report drift.
            continue
        cross_scope_cluster = [
            literal,
            *(literals[candidate_idx] for candidate_idx in cross_scope_indices),
        ]
        for issue in _build_schema_drift_issues([cross_scope_cluster]):
            locator = _issue_locator(issue)
            if locator in scoped_locators:
                continue
            if (
                locator[0] != literal["file"]
                or locator[1] != literal["line"]
                or locator[2] not in literal["keys"]
            ):
                continue
            corrections.append(
                {
                    "file": locator[0],
                    "line": locator[1],
                    "key": locator[2],
                    "tier": issue["tier"],
                    "confidence": issue["confidence"],
                    "summary": issue["summary"],
                    "comparison_scope": comparison_scope,
                    "rule": _SCHEMA_CONSTRUCTOR_SCOPE_CORRECTION_RULE,
                }
            )

    return corrections


def detect_schema_drift_with_semantic_corrections(
    path: Path,
) -> tuple[list[dict], int, list[dict]]:
    """Detect drift and return proven legacy-only schema-scope corrections."""
    files = find_py_files(path)
    all_literals = _collect_schema_literals(files)
    if len(all_literals) < 3:
        return [], len(all_literals), []

    clusters = _cluster_by_jaccard(all_literals, threshold=0.8)
    issues = _build_schema_drift_issues(clusters)
    corrections = _semantic_correction_entries(all_literals, issues)
    return issues, len(all_literals), corrections


def detect_schema_drift(path: Path) -> tuple[list[dict], int]:
    """Cluster dict literals by key similarity and report outlier keys."""

    issues, checked, _corrections = detect_schema_drift_with_semantic_corrections(path)
    return issues, checked
