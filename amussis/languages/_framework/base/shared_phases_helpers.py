"""Helper utilities shared by detector phase runners."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_confidence, coerce_mapping
from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.base.output.terminal import log
from amussis.engine._state.filtering import make_issue
from amussis.engine.contracts.zones import should_skip_issue
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorEntry,
    LangRuntimeContract,
)
from amussis.state_io import Issue


def _boilerplate_zone_key(filepath: object, scan_root: Path | None) -> str:
    """Return the zone-map key for one boilerplate location path.

    Boilerplate entries report paths relative to the scan root they were
    produced from (jscpd is handed the CLI ``--path``), while a zone map is
    keyed by project-relative discovery keys. Composing the scan root before
    normalizing bridges the two spaces; comparing the raw entry path fails for
    every location of a ``scan --path <subdir>`` run, which drops every cluster.
    """
    raw = filepath if isinstance(filepath, str) else ""
    if not raw or scan_root is None:
        return raw
    return rel_to_project(Path(scan_root) / raw)


def _zone_map_keys(zone_map) -> set[str]:
    """Return the zone map's file keys normalized to project-relative paths.

    Discovery keys are already project-relative, so they are kept verbatim; only
    absolute entries (a map built without ``rel_fn``) pay for resolution.
    """
    keys: set[str] = set()
    for file_path in zone_map.all_files():
        text = str(file_path)
        keys.add(rel_to_project(text) if Path(text).is_absolute() else text)
    return keys


def _filter_boilerplate_entries_by_zone(
    entries: list[DetectorEntry],
    zone_map,
    *,
    scan_root: Path | None = None,
) -> list[DetectorEntry]:
    """Keep only in-scope, zone-allowed boilerplate clusters.

    ``scan_root`` is the directory the entries were produced from; pass it so
    location paths can be normalized to the zone map's project-relative keys.
    The returned entries keep their original (scan-relative) locations.
    """
    if zone_map is None:
        return entries

    known_files = _zone_map_keys(zone_map)
    filtered: list[DetectorEntry] = []
    skipped = 0
    for entry in entries:
        kept_locations = []
        for loc in entry.get("locations", []):
            zone_key = _boilerplate_zone_key(loc.get("file"), scan_root)
            if zone_key not in known_files:
                continue
            if should_skip_issue(zone_map, zone_key, "boilerplate_duplication"):
                continue
            kept_locations.append(loc)
        distinct_files = {loc["file"] for loc in kept_locations}
        if len(distinct_files) < 2:
            skipped += 1
            continue

        normalized = dict(entry)
        normalized["locations"] = sorted(
            kept_locations,
            key=lambda item: (item.get("file", ""), item.get("line", 0)),
        )
        normalized["distinct_files"] = len(distinct_files)
        filtered.append(normalized)

    if skipped:
        log(f"         zones: {skipped} boilerplate clusters excluded")
    return filtered


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a project-relative glob into a regex.

    ``*`` and ``?`` stay within one path segment; ``**`` spans segments.
    A pattern that names a directory also matches everything below it.
    """
    pattern = pattern.replace("\\", "/").removeprefix("./").rstrip("/")
    out: list[str] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    return re.compile("".join(out) + "(?:/.*)?$")


#: Directory segments that mark a tree as holding tests, matched
#: case-insensitively.
_TEST_DIR_SEGMENTS = frozenset({"test", "tests", "__tests__", "testing", "spec", "specs"})

#: Bare file stems that are test modules on their own.
_TEST_NAME_TOKENS = frozenset({"test", "tests", "spec", "specs"})


