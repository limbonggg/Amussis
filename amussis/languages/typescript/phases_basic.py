"""Basic TypeScript detector phase runners."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine._state.filtering import make_issue
from amussis.engine.contracts.zones import adjust_potential
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.base.shared_phases_helpers import (
    _coverage_to_dict,
    _record_detector_coverage,
)
from amussis.languages._framework.issue_factories import make_unused_issues
from amussis.languages.typescript.detectors.knip_adapter import KnipRunStatus
import amussis.languages.typescript.detectors.deprecated as deprecated_detector_mod
import amussis.languages.typescript.detectors.exports as exports_detector_mod
import amussis.languages.typescript.detectors.logs as logs_detector_mod
import amussis.languages.typescript.detectors.unused as unused_detector_mod
from amussis.state_io import Issue


def phase_logs(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    log_result = logs_detector_mod.detect_logs(path)
    log_entries = log_result.entries
    total_files = log_result.population_size
    log_groups: dict[tuple, list] = defaultdict(list)
    for entry in log_entries:
        log_groups[(entry["file"], entry["tag"])].append(entry)

    results = []
    for (file, tag), entries in log_groups.items():
        results.append(
            make_issue(
                "logs",
                file,
                tag,
                tier=1,
                confidence="high",
                summary=f"{len(entries)} tagged logs [{tag}]",
                detail={
                    "count": len(entries),
                    "lines": [entry["line"] for entry in entries[:20]],
                },
            )
        )
    log(f"         {len(log_entries)} instances → {len(results)} issues")
    return results, {"logs": adjust_potential(lang.zone_map, total_files)}


def phase_unused(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    entries, total_files = unused_detector_mod.detect_unused(path)
    return make_unused_issues(entries, log), {
        "unused": adjust_potential(lang.zone_map, total_files),
    }


def _record_exports_coverage(
    lang: LangRuntimeContract,
    status: KnipRunStatus | None,
) -> None:
    """Record a Knip run that did not check the tree as reduced coverage.

    A timeout is not a crash: ``_run_knip`` catches ``TimeoutExpired`` and
    returns an empty entry list, so ``_record_phase_failure`` never fires and
    the scan would otherwise report "0 dead exports" as a measured result. The
    coverage channel is the existing visibility surface
    (``persist_scan_coverage`` -> ``state["scan_coverage"]`` -> the post-scan
    integrity report), so this is deliberately not a new failure mode and leaves
    the exit code unchanged.

    ``status`` is ``None`` when a test patched ``detect_dead_exports`` with a
    plain 2-tuple; there is no run to characterise, so nothing is recorded.
    """
    if status is None:
        return
    coverage = status.coverage()
    if coverage is None:
        return
    if isinstance(getattr(lang, "detector_coverage", None), dict):
        _record_detector_coverage(lang, coverage)
    warnings = getattr(lang, "coverage_warnings", None)
    if isinstance(warnings, list) and not any(
        isinstance(entry, dict)
        and entry.get("detector") == coverage.detector
        and entry.get("reason") == coverage.reason
        for entry in warnings
    ):
        warnings.append(_coverage_to_dict(coverage))


def phase_exports(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    result = exports_detector_mod.detect_dead_exports(path)
    export_entries, total_exports = result
    _record_exports_coverage(lang, getattr(result, "status", None))
    results = []
    for entry in export_entries:
        results.append(
            make_issue(
                "exports",
                entry["file"],
                entry["name"],
                tier=2,
                confidence="high",
                summary=f"Dead export: {entry['name']}",
                detail={"line": entry.get("line"), "kind": entry.get("kind")},
            )
        )
    log(f"         {len(export_entries)} instances → {len(results)} issues")
    return results, {"exports": total_exports}


def phase_deprecated(
    path: Path, lang: LangRuntimeContract
) -> tuple[list[Issue], dict[str, int]]:
    dep_result = deprecated_detector_mod.detect_deprecated_result(path)
    dep_entries = dep_result.entries
    total_deprecated = dep_result.population_size
    results = []
    for entry in dep_entries:
        if entry["kind"] == "property":
            continue
        tier = 1 if entry["importers"] == 0 else 3
        results.append(
            make_issue(
                "deprecated",
                entry["file"],
                entry["symbol"],
                tier=tier,
                confidence="high",
                summary=f"Deprecated: {entry['symbol']} ({entry['importers']} importers)"
                + (" → safe to delete" if entry["importers"] == 0 else ""),
                detail={"importers": entry["importers"], "line": entry["line"]},
            )
        )
    log(
        f"         {len(dep_entries)} instances → {len(results)} issues (properties suppressed)"
    )
    return results, {"deprecated": total_deprecated}


__all__ = [
    "phase_deprecated",
    "phase_exports",
    "phase_logs",
    "phase_unused",
]
