"""Schema-drift clustering for Python dict literals."""

from __future__ import annotations

import ast
import logging
from collections import defaultdict
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_py_files

from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import parse_python_ast, walk_nodes
from .clustering import (
    _PrefixIndex,
    _cluster_literals,
    _jaccard_alpha_parts,
    _prefix_length,
)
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
    return _cluster_literals(
        literals,
        threshold=threshold,
        respect_comparison_scope=respect_comparison_scope,
        jaccard=_jaccard,
        prefix_index=_PrefixIndex,
    )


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


def _schema_drift_issue(
    *,
    cluster_size: int,
    consensus: set[str],
    key_freq: dict[str, int],
    member: dict,
    outlier_key: str,
) -> dict:
    close_match = _closest_consensus_key(outlier_key, consensus)
    present = key_freq[outlier_key]
    tier = 2 if cluster_size >= 5 else 3
    confidence = "high" if cluster_size >= 5 else "medium"
    suggestion = f' Did you mean "{close_match}"?' if close_match else ""
    return {
        "file": member["file"],
        "kind": "schema_drift",
        "key": outlier_key,
        "line": member["line"],
        "tier": tier,
        "confidence": confidence,
        "summary": (
            f"Schema drift: {cluster_size - present}/{cluster_size} dict literals use different "
            f'key, but {member["file"]}:{member["line"]} uses "{outlier_key}".{suggestion}'
        ),
        "detail": (
            f'Cluster of {cluster_size} similar dict literals. Key "{outlier_key}" appears in '
            f"only {present}. Consensus keys: {sorted(consensus)}"
        ),
    }


def _member_drift_issues(
    member: dict,
    *,
    cluster_size: int,
    consensus: set[str],
    key_freq: dict[str, int],
) -> list[dict]:
    return [
        _schema_drift_issue(
            cluster_size=cluster_size,
            consensus=consensus,
            key_freq=key_freq,
            member=member,
            outlier_key=outlier_key,
        )
        for outlier_key in sorted(member["keys"] - consensus)
    ]


def _cluster_drift_issues(cluster: list[dict]) -> list[dict]:
    if len(cluster) < 3:
        return []
    key_freq = _cluster_key_frequency(cluster)
    threshold = 0.3 * len(cluster)
    consensus = {key for key, count in key_freq.items() if count >= threshold}
    issues: list[dict] = []
    for member in cluster:
        issues.extend(
            _member_drift_issues(
                member,
                cluster_size=len(cluster),
                consensus=consensus,
                key_freq=key_freq,
            )
        )
    return issues


def _build_schema_drift_issues(clusters: list[list[dict]]) -> list[dict]:
    issues: list[dict] = []
    for cluster in clusters:
        issues.extend(_cluster_drift_issues(cluster))
    return issues


def _issue_locator(issue: dict) -> tuple[str, int, str]:
    """Return the stable locator shared by schema-drift findings and literals."""

    return str(issue["file"]), int(issue["line"]), str(issue["key"])


def _schema_literal_indices(literals: list[dict]) -> list[int]:
    return [
        literal_idx
        for literal_idx, literal in enumerate(literals)
        if literal.get("comparison_scope", "generic").startswith(
            "schema-constructor:"
        )
    ]


def _is_cross_scope_similar(
    literal: dict, candidate: dict, comparison_scope: str
) -> bool:
    if candidate.get("comparison_scope", "generic") == comparison_scope:
        return False
    return _jaccard(literal["keys"], candidate["keys"]) >= 0.8


def _cross_scope_candidate_indices(
    literals: list[dict],
    index: _PrefixIndex,
    literal_idx: int,
) -> list[int]:
    literal = literals[literal_idx]
    comparison_scope = literal.get("comparison_scope", "generic")
    candidates = {
        candidate_idx
        for token in index.prefixes[literal_idx]
        for candidate_idx in index.postings[token]
        if candidate_idx != literal_idx
        and _is_cross_scope_similar(
            literal, literals[candidate_idx], comparison_scope
        )
    }
    return sorted(candidates)


def _locator_matches_literal(locator: tuple[str, int, str], literal: dict) -> bool:
    return (
        locator[0] == literal["file"]
        and locator[1] == literal["line"]
        and locator[2] in literal["keys"]
    )


def _schema_scope_corrections(
    literal: dict,
    cross_scope_indices: list[int],
    literals: list[dict],
    scoped_locators: set[tuple[str, int, str]],
) -> list[dict]:
    comparison_scope = literal.get("comparison_scope", "generic")
    cross_scope_cluster = [
        literal,
        *(literals[candidate_idx] for candidate_idx in cross_scope_indices),
    ]
    corrections: list[dict] = []
    for issue in _build_schema_drift_issues([cross_scope_cluster]):
        locator = _issue_locator(issue)
        if locator in scoped_locators:
            continue
        if not _locator_matches_literal(locator, literal):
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
    schema_indices = _schema_literal_indices(literals)
    if not schema_indices:
        return corrections
    index = _PrefixIndex(literals, 0.8)

    for literal_idx in schema_indices:
        literal = literals[literal_idx]
        cross_scope_indices = _cross_scope_candidate_indices(
            literals, index, literal_idx
        )
        if len(cross_scope_indices) < 2:
            # A cluster needs three members before it can report drift.
            continue
        corrections.extend(
            _schema_scope_corrections(
                literal, cross_scope_indices, literals, scoped_locators
            )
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
