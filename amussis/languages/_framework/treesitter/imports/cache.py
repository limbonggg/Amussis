"""Scan-scoped tree-sitter parse tree cache."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.runtime_state import resolve_runtime_context

if TYPE_CHECKING:
    from amussis.base.runtime_state import RuntimeContext

logger = logging.getLogger(__name__)

#: ``read_failures()`` kind recorded when a resolved path lies outside the
#: tree being scanned. It is not an exception name like the other kinds; it
#: names the refusal so ``_record_parse_read_failures`` publishes the escape
#: attempt as a coverage gap instead of dropping it.
CONTAINMENT_REFUSAL_KIND = "outside_scan_root"


def _resolved_boundary(root: Path | str) -> Path:
    """Resolve the scan root once, when it is bound.

    The predicate resolves both sides anyway; pre-resolving here keeps a
    symlinked scan root stable for the whole pass. A root that cannot be
    resolved is kept lexical so the predicate fails closed for every read.
    """
    try:
        return Path(root).resolve()
    except (OSError, RuntimeError):
        return Path(root)


def _is_within_resolved(candidate: str, root: Path) -> bool:
    """Return whether *candidate* lies inside *root*, resolved on both sides.

    Import text is repository-controlled (``require_relative "../../../x"``,
    ``source /etc/passwd.sh``), so a resolver can answer with a path outside
    the tree being scanned. Comparing a resolved target against a lexical root
    would refuse legitimate projects whose root is reached through a symlink,
    so both sides are resolved first; a path that cannot be resolved cannot be
    proven inside and is refused.
    """
    try:
        resolved_candidate = Path(candidate).resolve()
        resolved_root = Path(root).resolve()
    except (OSError, RuntimeError):
        return False
    try:
        resolved_candidate.relative_to(resolved_root)
    except ValueError:
        return False
    return True

class ParseTreeCache:
    """Cache parsed tree-sitter trees during a scan.

    Key: (resolved absolute path, grammar_name) -> (source_bytes, parsed_tree)
    Stores source_bytes so callers can use them without re-reading.
    """

    def __init__(self, runtime: RuntimeContext | None = None) -> None:
        self._runtime = runtime
        self._enabled: bool = False
        self._trees: dict[tuple[str, str], tuple[bytes, object]] = {}
        self._resolved: dict[str, str] = {}
        self._read_failures: dict[str, str] = {}
        self._scan_root: Path | None = None

    def enable(self, *, root: Path | str | None = None) -> None:
        """Enable the scan-scoped cache, binding the tree the scan reads.

        The scan entrypoint knows its target (``scan --path``); binding it here
        makes containment answer "is this inside the tree being scanned?" rather
        than "is this inside the process CWD?", which would refuse legitimate
        scans of a tree other than the operator's checkout. A ``None`` root
        keeps the direct-API fallback to the project root.
        """
        self._enabled = True
        self._trees = {}
        self._resolved = {}
        self._read_failures = {}
        self._scan_root = None if root is None else _resolved_boundary(root)

    def disable(self) -> None:
        self._enabled = False
        self._trees = {}
        self._resolved = {}
        self._read_failures = {}
        self._scan_root = None

    def resolve(self, filepath: str) -> str:
        """Return the absolute path for a discovery key.

        Phases receive paths relative to the project root (``file_paths.rel``),
        which is not the process CWD when the scan targets another tree
        (``--state`` inferring the root, ``AMUSSIS_ROOT``, a subdirectory
        scan). Reading a relative key as-is failed silently and every
        tree-sitter phase reported zero findings.

        Resolution uses the owning runtime's root, so a cache handed to an
        explicit runtime does not silently fall back to the ambient one.
        """
        resolved = self._resolved.get(filepath)
        if resolved is None:
            project_root = None if self._runtime is None else self._runtime.project_root
            resolved = resolve_path(filepath, project_root=project_root)
            if self._enabled:
                self._resolved[filepath] = resolved
        return resolved

    def _containment_root(self) -> Path:
        """Return the root a read must stay inside.

        The bound scan root wins: it is the tree the current scan reads, which
        need not be the process CWD. Direct API users who never bind one fall
        back to the project root, the same root :meth:`resolve` anchors
        relative keys at, so the boundary and the resolution cannot disagree.
        """
        if self._scan_root is not None:
            return self._scan_root
        return get_project_root(
            project_root=None if self._runtime is None else self._runtime.project_root
        )

    def _record_read_failure(self, resolved: str, kind: str, detail: str) -> None:
        """Record and log one unreadable path, once per drain window."""
        if resolved not in self._read_failures:
            logger.warning(
                "Could not read %s for tree-sitter parsing: %s", resolved, detail
            )
        self._read_failures[resolved] = kind

    def get_or_parse(
        self, filepath: str, parser, grammar: str
    ) -> tuple[bytes, object] | None:
        """Read file and parse, returning (source_bytes, tree). Uses cache if enabled.

        Returns ``None`` for a file that cannot be read and records it in
        ``read_failures()``: callers must be able to tell "nothing to report"
        from "not analysed". A resolved path outside the tree being scanned is
        refused the same way, under ``CONTAINMENT_REFUSAL_KIND`` — resolver
        output comes from repository-controlled import text, so it must never
        make the scanner open an arbitrary path on the operator's machine, and
        the refusal must surface as a coverage gap rather than as a clean file.
        """
        resolved = self.resolve(filepath)
        # Key on the resolved path: callers spell the same file both ways
        # (``graph.py`` absolute, ``smells.py`` relative), and two spellings
        # must not mean two parses.
        key = (resolved, grammar)
        if self._enabled and key in self._trees:
            return self._trees[key]

        boundary = self._containment_root()
        if not _is_within_resolved(resolved, boundary):
            self._record_read_failure(
                resolved,
                CONTAINMENT_REFUSAL_KIND,
                f"the path resolves outside the scanned tree {boundary}",
            )
            return None

        try:
            source = Path(resolved).read_bytes()
        except OSError as exc:
            self._record_read_failure(resolved, type(exc).__name__, str(exc))
            return None

        tree = parser.parse(source)
        if self._enabled:
            self._trees[key] = (source, tree)
        return source, tree

    def read_failures(self) -> dict[str, str]:
        """Return unreadable files as ``{absolute path: error kind}``."""
        return dict(self._read_failures)

    def take_read_failures(self) -> dict[str, str]:
        """Return and clear the recorded read failures."""
        failures = self._read_failures
        self._read_failures = {}
        return failures

def current_parse_tree_cache(
    *, runtime: RuntimeContext | None = None
) -> ParseTreeCache:
    """Return the parse cache owned by the active runtime context."""
    resolved_runtime = resolve_runtime_context(runtime)
    cache = resolved_runtime.treesitter_parse_cache
    if isinstance(cache, ParseTreeCache):
        return cache
    owned_cache = ParseTreeCache(resolved_runtime)
    resolved_runtime.treesitter_parse_cache = owned_cache
    return owned_cache

def get_or_parse_tree(
    filepath: str,
    parser,
    grammar: str,
    *,
    runtime: RuntimeContext | None = None,
) -> tuple[bytes, object] | None:
    """Parse a file using the runtime-owned tree cache."""
    return current_parse_tree_cache(runtime=runtime).get_or_parse(
        filepath,
        parser,
        grammar,
    )

def enable_parse_cache(
    *, runtime: RuntimeContext | None = None, root: Path | str | None = None
) -> None:
    """Enable the scan-scoped cache, optionally binding the scanned tree."""
    current_parse_tree_cache(runtime=runtime).enable(root=root)

def disable_parse_cache(*, runtime: RuntimeContext | None = None) -> None:
    """Disable parse tree cache and free memory."""
    current_parse_tree_cache(runtime=runtime).disable()

def is_parse_cache_enabled(*, runtime: RuntimeContext | None = None) -> bool:
    """Check if parse cache is currently enabled."""
    return current_parse_tree_cache(runtime=runtime)._enabled

__all__ = [
    "CONTAINMENT_REFUSAL_KIND",
    "ParseTreeCache",
    "current_parse_tree_cache",
    "disable_parse_cache",
    "enable_parse_cache",
    "get_or_parse_tree",
    "is_parse_cache_enabled",
]
