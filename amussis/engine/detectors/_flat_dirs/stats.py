"""Directory counting and hierarchy tracking for flat-directory detection."""

from __future__ import annotations

import logging
from collections import Counter
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_scan_file

logger = logging.getLogger(__name__)


def _lexical_parent_rel(file_path: str, root_abs: Path) -> Path | None:
    """Directory of ``file_path`` relative to the scan root, without resolving links.

    Used when a symlink points outside the scan root: the file still belongs to
    the directory it is spelled in, so dropping it would let that directory slip
    under the flat-directory threshold and never be reported.
    """
    lexical = Path(file_path)
    if not lexical.is_absolute():
        lexical = root_abs / lexical
    try:
        return lexical.parent.relative_to(root_abs)
    except ValueError:
        return None

def _parent_rel_to_root(
    resolved_file: Path, file_path: str, root_abs: Path
) -> Path | None:
    """Directory of one file relative to the scan root, or None if unresolvable.

    ``resolve_scan_file`` resolves symlinks, so a link pointing outside the root
    resolves to a path ``relative_to`` rejects. Such a file is still a file of
    the directory it is spelled in: fall back to the lexical parent rather than
    dropping it from the census.
    """
    try:
        return resolved_file.resolve().parent.relative_to(root_abs)
    except (OSError, ValueError):
        return _lexical_parent_rel(file_path, root_abs)

def build_dir_stats(
    scan_root: Path,
    files: list[str],
) -> tuple[Counter[str], dict[str, set[str]]]:
    """Build per-directory file counts and direct-child directory relationships."""
    dir_counts: Counter[str] = Counter()
    child_dirs: dict[str, set[str]] = {}
    root_abs = scan_root.resolve()
    for file_path in files:
        try:
            resolved_file = resolve_scan_file(file_path, scan_root=scan_root)
        except OSError as exc:
            logger.debug("Skipping unresolvable file %s: %s", file_path, exc)
            continue
        parent_rel = _parent_rel_to_root(resolved_file, file_path, root_abs)
        if parent_rel is None:
            logger.debug("Skipping unresolvable file %s", file_path)
            continue

        # Keys are composed with the resolved root and never re-resolved: a
        # lexical fallback names a directory *inside* the scan root, and
        # ``.resolve()`` would follow the escaping symlink straight back out of
        # it, filing the file under a directory the scan never covered.
        parent = str(root_abs / parent_rel)
        dir_counts[parent] += 1
        parts = parent_rel.parts
        for idx in range(len(parts) - 1):
            ancestor = str(root_abs / Path(*parts[: idx + 1]))
            child = str(root_abs / Path(*parts[: idx + 2]))
            child_dirs.setdefault(ancestor, set()).add(child)
    return dir_counts, child_dirs


def all_tracked_dirs(
    dir_counts: Counter[str],
    child_dirs: dict[str, set[str]],
) -> set[str]:
    """Collect all directories present in either file counts or hierarchy edges."""
    tracked_dirs: set[str] = set(dir_counts.keys())
    tracked_dirs.update(child_dirs.keys())
    for children in child_dirs.values():
        tracked_dirs.update(children)
    return tracked_dirs


__all__ = ["all_tracked_dirs", "build_dir_stats"]
