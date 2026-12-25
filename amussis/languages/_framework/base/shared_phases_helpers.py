"""Helper utilities shared by detector phase runners."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_confidence, coerce_mapping
from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.base.output.terminal import log
from amussis.base.rounding import rounded_confidence
from amussis.engine.contracts.issues import make_issue
from amussis.engine.contracts.zones import Zone, classify_file, should_skip_issue
from amussis.languages._framework.base.types import (
    DetectorCoverageRecord,
    DetectorCoverageStatus,
    DetectorPhase,
    LangRuntimeContract,
)
from amussis.languages._framework.base.types_shared import (
    CoverageStatus,
    PHASE_FAILURE_REASON,
)
from amussis.engine.contracts.issues import Issue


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
    entries: list[dict[str, Any]],
    zone_map,
    *,
    scan_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Keep only in-scope, zone-allowed boilerplate clusters.

    ``scan_root`` is the directory the entries were produced from; pass it so
    location paths can be normalized to the zone map's project-relative keys.
    The returned entries keep their original (scan-relative) locations.
    """
    if zone_map is None:
        return entries

    known_files = _zone_map_keys(zone_map)
    filtered: list[dict[str, Any]] = []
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
    can widen *where* the language looks; only paths classified as ``TEST`` by
    ``lang.zone_rules`` count, so it cannot reclassify production code as
    coverage evidence. Matched non-test paths are counted in a one-line summary.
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
    zone_rules = getattr(lang, "zone_rules", None) or []
    found: set[str] = set()
    ignored_non_test = 0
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
        if not any(rx.match(rel_path) for rx in regexes):
            continue
        if classify_file(rel_path, zone_rules) != Zone.TEST:
            ignored_non_test += 1
            continue
        found.add(str(full))
    if ignored_non_test:
        log(
            "         test_roots: "
            f"{ignored_non_test} matched file(s) ignored (zone != test)"
        )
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
    entries: Sequence[Mapping[str, Any]],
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
    note: str = "",
    log_fn: Callable[[str], None] = log,
) -> None:
    """Emit standardized shared-phase summary logging."""
    if results:
        summary = f"         {label}: {len(results)} issues ({potential} {unit})"
    else:
        summary = f"         {label}: clean ({potential} {unit})"
    if note:
        summary += f" — {note}"
    log_fn(summary)


def _coverage_to_dict(coverage: DetectorCoverageStatus) -> dict[str, Any]:
    return {
        "detector": coverage.detector,
        "status": coverage.status,
        "confidence": rounded_confidence(coerce_confidence(coverage.confidence), status=coverage.status),
        "summary": coverage.summary,
        "impact": coverage.impact,
        "remediation": coverage.remediation,
        "tool": coverage.tool,
        "reason": coverage.reason,
    }


def _coverage_payload_dict(raw: object) -> dict[str, Any] | None:
    """Return a plain mapping for a typed or legacy coverage payload."""
    if raw is None:
        return None
    if hasattr(raw, "__dataclass_fields__"):
        return {
            key: getattr(raw, key)
            for key in getattr(raw, "__dataclass_fields__", {})
            if hasattr(raw, key)
        }
    if isinstance(raw, Mapping):
        return dict(raw)
    return None


def normalize_coverage_record(raw: object) -> DetectorCoverageRecord | None:
    """Normalize one coverage payload onto the canonical record shape.

    This is the single normalization the runtime recorder and the persisted
    projection both use, so ``reduced`` means the same thing before and after a
    scan is written. Status is compared case- and whitespace-insensitively; a
    ``full`` record whose confidence is below 1.0 is downgraded to ``reduced``,
    exactly like a detector that admitted it only partially ran. A payload with
    no detector id is unidentifiable and reads as ``None``.
    """
    payload = _coverage_payload_dict(raw)
    if payload is None:
        return None

    detector = str(payload.get("detector") or "").strip()
    if not detector:
        return None

    status = str(payload.get("status") or "full").strip().lower() or "full"
    confidence = coerce_confidence(payload.get("confidence"))
    normalized_status: CoverageStatus = "reduced" if status == "reduced" or confidence < 1.0 else "full"
    if normalized_status == "reduced" and confidence >= 1.0:
        confidence = 0.99
    return {
        "detector": detector,
        "status": normalized_status,
        "confidence": confidence,
        "summary": str(payload.get("summary") or "").strip(),
        "impact": str(payload.get("impact") or "").strip(),
        "remediation": str(payload.get("remediation") or "").strip(),
        "tool": str(payload.get("tool") or "").strip(),
        "reason": str(payload.get("reason") or "").strip(),
    }


