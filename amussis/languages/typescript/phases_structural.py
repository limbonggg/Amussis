"""Structural TypeScript phase helpers and runner."""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine.detectors import complexity as complexity_detector_mod
from amussis.engine.detectors import flat_dirs as flat_dirs_detector_mod
from amussis.engine.detectors import gods as gods_detector_mod
from amussis.engine.detectors import large as large_detector_mod
from amussis.engine.detectors import satd as satd_detector_mod
from amussis.engine.contracts.issues import make_issue
from amussis.engine.contracts.zones import (
    adjust_potential,
    denominator_files,
    filter_entries,
)
from amussis.languages._framework.base.structural import (
    add_structural_signal,
    merge_structural_signals,
)
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.issue_factories import make_flat_dir_issues, make_satd_issues
import amussis.languages.typescript.detectors.concerns as concerns_detector_mod
import amussis.languages.typescript.detectors.props as props_detector_mod
from amussis.languages.typescript.detectors.io import list_typescript_sources
from amussis.languages.typescript.extractors_components import (
    detect_passthrough_components_result,
    extract_ts_components,
)
from amussis.languages.typescript.phases_config import (
    TS_COMPLEXITY_SIGNALS,
    TS_GOD_RULES,
)
from amussis.state_io import Issue


def _detect_structural_signals(
    path: Path, lang: LangRuntimeContract
) -> tuple[list[Issue], int]:
    """Detect large files, complexity, god components, and mixed concerns."""
    structural: dict[str, dict] = {}

    large_entries, file_count = large_detector_mod.detect_large_files(
        path,
        file_finder=lang.file_finder,
        threshold=lang.large_threshold,
    )
    for entry in large_entries:
        add_structural_signal(
            structural, entry["file"], f"large ({entry['loc']} LOC)", {"loc": entry["loc"]}
        )

    complexity_entries, _ = complexity_detector_mod.detect_complexity(
        path,
        signals=TS_COMPLEXITY_SIGNALS,
        file_finder=lang.file_finder,
        threshold=lang.complexity_threshold,
    )
    for entry in complexity_entries:
        add_structural_signal(
            structural,
            entry["file"],
            f"complexity score {entry['score']}",
            {"complexity_score": entry["score"], "complexity_signals": entry["signals"]},
        )
        lang.complexity_map[entry["file"]] = entry["score"]

    god_entries, _ = gods_detector_mod.detect_gods(
        extract_ts_components(path), TS_GOD_RULES, min_reasons=2
    )
    for entry in god_entries:
        add_structural_signal(
            structural,
            entry["file"],
            f"{entry['detail'].get('hook_total', 0)} hooks ({', '.join(entry['reasons'][:2])})",
            {
                "hook_total": entry["detail"].get("hook_total", 0),
                "hook_reasons": entry["reasons"],
            },
        )

    concern_entries, _ = concerns_detector_mod.detect_mixed_concerns(path)
    for entry in concern_entries:
        add_structural_signal(
            structural,
            entry["file"],
            f"mixed: {', '.join(entry['concerns'][:3])}",
            {"concerns": entry["concerns"]},
        )

    results = merge_structural_signals(structural, log)
    return results, file_count


def _detect_flat_dirs(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], int]:
    """Detect flat directories with too many files or missing sub-organization."""
    flat_entries, dir_count = flat_dirs_detector_mod.detect_flat_dirs(
        path,
        file_finder=lang.file_finder,
        config=flat_dirs_detector_mod.FlatDirDetectionConfig(),
        zone_map=lang.zone_map,
    )
    return make_flat_dir_issues(flat_entries, log), dir_count


