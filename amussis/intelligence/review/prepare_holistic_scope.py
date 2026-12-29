"""File-scope filtering helpers for holistic review payload assembly.

Review evidence is exchanged as canonical project-root-relative POSIX paths.
Every path that enters this module is a discovery key (already stated relative
to the project root) or an absolute path; neither may be re-anchored at the
process CWD. A path that cannot be resolved to a location inside the project
root is refused rather than carried forward.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import get_project_root
from amussis.engine.contracts.zones import EXCLUDED_ZONE_VALUES, Zone

_NON_PRODUCTION_ZONES = frozenset(EXCLUDED_ZONE_VALUES)
logger = logging.getLogger(__name__)


def _looks_like_windows_drive(text: str) -> bool:
    """True for a Windows drive-qualified spelling on any host.

    ``Path("C:/x")`` is not absolute on POSIX, so a drive letter would otherwise
    resolve as an ordinary in-project directory name and survive as evidence.
    The check applies only to non-absolute input: on a Windows host every
    legitimate absolute path is drive-qualified (``C:/...``), and those must
    reach resolution so an in-project file canonicalizes instead of being
    dropped wholesale.  A *relative* drive-qualified spelling (``C:file``) is
    never a legitimate input on any host and stays refused everywhere.
    """
    return len(text) >= 2 and text[0].isalpha() and text[1] == ":"


def _resolve_project_candidate(
    filepath: str,
    text: str,
    root: Path,
) -> Path | None:
    candidate = Path(text)
    if not candidate.is_absolute() and _looks_like_windows_drive(text):
        return None
    try:
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (root / candidate).resolve()
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("Skipping unresolvable review file path %r: %s", filepath, exc)
        return None
    return resolved


def _relative_canonical_path(resolved: Path, root: Path) -> str | None:
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        return None
    canonical = relative.as_posix()
    if not canonical or canonical in {".", ".."}:
        return None
    return canonical


def canonical_project_path(
    filepath: object,
    *,
    project_root: Path | None = None,
) -> str | None:
    """Return *filepath* as a canonical project-root-relative POSIX path.

    Accepts a discovery key (project-root anchored) or an absolute path.
    Relative paths are anchored at the project root, never at the process CWD,
    so a prepare started from a project subdirectory cannot produce ``src/src``.
    ``..`` escapes, absolute paths outside the root, Windows drive-relative
    spellings, and symlinks whose target lies outside the root all return
    ``None``: resolution is real, not lexical.

    Absoluteness is decided by the host platform first: on Windows a
    drive-qualified absolute path (``C:/project/src/a.py``) is exactly what
    discovery hands in, so it must resolve and pass the same containment
    check as any other absolute input.  On POSIX the same spelling is not
    absolute, so it is refused as a drive-qualified injection rather than
    re-anchored as a directory literally named ``C:`` -- host semantics decide
    what is genuine, never the string alone.
    """
    if not isinstance(filepath, str):
        return None
    text = filepath.strip().replace("\\", "/")
    if not text:
        return None
    root = (project_root or get_project_root()).resolve()
    resolved = _resolve_project_candidate(filepath, text, root)
    if resolved is None:
        return None
    return _relative_canonical_path(resolved, root)


def _scan_containment_root(base_path: Path | None, project_root: Path) -> Path | None:
    """Return the resolved scan root when it is inside *project_root*."""
    if not isinstance(base_path, Path):
        return None
    try:
        scan_root = base_path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("Ignoring invalid review scan root %s: %s", base_path, exc)
        return None
    return scan_root if scan_root.is_relative_to(project_root) else None


def _zone_excluded(filepath: str, zone_map: object) -> bool:
    if zone_map is None:
        return False
    zone_get = getattr(zone_map, "get", None)
    zone = zone_get(filepath) if callable(zone_get) else None
    zone_value = getattr(zone, "value", zone)
    if zone_value is None:
        zone_value = Zone.PRODUCTION.value
    if not isinstance(zone_value, str):
        zone_value = str(zone_value)
    return zone_value in _NON_PRODUCTION_ZONES


def collect_allowed_review_files(
    files: list[str],
    lang: object,
    *,
    base_path: Path | None = None,
) -> set[str]:
    """Return canonical project-relative production paths allowed for review.

    The returned set holds exactly one canonical spelling per file. Aliases
    (``./`` prefixes, absolute duplicates) are not expanded into extra entries:
    callers canonicalize their inputs and compare with exact membership.
    """
    allowed: set[str] = set()
    zone_map = getattr(lang, "zone_map", None)
    resolved_root = get_project_root().resolve()
    scan_root = _scan_containment_root(base_path, resolved_root)
    for filepath in files:
        canonical = canonical_project_path(filepath, project_root=resolved_root)
        if canonical is None:
            continue
        if scan_root is not None and not (resolved_root / canonical).resolve().is_relative_to(
            scan_root
        ):
            continue
        if _zone_excluded(filepath, zone_map):
            continue
        allowed.add(canonical)
    return allowed


def _canonical_in_scope(filepath: object, allowed_files: set[str]) -> str | None:
    """Canonicalize *filepath* and return it only when it is allowlisted."""
    canonical = canonical_project_path(filepath)
    if canonical is None or canonical not in allowed_files:
        return None
    return canonical


def file_in_allowed_scope(filepath: object, allowed_files: set[str]) -> bool:
    """True when *filepath* resolves inside the project and is allowlisted."""
    return _canonical_in_scope(filepath, allowed_files) is not None


def filter_issue_focus_to_scope(
    issue_focus: object,
    allowed_files: set[str],
) -> dict[str, object] | None:
    """Drop out-of-scope related_files from historical issue focus payload."""
    if not isinstance(issue_focus, dict):
        return None
    issues_raw = issue_focus.get("issues", [])
    issues: list[dict[str, object]] = []
    if isinstance(issues_raw, list):
        for raw_issue in issues_raw:
            if not isinstance(raw_issue, dict):
                continue
            issue = dict(raw_issue)
            related_raw = issue.get("related_files", [])
            if isinstance(related_raw, list):
                issue["related_files"] = [
                    canonical
                    for path in related_raw
                    if (canonical := _canonical_in_scope(path, allowed_files))
                    is not None
                ]
            issues.append(issue)
    scoped = dict(issue_focus)
    scoped["issues"] = issues
    scoped["selected_count"] = len(issues)
    return scoped


def test_zone_paths(lang: object) -> frozenset[str]:
    """Canonical project-relative paths of every TEST-zone file in the zone map.

    Exact membership source for the ``test_strategy`` evidence pierce: the
    zone rules already encode every per-language test convention (colocated
    ``.spec.ts``/``.test.ts``, C# ``Tests/``, Kotlin ``commonTest``, rust
    ``tests.rs`` …), so membership never drifts from classification the way a
    mirrored path-shape predicate does.
    """
    zone_map = getattr(lang, "zone_map", None)
    if zone_map is None:
        return frozenset()
    items_fn = getattr(zone_map, "items", None)
    if callable(items_fn):
        pairs = list(items_fn())
    else:
        all_files_fn = getattr(zone_map, "all_files", None)
        get_fn = getattr(zone_map, "get", None)
        if not callable(all_files_fn) or not callable(get_fn):
            return frozenset()
        pairs = [(filepath, get_fn(filepath)) for filepath in all_files_fn()]
    out: set[str] = set()
    for filepath, zone in pairs:
        if getattr(zone, "value", zone) != "test":
            continue
        canonical = canonical_project_path(filepath)
        if canonical is not None:
            out.add(canonical)
    return frozenset(out)


def _is_test_strategy_batch(batch: dict) -> bool:
    dimensions = batch.get("dimensions")
    return isinstance(dimensions, list) and dimensions == ["test_strategy"]


def _scoped_evidence_file(
    filepath: object,
    allowed_files: set[str],
    *,
    allow_test_zone: bool,
    test_zone_files: frozenset[str] | None,
) -> str | None:
    canonical = _canonical_in_scope(filepath, allowed_files)
    if canonical is not None:
        return canonical
    if not (allow_test_zone and test_zone_files):
        return None
    candidate = canonical_project_path(filepath)
    if candidate is not None and candidate in test_zone_files:
        return candidate
    return None


def _filtered_evidence_files(
    evidence: list,
    allowed_files: set[str],
    *,
    allow_test_zone: bool,
    test_zone_files: frozenset[str] | None,
) -> list[str]:
    scoped_evidence: list[str] = []
    for filepath in evidence:
        canonical = _scoped_evidence_file(
            filepath,
            allowed_files,
            allow_test_zone=allow_test_zone,
            test_zone_files=test_zone_files,
        )
        if canonical is not None:
            scoped_evidence.append(canonical)
    return scoped_evidence


def filter_evidence_to_scope(
    batch: dict,
    allowed_files: set[str],
    *,
    test_zone_files: frozenset[str] | None = None,
) -> dict:
    """Return a copy of *batch* with out-of-scope ``evidence_files`` stripped.

    Surviving entries are rewritten to their canonical project-root-relative
    spelling, so an alias never reaches the packet. ``evidence_files_truncated``
    is deliberately left untouched: it records the cap-time drop the collector's
    priority order already disclosed, not what survives scope filtering. A list
    emptied by stripping stays ``[]`` (the dimension truthfully has no in-scope
    evidence), and the collector attribution is preserved.

    Narrow exception: a ``test_strategy`` batch may also name canonical
    in-project paths that are members of ``test_zone_files`` -- the exact
    TEST-zone classification shared by the testing_api collector's own
    source (``lang.zone_map``), so colocated per-language test conventions
    never drift from what the collector emits. Containment still holds
    (``canonical_project_path`` refuses parent, absolute-outside, and
    symlink escapes) and every other dimension keeps the production-only
    allowlist.
    """
    scoped = dict(batch)
    evidence = scoped.get("evidence_files")
    if not isinstance(evidence, list):
        return scoped
    allow_test_zone = _is_test_strategy_batch(scoped)
    scoped["evidence_files"] = _filtered_evidence_files(
        evidence,
        allowed_files,
        allow_test_zone=allow_test_zone,
        test_zone_files=test_zone_files,
    )
    return scoped


def _scope_concern_signal(
    signal: object, allowed_files: set[str]
) -> dict[str, Any] | None:
    if not isinstance(signal, dict):
        return None
    canonical = _canonical_in_scope(signal.get("file"), allowed_files)
    if canonical is None:
        return None
    if canonical != signal.get("file"):
        return {**signal, "file": canonical}
    return signal


def _scope_concern_signals(
    signals: list, allowed_files: set[str]
) -> list[dict[str, Any]]:
    scoped_signals: list[dict[str, Any]] = []
    for signal in signals:
        scoped = _scope_concern_signal(signal, allowed_files)
        if scoped is not None:
            scoped_signals.append(scoped)
    return scoped_signals


def _apply_concern_signals(batch: dict[str, Any], allowed_files: set[str]) -> None:
    concern_signals = batch.get("concern_signals", [])
    if not isinstance(concern_signals, list):
        return
    batch["concern_signals"] = _scope_concern_signals(concern_signals, allowed_files)
    if "concern_signal_count" in batch:
        batch["concern_signal_count"] = len(batch["concern_signals"])


def _scope_batch(
    raw_batch: object,
    allowed_files: set[str],
    test_zone_files: frozenset[str] | None,
) -> dict[str, Any] | None:
    if not isinstance(raw_batch, dict):
        return None
    batch = filter_evidence_to_scope(
        raw_batch, allowed_files, test_zone_files=test_zone_files
    )
    _apply_concern_signals(batch, allowed_files)
    issue_focus = filter_issue_focus_to_scope(
        batch.get("historical_issue_focus"),
        allowed_files,
    )
    if issue_focus is not None:
        batch["historical_issue_focus"] = issue_focus
    return batch if raw_batch.get("dimensions") else None


def filter_batches_to_file_scope(
    batches: list[dict[str, Any]],
    *,
    allowed_files: set[str],
    test_zone_files: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Strip out-of-scope files/signals from review batches."""
    if not allowed_files:
        return []

    scoped_batches: list[dict[str, Any]] = []
    for raw_batch_obj in batches:
        batch = _scope_batch(raw_batch_obj, allowed_files, test_zone_files)
        if batch is not None:
            scoped_batches.append(batch)
    return scoped_batches


__all__ = [
    "canonical_project_path",
    "test_zone_paths",
    "collect_allowed_review_files",
    "file_in_allowed_scope",
    "filter_batches_to_file_scope",
    "filter_evidence_to_scope",
    "filter_issue_focus_to_scope",
]