def _coverage_is_reduced(payload: Mapping[str, Any]) -> bool:
    return str(payload.get("status") or "").strip().lower() == "reduced"


def _canonical_explanation(*values: str) -> str:
    """Stable merge: dedupe fragments, drop contained ones, sort."""
    parts = list(dict.fromkeys(
        p.strip() for v in values for p in v.split(" | ") if p.strip()
    ))
    kept = [p for p in parts if not any(p != q and p in q for q in parts)]
    return " | ".join(sorted(kept))


def _merge_detector_coverage(
    existing: Mapping[str, Any],
    incoming: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge one detector's coverage without losing either loss.

    A detector that lost coverage twice keeps one record that says so: reduced
    if either contributor was reduced, the lowest confidence seen, and every
    non-empty explanation retained. Explanatory text is combined without
    repeating one value inside another, so recording the same loss twice stays
    idempotent - and in a canonical order, so two phase threads merging the
    same losses in either order produce the same record.
    """
    merged = dict(existing)
    confidence = min(
        coerce_confidence(existing.get("confidence")),
        coerce_confidence(incoming.get("confidence")),
    )
    reduced = _coverage_is_reduced(existing) or _coverage_is_reduced(incoming) or confidence < 1.0
    merged["status"] = "reduced" if reduced else "full"
    merged["confidence"] = rounded_confidence(confidence, status=merged["status"])
    for key in ("summary", "impact", "remediation", "tool", "reason"):
        current = str(merged.get(key, "") or "").strip()
        update = str(incoming.get(key, "") or "").strip()
        if not update:
            continue
        merged[key] = _canonical_explanation(current, update)
    return merged


def _publish_coverage_warning(
    warnings: list[Any],
    detector: str,
    record: Mapping[str, Any],
) -> None:
    """Make the runtime warning list carry exactly one copy of a reduced record.

    Mutates the list in place: the scan runtime holds this list as its preflight
    channel, so rebinding it would leave readers on a stale list. A reduced
    record replaces its first matching entry and removes later duplicates; a
    full record removes every entry for the detector.
    """
    matches = [
        index
        for index, entry in enumerate(warnings)
        if isinstance(entry, dict)
        and str(entry.get("detector") or "").strip() == detector
    ]
    for index in reversed(matches):
        del warnings[index]
    if _coverage_is_reduced(record):
        warnings.append(dict(record))
    warnings.sort(key=lambda w: (str(w.get("detector", "")), str(w.get("status", ""))) if isinstance(w, Mapping) else ("", ""))

_COVERAGE_LOCK = threading.RLock()


def _record_detector_coverage(
    lang: LangRuntimeContract | None,
    coverage: DetectorCoverageStatus | DetectorCoverageRecord | Mapping[str, Any] | None,
) -> None:
    """Merge one coverage record into the runtime's canonical coverage state.

    This is the only runtime writer of ``detector_coverage`` and
    ``coverage_warnings``. It accepts the typed status, a legacy dataclass, or
    a mapping, normalizes it, merges by the registered detector id, and
    publishes the merged reduced record to the warning channel in place -- so
    the two channels cannot disagree about one detector.

    Partial runtimes are tolerated: a missing/non-mapping ``detector_coverage``
    is a no-op (there is no canonical channel to write), and a missing/non-list
    ``coverage_warnings`` still keeps the canonical map write.
    """
    if lang is None:
        return
    coverage_map = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage_map, dict):
        return

    if isinstance(coverage, DetectorCoverageStatus):
        normalized = normalize_coverage_record(_coverage_to_dict(coverage))
    else:
        normalized = normalize_coverage_record(coverage)
    if normalized is None:
        return

    detector = str(normalized.get("detector") or "").strip()
    if not detector:
        return
    normalized["detector"] = detector

    with _COVERAGE_LOCK:
        existing = coverage_map.get(detector)
        merged = _merge_detector_coverage(existing, normalized) if isinstance(existing, dict) else normalized
        merged["detector"] = detector
        coverage_map[detector] = merged

        warnings = getattr(lang, "coverage_warnings", None)
        if isinstance(warnings, list):
            _publish_coverage_warning(warnings, detector, merged)


_PHASE_FAILURE_IMPACT = (
    "Findings this phase would have reported are missing from this scan."
)
_PHASE_FAILURE_REMEDIATION = (
    "Rerun `amussis scan`; if the phase fails again, report it."
)


def _phase_failure_detail(exc: BaseException) -> str:
    """Render an exception as one short line naming its type and message."""
    message = " ".join(str(exc).split())
    if len(message) > 200:
        message = message[:197] + "..."
    name = type(exc).__name__
    return f"{name}: {message}" if message else name


def _phase_detector_ids(phase: DetectorPhase) -> tuple[str, ...]:
    """Return the registered ids a crashed phase can emit, defensively.

    Third-party phase metadata is input: ``None``, a bare string, or a
    non-iterable must not turn one crash into a second crash inside the scan's
    isolation boundary. Non-string entries are dropped, ids are stripped, and
    order is preserved.
    """
    declared = getattr(phase, "detector_ids", ())
    if declared is None:
        declared = ()
    if isinstance(declared, str):
        declared = (declared,)
    try:
        raw_ids = tuple(declared)
    except TypeError:
        raw_ids = ()
    ids: list[str] = []
    for raw in raw_ids:
        if not isinstance(raw, str):
            continue
        detector = raw.strip()
        if detector and detector not in ids:
            ids.append(detector)
    return tuple(ids)


def phase_detector_ids(phase: DetectorPhase) -> tuple[str, ...]:
    """Return the registered detector ids ``phase`` declares (no label fallback)."""
    return _phase_detector_ids(phase)


def record_phase_failure(
    lang: LangRuntimeContract | None,
    phase: DetectorPhase,
    exc: BaseException,
) -> None:
    """Record a crashed detector phase as a gap in every channel it owned.

    One human failure entry goes on the runtime's phase ledger -- per phase, not
    per detector, so a phase that can emit several ids still reads as one
    crash. Coverage is recorded against each registered detector id the phase
    declared, because those are the ids the merge guard and the persisted
    coverage map understand; a phase that omits the metadata keeps the legacy
    label-key record rather than failing.

    The write is synchronous: the scan calls this at the isolation boundary
    before running the next phase, so a sibling's later success cannot
    corroborate absence for the crashed phase's detectors.
    """
    if lang is None:
        return

    label = str(getattr(phase, "label", phase) or "").strip() or "unknown phase"
    detail = _phase_failure_detail(exc)
    summary = f"Detector phase '{label}' failed with {detail}."
    failure: dict[str, Any] = {
        "detector": label,
        "status": "reduced",
        "confidence": 0.0,
        "summary": summary,
        "impact": _PHASE_FAILURE_IMPACT,
        "remediation": _PHASE_FAILURE_REMEDIATION,
        "tool": "",
        "reason": PHASE_FAILURE_REASON,
    }
    with _COVERAGE_LOCK:
        ledger = getattr(lang, "phase_failures", None)
        if isinstance(ledger, list):
            ledger.append(dict(failure))
        detector_ids = _phase_detector_ids(phase) or (label,)
        for detector in detector_ids:
            _record_detector_coverage(
                lang,
                DetectorCoverageStatus(
                    detector=detector,
                    status="reduced", confidence=0.0,
                    summary=summary,
                    impact=_PHASE_FAILURE_IMPACT,
                    remediation=_PHASE_FAILURE_REMEDIATION,
                    reason=PHASE_FAILURE_REASON,
                ),
            )


__all__ = [
    "_coverage_to_dict",
    "_phase_detector_ids",
    "phase_detector_ids",
    "_entries_to_issues",
    "_filter_boilerplate_entries_by_zone",
    "_find_external_test_files",
    "_log_phase_summary",
    "_merge_detector_coverage",
    "_record_detector_coverage",
    "normalize_coverage_record",
    "record_phase_failure",
]
