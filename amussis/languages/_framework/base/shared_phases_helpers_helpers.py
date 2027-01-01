"""Candidate-scanning helpers extracted from ``shared_phases_helpers``."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.engine.contracts.zones import Zone, ZoneRule, classify_file
from amussis.languages._framework.base.types import LangRuntimeContract


def _discover_test_root_candidates(
    project_root: Path,
    exts: tuple[str, ...],
    lang: LangRuntimeContract,
) -> list[str]:
    if lang.file_finder is not None:
        return lang.file_finder(project_root)
    exclusions = getattr(lang, "exclusions", None) or []
    return find_source_files(
        project_root,
        list(exts),
        SourceDiscoveryOptions(
            exclusions=tuple(exclusions), project_root=project_root
        ),
    )


def _test_root_candidate_path(
    candidate: str,
    *,
    path_root: Path,
    project_root: Path,
    exts: tuple[str, ...],
) -> tuple[Path, str] | None:
    if not candidate.endswith(exts):
        return None
    full = Path(candidate)
    if not full.is_absolute():
        full = project_root / full
    if full.resolve().is_relative_to(path_root):
        return None
    try:
        rel_path = full.relative_to(project_root).as_posix()
    except ValueError:
        return None
    return full, rel_path


def _match_test_root_candidate(
    candidate: str,
    *,
    path_root: Path,
    project_root: Path,
    exts: tuple[str, ...],
    regexes: list[re.Pattern[str]],
    zone_rules: list[ZoneRule],
) -> tuple[str | None, bool]:
    found = _test_root_candidate_path(
        candidate, path_root=path_root, project_root=project_root, exts=exts
    )
    if found is None:
        return None, False
    full, rel_path = found
    if not any(rx.match(rel_path) for rx in regexes):
        return None, False
    if classify_file(rel_path, zone_rules) != Zone.TEST:
        return None, True
    return str(full), False


def _directory_within(directory: Path, project_root: Path) -> bool:
    """True when *directory*'s resolved target stays inside *project_root*.

    A repository can ship ``tests -> /outside`` and list ``tests`` in
    ``external_test_dirs``; ``is_dir()`` follows the link, so resolving first
    is what rejects the escape.  An unresolvable path (symlink loop, denied
    parent) is not proven inside.
    """
    try:
        return directory.resolve().is_relative_to(project_root.resolve())
    except (OSError, RuntimeError):
        return False


def _test_dir_extensions(
    directory: Path,
    path_root: Path,
    exts: tuple[str, ...],
    lang: LangRuntimeContract,
) -> tuple[str, ...]:
    if not directory.resolve().is_relative_to(path_root):
        return exts
    return tuple(ext for ext in exts if ext not in lang.extensions)


def _add_directory_test_files(
    extra: set[str],
    directory: Path,
    *,
    project_root: Path,
    exts: tuple[str, ...],
    lang: LangRuntimeContract,
    path_root: Path,
) -> None:
    if not _directory_within(directory, project_root) or not directory.is_dir():
        return
    directory_exts = _test_dir_extensions(directory, path_root, exts, lang)
    if not directory_exts:
        return
    for filename in find_source_files(
        directory,
        list(directory_exts),
        SourceDiscoveryOptions(project_root=project_root),
    ):
        extra.add(str(project_root / filename))