def _is_test_shaped(rel_path: str) -> bool:
    """Whether a project-relative path looks like a test module.

    ``test_roots`` is repository-supplied configuration, so it must widen only
    *where* a language looks for tests, never *what counts* as one: a glob
    matching ``apps/**`` would otherwise turn ``apps/cli/main.py`` into
    coverage evidence for every module it imports. Measured before this guard:
    a repo-shipped ``test_roots: ["apps/**"]`` moved a sub-path scan from 69.0
    to 97.9 with no test written.

    Accepts a conventional test directory anywhere in the path, or a test-shaped
    stem in either convention — ``test_foo`` / ``foo_test`` / ``foo.spec``
    (separator-delimited) and ``FooTest`` / ``FooSpec`` (capitalised suffix,
    C#/Java style). A word that merely contains "test" (``contest``,
    ``not_a_test_dir``) is not a test.
    """
    parts = rel_path.split("/")
    if any(part.lower() in _TEST_DIR_SEGMENTS for part in parts[:-1]):
        return True
    stem = Path(parts[-1]).stem
    low = stem.lower()
    if low in _TEST_NAME_TOKENS:
        return True
    if low.startswith(("test_", "tests_", "spec_", "specs_")):
        return True
    if low.endswith(("_test", "_tests", "_spec", "_specs", ".test", ".spec")):
        return True
    return stem.endswith(("Test", "Tests", "Spec", "Specs"))


def _find_test_root_files(
    path_root: Path,
    project_root: Path,
    patterns: list[str],
    exts: tuple[str, ...],
    lang: LangRuntimeContract,
) -> set[str]:
    """Find test files matching ``test_roots`` globs among the scan's candidates.

    Candidates come from the same file discovery the scan uses (the language's
    ``file_finder``, else ``find_source_files`` with the language exclusions),
    so ``amussis exclude`` entries and language file exclusions apply. A glob
    can widen *where* the language looks; only test-shaped paths count, so it
    cannot reclassify production code as coverage evidence.
    """
    regexes = [_glob_to_regex(p) for p in patterns if isinstance(p, str) and p.strip()]
    if not regexes:
        return set()
    if lang.file_finder is not None:
        candidates = lang.file_finder(project_root)
    else:
        exclusions = getattr(lang, "exclusions", None) or []
        candidates = find_source_files(
            project_root,
            list(exts),
            SourceDiscoveryOptions(
                exclusions=tuple(exclusions), project_root=project_root
            ),
        )
    found: set[str] = set()
    for candidate in candidates:
        if not candidate.endswith(exts):
            continue
        full = Path(candidate)
        if not full.is_absolute():
            full = project_root / full
        if full.resolve().is_relative_to(path_root):
            continue
        try:
            rel_path = full.relative_to(project_root).as_posix()
        except ValueError:
            continue
        if not _is_test_shaped(rel_path):
            continue
        if any(rx.match(rel_path) for rx in regexes):
            found.add(str(full))
    return found


def _find_external_test_files(
    path: Path,
    lang: LangRuntimeContract,
    *,
    get_project_root_fn: Callable[[], Path] = get_project_root,
) -> set[str]:
    """Find test files absent from the scanned language's source inventory."""
    extra = set()
    path_root = path.resolve()
    project_root = get_project_root_fn()
    test_dirs = lang.external_test_dirs or ["tests", "test"]
    exts = tuple(lang.test_file_extensions or lang.extensions)
    for test_dir in test_dirs:
        directory = project_root / test_dir
        if not directory.is_dir():
            continue
        directory_exts = exts
        if directory.resolve().is_relative_to(path_root):
            # In-scope tests using production extensions are already discovered.
            # Different test languages still need the supplemental pass.
            directory_exts = tuple(ext for ext in exts if ext not in lang.extensions)
        if not directory_exts:
            continue
        for filename in find_source_files(
            directory,
            list(directory_exts),
            SourceDiscoveryOptions(project_root=project_root),
        ):
            extra.add(str(project_root / filename))
    test_roots = getattr(lang, "test_roots", None)
    if isinstance(test_roots, list) and test_roots:
        extra |= _find_test_root_files(
            path_root, project_root, test_roots, exts, lang
        )
    return extra


def _entries_to_issues(
    detector: str,
    entries: list[DetectorEntry],
    *,
    default_name: str = "",
    include_zone: bool = False,
    zone_map=None,
) -> list[Issue]:
    """Convert detector entries to normalized issues."""
    results: list[Issue] = []
    for entry in entries:
        issue = make_issue(
            detector,
            entry["file"],
            entry.get("name", default_name),
            tier=entry["tier"],
            confidence=entry["confidence"],
            summary=entry["summary"],
            detail=coerce_mapping(entry.get("detail")),
        )
        if include_zone and zone_map is not None:
            zone = zone_map.get(entry["file"])
            if zone is not None:
                issue["zone"] = zone.value
        results.append(issue)
    return results


