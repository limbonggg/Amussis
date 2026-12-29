"""Filter external-tool findings by the scan's own exclusions.

External linters read their own config, not amussis's, so running one at the
project root reports on vendored and excluded directories the user has asked the
scan to ignore. Those findings are not actionable and, in a project with a large
vendor tree, can outnumber real ones several times over -- so they are filtered
on the way in rather than scored.

This lives on its own, with base imports only, because both the scan phase
(``tool_factories``) and the public ``languages`` facade need it, and the facade
sits inside a type-level SCC with ``engine._state``. Reaching
``tool_factories`` from the facade closed that cycle into a new module; the
filter has no engine dependency, so it does not have to be part of it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import matches_exclusion
from amussis.base.discovery.source import DEFAULT_EXCLUSIONS, get_exclusions

__all__ = ["drop_excluded_entries"]


def _entry_relative_path(entry: dict[str, Any], run_path: Path) -> str | None:
    raw = str(entry.get("file") or "")
    if not raw:
        return None
    candidate = Path(raw)
    if candidate.is_absolute():
        try:
            candidate = candidate.relative_to(run_path)
        except ValueError:
            return None
    return candidate.as_posix()


def drop_excluded_entries(
    entries: list[dict[str, Any]],
    run_path: Path,
    extra_exclusions: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Drop tool findings whose path the scan excludes."""
    exclusions = (
        tuple(get_exclusions())
        + tuple(DEFAULT_EXCLUSIONS)
        + tuple(extra_exclusions)
    )
    if not exclusions:
        return entries

    kept: list[dict[str, Any]] = []
    for entry in entries:
        rel_path = _entry_relative_path(entry, run_path)
        if rel_path is None or not any(
            matches_exclusion(rel_path, pat) for pat in exclusions if pat
        ):
            kept.append(entry)
    return kept
