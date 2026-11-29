"""Tool metadata helpers (hashing, staleness checks)."""

from __future__ import annotations

import hashlib
import importlib.metadata
import logging
import tomllib
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure

TOOL_DIR = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)


def _compute_tool_hash_with_diagnostics(
    *,
    tool_dir: Path | None = None,
) -> tuple[str, int]:
    """Compute tool hash and unreadable-file count."""
    active_tool_dir = tool_dir or TOOL_DIR
    digest = hashlib.sha256()
    unreadable_files = 0
    for py_file in sorted(active_tool_dir.rglob("*.py")):
        rel_parts = py_file.relative_to(active_tool_dir).parts
        if "tests" in rel_parts:
            continue
        try:
            digest.update(str(py_file.relative_to(active_tool_dir)).encode())
            digest.update(py_file.read_bytes())
        except OSError as exc:
            unreadable_files += 1
            log_best_effort_failure(
                logger,
                f"read tool-hash source file {py_file}",
                exc,
            )
            digest.update(f"[unreadable:{py_file.name}]".encode())
            continue
    return digest.hexdigest()[:12], unreadable_files



# Scan-session memo for compute_tool_hash.  Package sources are static during a
# single scan, but --by-language merges once per language and each merge used to
# rehash ~1600 files (~200 ms apiece).  The memo is scoped to one CLI scan
# invocation; outside that scope every call recomputes so tests that patch
# TOOL_DIR and mutate fixture files still observe fresh hashes.
_TOOL_HASH_MEMO: dict[Path | None, str] = {}
_TOOL_HASH_MEMO_DEPTH = 0


@contextmanager
def tool_hash_memo_scope():
    """Memoize compute_tool_hash for the duration of one scan invocation."""
    global _TOOL_HASH_MEMO_DEPTH
    _TOOL_HASH_MEMO_DEPTH += 1
    try:
        yield
    finally:
        _TOOL_HASH_MEMO_DEPTH -= 1
        if _TOOL_HASH_MEMO_DEPTH == 0:
            _TOOL_HASH_MEMO.clear()


def compute_tool_hash(*, tool_dir: Path | None = None) -> str:
    """Compute a content hash of all .py files in the amussis package."""
    if _TOOL_HASH_MEMO_DEPTH > 0:
        cached = _TOOL_HASH_MEMO.get(tool_dir)
        if cached is not None:
            return cached
        digest, _ = _compute_tool_hash_with_diagnostics(tool_dir=tool_dir)
        _TOOL_HASH_MEMO[tool_dir] = digest
        return digest
    digest, _ = _compute_tool_hash_with_diagnostics(tool_dir=tool_dir)
    return digest


def _version_from_pyproject() -> str:
    """Read the project version from ``pyproject.toml`` in a source checkout."""
    pyproject = TOOL_DIR.parent / "pyproject.toml"
    try:
        with pyproject.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return ""
    version = data.get("project", {}).get("version", "")
    return str(version).strip()


@lru_cache(maxsize=1)
def current_tool_version() -> str:
    """Return the running tool's version without touching every source file.

    Prefers installed distribution metadata and falls back to ``pyproject.toml``
    for source checkouts, where the package is imported without being installed.
    Returns ``""`` when neither source is readable, so callers skip the
    comparison instead of reporting a change they cannot prove.
    """
    try:
        return importlib.metadata.version("amussis")
    except (importlib.metadata.PackageNotFoundError, OSError, ValueError):
        return _version_from_pyproject()


def check_tool_staleness(
    state: dict,
    *,
    tool_dir: Path | None = None,
    deep: bool = False,
) -> str | None:
    """Return a warning when the tool changed since the recorded scan.

    ``deep=False`` (the default) compares the recorded ``tool_version`` string:
    O(1), safe to call from ``status``/``next``/``show``. ``deep=True`` recomputes
    the content hash of every package source file — ~200 ms over ~1600 files —
    and belongs to ``scan``, which already pays that cost when it records
    ``tool_hash``.
    """
    if deep:
        return _check_tool_hash_staleness(state, tool_dir=tool_dir)
    return _check_tool_version_staleness(state)


def _check_tool_version_staleness(state: dict) -> str | None:
    """Cheap staleness check: compare recorded and running tool versions."""
    stored = str(state.get("tool_version") or "").strip()
    if not stored:
        return None
    current = current_tool_version()
    if not current or current == stored:
        return None
    return (
        f"Tool version changed since last scan (was {stored}, now {current}). "
        "Scores will refresh on next scan"
    )


def _check_tool_hash_staleness(
    state: dict,
    *,
    tool_dir: Path | None = None,
) -> str | None:
    """Deep staleness check: recompute the source hash of the package."""
    stored = state.get("tool_hash")
    if not stored:
        return None
    current, unreadable_files = _compute_tool_hash_with_diagnostics(tool_dir=tool_dir)
    if current != stored:
        suffix = (
            f" ({unreadable_files} unreadable file(s) encountered while hashing)"
            if unreadable_files > 0
            else ""
        )
        return (
            f"Tool code changed since last scan (was {stored}, now {current}){suffix}. "
            "Scores will refresh on next scan"
        )
    if unreadable_files > 0:
        return (
            f"Tool hash check completed with {unreadable_files} unreadable file(s); "
            "staleness verification may be incomplete."
        )
    return None


_NEEDS_RESCAN_WARNING = (
    "Config changed — scores may be stale. Run: amussis scan"
)


def check_config_staleness(config: dict) -> str | None:
    """Return warning if config changes have invalidated cached scores."""
    if config.get("needs_rescan"):
        return _NEEDS_RESCAN_WARNING
    return None


__all__ = [
    "TOOL_DIR",
    "check_config_staleness",
    "check_tool_staleness",
    "compute_tool_hash",
    "current_tool_version",
    "tool_hash_memo_scope",
]
