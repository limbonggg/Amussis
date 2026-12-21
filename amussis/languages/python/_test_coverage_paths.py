"""Path-index and identity-alias helpers for Python test coverage mapping.

Split out of ``test_coverage.py`` to keep that hook module under its
grandfathered size ceiling. Everything here is pure text/path matching: the
production index is built once per pass and threaded into the resolvers, and
the identity-alias helpers are memoized by file content.
"""

from __future__ import annotations

import re

PY_IMPORT_MODULE_RE = re.compile(
    r"(?<!\w)(?P<name>\w++)\s*=\s*import_module\(\s*['\"](?P<spec>[\w.]+)['\"]\s*\)"
)
PY_SYS_MODULES_ALIAS_RE = re.compile(
    r"sys\.modules\[\s*__name__\s*\]\s*=\s*"
    r"(?:import_module\(\s*['\"](?P<spec>[\w.]+)['\"]\s*\)|(?P<name>\w+))"
)


def _normalized_path(path: str) -> str:
    return path.replace("\\", "/")


def _assign_unique(
    table: dict[str, str], ambiguous: set[str], key: str, value: str
) -> None:
    """Record ``value`` under ``key`` unless the key already had another owner."""
    if key in ambiguous:
        return
    existing = table.get(key)
    if existing is None:
        table[key] = value
    elif existing != value:
        ambiguous.add(key)
        del table[key]


class _ProductionPathIndex:
    """Normalized-path lookup tables for one production file set.

    Building costs one pass over the production set; afterwards exact matches
    are O(1) and suffix matches touch only the candidate basename's bucket.
    The old per-candidate scan re-normalized every production path, which made
    import mapping O(repository size) per import.
    """

    __slots__ = ("_exact", "_exact_stripped", "_by_basename")

    def __init__(self, production_files: set[str]) -> None:
        exact: dict[str, str] = {}
        exact_stripped: dict[str, str] = {}
        ambiguous: set[str] = set()
        ambiguous_stripped: set[str] = set()
        by_basename: dict[str, list[tuple[str, str]]] = {}
        for production in production_files:
            normalized = _normalized_path(production)
            _assign_unique(exact, ambiguous, normalized, production)
            _assign_unique(
                exact_stripped, ambiguous_stripped, normalized.lstrip("/"), production
            )
            basename = normalized.rsplit("/", 1)[-1]
            by_basename.setdefault(basename, []).append((normalized, production))
        self._exact = exact
        self._exact_stripped = exact_stripped
        self._by_basename = by_basename

    def exact(self, candidate: str, *, stripped: bool = False) -> str | None:
        table = self._exact_stripped if stripped else self._exact
        return table.get(candidate)

    def suffix_matches(self, candidate: str) -> set[str]:
        suffix = f"/{candidate}"
        return {
            production
            for normalized, production in self._by_basename.get(
                candidate.rsplit("/", 1)[-1], ()
            )
            if normalized.endswith(suffix)
        }

    def suffix(self, candidate: str) -> str | None:
        suffix = f"/{candidate}"
        found: str | None = None
        for normalized, production in self._by_basename.get(
            candidate.rsplit("/", 1)[-1], ()
        ):
            if not normalized.endswith(suffix):
                continue
            if found is not None:
                return None
            found = production
        return found

    def basename(self, basename: str) -> str | None:
        bucket = self._by_basename.get(basename)
        return bucket[0][1] if bucket is not None and len(bucket) == 1 else None


def _match_production_candidate(
    candidate: str,
    production_files: set[str] | None = None,
    *,
    path_index: _ProductionPathIndex | None = None,
) -> str | None:
    if path_index is None:
        if production_files is None:
            return None
        path_index = _ProductionPathIndex(production_files)
    normalized_candidate = _normalized_path(candidate).lstrip("/")
    exact = path_index.exact(normalized_candidate, stripped=True)
    if exact is not None:
        return exact
    return path_index.suffix(normalized_candidate)


def _identity_alias_targets(content: str) -> tuple[str, ...]:
    import_module_aliases = {
        match.group("name"): match.group("spec")
        for match in PY_IMPORT_MODULE_RE.finditer(content)
    }

    targets: list[str] = []
    for match in PY_SYS_MODULES_ALIAS_RE.finditer(content):
        spec = match.group("spec")
        if spec:
            targets.append(spec)
            continue
        alias_name = match.group("name")
        if alias_name and alias_name in import_module_aliases:
            targets.append(import_module_aliases[alias_name])
    return tuple(targets)


def _memoized_identity_alias_targets(
    content: str, memo: dict[object, object] | None
) -> tuple[str, ...]:
    """``_identity_alias_targets`` keyed by file content for one scan."""
    if memo is None:
        return _identity_alias_targets(content)
    key = ("identity_aliases", content)
    cached = memo.get(key)
    if isinstance(cached, tuple):
        return cached
    targets = _identity_alias_targets(content)
    memo[key] = targets
    return targets