def _detect_props_bloat(
    path: Path,
    lang: LangRuntimeContract,
    source_files: list[str],
    denominator: list[str],
) -> tuple[list[Issue], int]:
    """Detect bloated prop interfaces in TypeScript files."""
    results: list[Issue] = []
    props_thresh = lang.props_threshold
    prop_entries, prop_count = props_detector_mod.detect_prop_interface_bloat(
        path,
        threshold=props_thresh,
        source_files=source_files,
        denominator_files=denominator,
    )
    for entry in prop_entries:
        prop_count_value = entry["prop_count"]
        if prop_count_value >= 50:
            confidence, tier = "high", 4
        elif prop_count_value >= 30:
            confidence, tier = "medium", 3
        else:
            confidence, tier = "low", 3
        results.append(
            make_issue(
                "props",
                entry["file"],
                entry["interface"],
                tier=tier,
                confidence=confidence,
                summary=(
                    f"Bloated {entry.get('kind', 'props')}: {entry['interface']} "
                    f"({prop_count_value} fields)"
                ),
                detail={
                    "prop_count": prop_count_value,
                    "line": entry["line"],
                    "kind": entry.get("kind", "props"),
                },
            )
        )
    return results, prop_count


def _detect_passthrough(
    path: Path, tsx_files: list[str], denominator: list[str]
) -> tuple[list[Issue], int]:
    """Detect passthrough components that forward most props unchanged."""
    results: list[Issue] = []
    passthrough_entries, passthrough_candidates = (
        detect_passthrough_components_result(
            path, source_files=tsx_files, denominator_files=denominator
        )
    )
    for entry in passthrough_entries:
        results.append(
            make_issue(
                "props",
                entry["file"],
                f"passthrough::{entry['component']}",
                tier=entry["tier"],
                confidence=entry["confidence"],
                summary=(
                    f"Passthrough component: {entry['component']} "
                    f"({entry['passthrough']}/{entry['total_props']} props forwarded, "
                    f"{entry['ratio']:.0%})"
                ),
                detail={
                    "passthrough": entry["passthrough"],
                    "total_props": entry["total_props"],
                    "ratio": entry["ratio"],
                    "line": entry["line"],
                    "passthrough_props": entry["passthrough_props"],
                    "direct_props": entry["direct_props"],
                },
            )
        )
    return results, passthrough_candidates


def _detect_satd(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], int]:
    """Detect self-admitted technical debt markers."""
    satd_entries, examined = satd_detector_mod.detect_satd(path, lang.file_finder)
    satd_entries = filter_entries(lang.zone_map, satd_entries, "satd")
    return make_satd_issues(satd_entries, log), examined


def phase_structural(
    path: Path, lang: LangRuntimeContract
) -> tuple[list[Issue], dict[str, int]]:
    structural_results, file_count = _detect_structural_signals(path, lang)
    flat_results, dir_count = _detect_flat_dirs(path, lang)
    source_files = list_typescript_sources(path)
    denominator = denominator_files(lang.zone_map, source_files)
    tsx_files = [filepath for filepath in source_files if filepath.endswith(".tsx")]
    denominator_tsx = [
        filepath for filepath in denominator if filepath.endswith(".tsx")
    ]
    props_results, prop_count = _detect_props_bloat(
        path, lang, source_files, denominator
    )
    passthrough_results, passthrough_candidates = _detect_passthrough(
        path, tsx_files, denominator_tsx
    )
    satd_results, satd_examined = _detect_satd(path, lang)

    results = structural_results + flat_results + props_results + passthrough_results + satd_results
    # The props detector runs two distinct checks: one per props/context/state
    # interface declaration and one per component declaration with enough
    # destructured props to evaluate.  They are disjoint declaration units, so
    # summing the measured candidates counts every check once; neither term
    # depends on whether a finding was produced.
    props_potential = prop_count + passthrough_candidates
    potentials = {
        "structural": adjust_potential(lang.zone_map, file_count),
        "flat_dirs": dir_count,
        "satd": adjust_potential(lang.zone_map, satd_examined),
        "props": props_potential,
    }
    return results, potentials


__all__ = [
    "_detect_flat_dirs",
    "_detect_passthrough",
    "_detect_props_bloat",
    "_detect_satd",
    "_detect_structural_signals",
    "phase_structural",
]