def _log_phase_summary(
    label: str,
    results: list[Issue],
    potential: int,
    unit: str,
    *,
    log_fn: Callable[[str], None] = log,
) -> None:
    """Emit standardized shared-phase summary logging."""
    if results:
        log_fn(f"         {label}: {len(results)} issues ({potential} {unit})")
    else:
        log_fn(f"         {label}: clean ({potential} {unit})")


def _coverage_to_dict(coverage: DetectorCoverageStatus) -> dict[str, Any]:
    return {
        "detector": coverage.detector,
        "status": coverage.status,
        "confidence": round(coerce_confidence(coverage.confidence), 2),
        "summary": coverage.summary,
        "impact": coverage.impact,
        "remediation": coverage.remediation,
        "tool": coverage.tool,
        "reason": coverage.reason,
    }


def _merge_detector_coverage(
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(existing)
    merged["status"] = (
        "reduced"
        if str(existing.get("status", "full")) == "reduced"
        or str(incoming.get("status", "full")) == "reduced"
        else "full"
    )
    merged["confidence"] = round(
        min(
            coerce_confidence(existing.get("confidence")),
            coerce_confidence(incoming.get("confidence")),
        ),
        2,
    )

    for key in ("summary", "impact", "remediation", "tool", "reason"):
        current = str(merged.get(key, "") or "").strip()
        update = str(incoming.get(key, "") or "").strip()
        if update and not current:
            merged[key] = update
        elif update and current and update not in current:
            merged[key] = f"{current} | {update}"
    return merged


def _record_detector_coverage(
    lang: LangRuntimeContract,
    coverage: DetectorCoverageStatus | None,
) -> None:
    """Merge one coverage record into ``lang.detector_coverage`` by detector id.

    The mapping is keyed by the registered detector id, so a second record for
    the same detector merges into the first instead of opening a new entry.
    Callers that publish such a second record follow this with
    :func:`_sync_coverage_warning`, so the two channels keep one record each.
    """
    if coverage is None:
        return
    normalized = _coverage_to_dict(coverage)
    detector = str(normalized.get("detector", "")).strip()
    if not detector:
        return
    existing = lang.detector_coverage.get(detector)
    if isinstance(existing, dict):
        lang.detector_coverage[detector] = _merge_detector_coverage(existing, normalized)
    else:
        lang.detector_coverage[detector] = normalized


def _sync_coverage_warning(lang: LangRuntimeContract, detector: str) -> None:
    """Publish the merged ``detector_coverage`` entry on ``coverage_warnings``.

    Both channels report the same gaps, so they must report the same number of
    records. ``detector_coverage`` is keyed by detector id, which means a second
    record for one detector merges into the first; the warnings list has to
    follow that identity instead of appending a second entry. An existing entry
    is replaced with the merged payload, so the later record's loss is published
    rather than dropped. Only a ``reduced`` entry is a warning -- a full record
    is not a gap.

    Call this right after ``_record_detector_coverage`` for a detector whose
    records are written from more than one site. It is not folded into that
    recorder because the recorder also serves detectors published only through
    ``detector_coverage`` (the review phase's security, test-coverage and
    signature gaps); changing what the runtime list and the persisted
    ``scan_coverage.warnings`` carry for those is a separate decision.
    """
    warnings = getattr(lang, "coverage_warnings", None)
    coverage = getattr(lang, "detector_coverage", None)
    if not isinstance(warnings, list) or not isinstance(coverage, dict):
        return
    merged = coverage.get(detector)
    if not isinstance(merged, dict):
        return
    if str(merged.get("status", "full")).strip().lower() != "reduced":
        return
    payload = dict(merged)
    for index, entry in enumerate(warnings):
        if isinstance(entry, dict) and str(entry.get("detector", "")).strip() == detector:
            warnings[index] = payload
            return
    warnings.append(payload)


__all__ = [
    "_coverage_to_dict",
    "_entries_to_issues",
    "_filter_boilerplate_entries_by_zone",
    "_find_external_test_files",
    "_log_phase_summary",
    "_merge_detector_coverage",
    "_record_detector_coverage",
    "_sync_coverage_warning",
]
