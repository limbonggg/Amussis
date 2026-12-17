"""Pattern census and anomaly analysis for TypeScript codebases."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.base.discovery.paths import get_area
from amussis.base.discovery.source import find_ts_and_tsx_files
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.languages.typescript.detectors.contracts import DetectorResult
from .catalog import PATTERN_FAMILIES

logger = logging.getLogger(__name__)

_Census = dict[str, dict[str, set[str]]]
_Evidence = dict[str, dict[str, dict[str, list[dict]]]]


@dataclass(frozen=True)
class _CensusBundle:
    """Scan-wide and scoring-only pattern censuses for one detector run."""

    scan_census: _Census
    scan_evidence: _Evidence
    scoring_census: _Census
    scoring_evidence: _Evidence
    denominator_areas: set[str]


def _build_census_scoped(
    path: Path,
    *,
    source_files: Iterable[str] | None = None,
    denominator_files: Iterable[str] | None = None,
) -> _CensusBundle:
    """Build scan and scoring censuses plus the counted scoring area set."""
    files = list(source_files) if source_files is not None else find_ts_and_tsx_files(path)
    denominator_set = (
        set(denominator_files) if denominator_files is not None else set(files)
    )
    denominator_areas: set[str] = set()
    census: _Census = defaultdict(lambda: defaultdict(set))
    evidence: _Evidence = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    scoring_census: _Census = defaultdict(lambda: defaultdict(set))
    scoring_evidence: _Evidence = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )

    compiled: dict[str, dict[str, re.Pattern]] = {
        family_name: {
            name: re.compile(regex)
            for name, regex in family["patterns"].items()
        }
        for family_name, family in PATTERN_FAMILIES.items()
    }

    for filepath in files:
        try:
            area = get_area(filepath)
            p = Path(filepath) if Path(filepath).is_absolute() else Path(resolve_path(filepath))
            content = p.read_text()
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(logger, f"read TypeScript pattern candidate {filepath}", exc)
            continue

        # Every readable source area belongs to the scan census. The scoring
        # census additionally excludes non-denominator files, so a colocated
        # test file cannot shape the measurement of its production area.
        if area not in census:
            census[area] = defaultdict(set)
        in_denominator = filepath in denominator_set
        if in_denominator:
            denominator_areas.add(area)
            if area not in scoring_census:
                scoring_census[area] = defaultdict(set)

        for family_name, patterns in compiled.items():
            for name, regex in patterns.items():
                match = regex.search(content)
                if not match:
                    continue
                census[area][family_name].add(name)
                line = content[:match.start()].count("\n") + 1
                evidence_item = {"file": rel(filepath), "line": line}
                evidence[area][family_name][name].append(evidence_item)
                if in_denominator:
                    scoring_census[area][family_name].add(name)
                    scoring_evidence[area][family_name][name].append(evidence_item)

    def _plain_census(raw: _Census) -> _Census:
        return {
            area: {family: set(patterns) for family, patterns in families.items()}
            for area, families in raw.items()
        }

    def _plain_evidence(raw: _Evidence) -> _Evidence:
        return {
            area: {
                family: {pat: list(entries) for pat, entries in pats.items()}
                for family, pats in families.items()
            }
            for area, families in raw.items()
        }

    return _CensusBundle(
        scan_census=_plain_census(census),
        scan_evidence=_plain_evidence(evidence),
        scoring_census=_plain_census(scoring_census),
        scoring_evidence=_plain_evidence(scoring_evidence),
        denominator_areas=denominator_areas,
    )


def _build_census(
    path: Path, *, source_files: Iterable[str] | None = None
) -> tuple[dict[str, dict[str, set[str]]], dict[str, dict[str, dict[str, list[dict]]]]]:
    """Build matrix for every readable source area, with file/line evidence.

    This scan-wide census preserves informational findings outside the scoring
    denominator; ``detect_pattern_anomalies_result`` separately uses the
    scoring-only census for population and adoption measurements.
    """
    bundle = _build_census_scoped(path, source_files=source_files)
    return bundle.scan_census, bundle.scan_evidence


def detect_pattern_anomalies_result(
    path: Path,
    *,
    source_files: Iterable[str] | None = None,
    denominator_files: Iterable[str] | None = None,
) -> DetectorResult[dict]:
    """Detect areas with competing pattern fragmentation."""
    bundle = _build_census_scoped(
        path, source_files=source_files, denominator_files=denominator_files
    )
    if not bundle.denominator_areas:
        return DetectorResult(entries=[], population_kind="areas", population_size=0)

    total_areas = len(bundle.denominator_areas)
    if total_areas < 5:
        return DetectorResult(entries=[], population_kind="areas", population_size=total_areas)

    competing_families = {
        name: fam
        for name, fam in PATTERN_FAMILIES.items()
        if fam["type"] == "competing"
    }

    pattern_adoption: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for area in bundle.denominator_areas:
        families = bundle.scoring_census.get(area, {})
        for family_name in competing_families:
            for pattern in families.get(family_name, set()):
                pattern_adoption[family_name][pattern] += 1

    anomalies = []
    for area, scan_families in bundle.scan_census.items():
        in_scoring_population = area in bundle.denominator_areas
        families = (
            bundle.scoring_census.get(area, {})
            if in_scoring_population
            else scan_families
        )
        evidence_source = (
            bundle.scoring_evidence if in_scoring_population else bundle.scan_evidence
        )
        for family_name, family_config in competing_families.items():
            patterns = families.get(family_name, set())
            if not patterns:
                continue

            threshold = family_config["fragmentation_threshold"]
            reasons = []

            if len(patterns) >= threshold:
                sorted_patterns = sorted(patterns)
                reasons.append(
                    f"{len(patterns)} competing {family_name} approaches: "
                    f"{', '.join(sorted_patterns)}. "
                    "Review: can this area standardize on one?"
                )

            for pattern in patterns:
                adoption_count = pattern_adoption[family_name][pattern]
                adoption_rate = adoption_count / total_areas
                if adoption_rate < 0.10:
                    reasons.append(
                        f"Rare approach: {pattern} used here but only in "
                        f"{adoption_count}/{total_areas} areas"
                    )

            if not reasons:
                continue

            confidence = "medium" if len(patterns) >= threshold else "low"
            family_evidence = (
                evidence_source.get(area, {}).get(family_name, {})
                if isinstance(evidence_source, dict)
                else {}
            )
            anomaly = {
                "area": area,
                "family": family_name,
                "patterns_used": sorted(patterns),
                "pattern_count": len(patterns),
                "pattern_evidence": {
                    pattern_name: list(entries)
                    for pattern_name, entries in family_evidence.items()
                    if pattern_name in patterns and isinstance(entries, list)
                },
                "confidence": confidence,
                "review": " | ".join(reasons),
            }
            if not in_scoring_population:
                anomaly["scoring_excluded"] = True
            anomalies.append(anomaly)

    return DetectorResult(
        entries=sorted(anomalies, key=lambda a: (-a["pattern_count"], a["area"], a["family"])),
        population_kind="areas",
        population_size=total_areas,
    )


__all__ = [
    "_build_census",
    "detect_pattern_anomalies_result",
]
