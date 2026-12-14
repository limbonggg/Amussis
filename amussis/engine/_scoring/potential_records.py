"""Two-slot potential records: headline values, completion, and evidence.

Persisted ``potentials[lang][detector]`` indexes are two-slot records
(schema v6): a headline ``value`` that counts as measured evidence only
when ``complete`` (a full confirmed scan over project scope), plus the
last ineligible ``scoped`` measurement. Legacy integer indexes wrap as
incomplete headlines. This module is the one reader/writer for that
shape; :mod:`detection` re-exports the public names and owns the
per-detector pass-rate arithmetic.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import cast

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.engine._scoring.policy.core import detector_policy
from amussis.engine.contracts.issues import is_scoring_excluded_detector


def _is_potential_record(value: object) -> bool:
    """Whether *value* is a two-slot potential record (has a ``value`` slot)."""
    return isinstance(value, Mapping) and "value" in value


def _potential_number(value: object) -> float | None:
    """Headline number of one persisted index, or ``None`` when unreadable.

    A record contributes its headline ``value`` — never its ``scoped``
    evidence — so a partial/unconfirmed write cannot move the public map.
    """
    if _is_potential_record(value):
        return coerce_number(cast(Mapping[str, object], value).get("value"))
    return coerce_number(value)


def potential_value(value: object) -> int:
    """Headline value of one potential index as a non-negative int.

    Plain ints, numeric strings and records are all readable; anything else
    (``null``, a container without a numeric ``value``, a boolean) reads as
    absent (``0``) rather than raising on persisted input.
    """
    number = _potential_number(value)
    if number is None or number < 0:
        return 0
    return int(number)


def is_complete_potential(value: object) -> bool:
    """Whether *value* is a complete headline measurement.

    Only a two-slot record whose ``complete`` flag is exactly ``True`` and
    whose headline value is readable counts. Legacy ints and incomplete
    records (scoped-only evidence) are present but never eligible evidence.
    """
    if not _is_potential_record(value):
        return False
    record = cast(Mapping[str, object], value)
    if record.get("complete") is not True:
        return False
    number = coerce_number(record.get("value"))
    return number is not None and number >= 0


def _normalize_scoped(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    return {
        "value": potential_value(value.get("value")),
        "unit": str(value.get("unit") or "unknown"),
        "scope": str(value.get("scope") or "unknown"),
        "scan": value.get("scan") if isinstance(value.get("scan"), str) else None,
    }


def normalize_potential_record(
    value: object,
    *,
    unit: str = "unknown",
    scope: str = "unknown",
    scan: str | None = None,
    complete: bool = False,
) -> dict[str, object]:
    """Coerce one persisted index to the canonical two-slot record.

    Records copy their ``scoped`` evidence (never alias the caller's dict);
    legacy ints wrap as incomplete headlines with unknown provenance, so a
    pre-record measurement keeps its value for sample computations without
    becoming eligible evidence.
    """
    if _is_potential_record(value):
        record = cast(Mapping[str, object], value)
        number = coerce_number(record.get("value"))
        headline = int(number) if number is not None and number >= 0 else 0
        return {
            "value": headline,
            "unit": str(record.get("unit") or unit),
            "scope": str(record.get("scope") or scope),
            "scan": record.get("scan") if isinstance(record.get("scan"), str) else scan,
            "complete": record.get("complete") is True and number is not None and number >= 0,
            "scoped": _normalize_scoped(record.get("scoped")),
        }
    return {
        "value": potential_value(value),
        "unit": unit,
        "scope": scope,
        "scan": scan,
        "complete": complete and coerce_number(value) is not None,
        "scoped": None,
    }


def _potential_entries(
    potentials: Mapping[str, object],
) -> Iterator[tuple[str, object]]:
    """Yield ``(detector, index)`` from a nested or flat potential map.

    Nested maps key languages first; flat maps key detectors directly (the
    shape pure helpers and attribution snapshots hand around). A top-level
    record is a flat entry, not a language.
    """
    for key, value in coerce_mapping(potentials).items():
        if _is_potential_record(value) or coerce_number(value) is not None:
            yield str(key), value
        elif isinstance(value, Mapping):
            for detector, count in value.items():
                yield str(detector), count


def _index_by_language(
    potentials: Mapping[str, object],
) -> dict[str, dict[str, object]]:
    """Group a nested (or flat) potential map per language, records kept."""
    grouped: dict[str, dict[str, object]] = {}
    for key, value in coerce_mapping(potentials).items():
        if _is_potential_record(value) or coerce_number(value) is not None:
            grouped.setdefault("project", {})[str(key)] = value
        elif isinstance(value, Mapping):
            grouped[str(key)] = dict(value)
    return grouped


def complete_detector_ids(potentials: Mapping[str, object]) -> set[str]:
    """Mechanical detectors carrying a complete headline in *potentials*.

    Scoring-excluded pseudo-detectors (``review``, ``stale_wontfix`` …)
    never count as measured evidence even when a complete record exists.
    """
    return {
        detector
        for detector, index in _potential_entries(potentials)
        if is_complete_potential(index)
        and not is_scoring_excluded_detector(detector)
    }


def build_score_evidence(
    potentials: Mapping[str, object],
    declared_by_lang: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Truthful measured volume/coverage read directly from ``potentials``.

    ``measured_checks`` (M) sums complete headline values only — a legacy
    int, an incomplete record and scoped evidence contribute nothing, and
    pooled units across detectors are summed as recorded without claiming
    they are physically commensurable. Scoring-excluded pseudo-detectors
    never contribute: even a complete ``review``/``stale_wontfix`` record
    is inspection payload in ``records``, not mechanical evidence, and a
    declared pseudo-detector is not coverage either. Coverage (K) per
    language is the share of declared mechanical detectors holding a
    complete headline (a measured zero counts); with no declared set it
    is ``None``, never a fabricated full coverage. Detector provenance
    (unit/scope/scan of the headline) rides along per language.
    """
    grouped = _index_by_language(potentials)
    declared_map = (
        {str(lang): value for lang, value in coerce_mapping(declared_by_lang).items()}
        if declared_by_lang is not None
        else {}
    )
    by_language: dict[str, object] = {}
    measured_total = 0
    incomplete: set[str] = set()
    measured_all: set[str] = set()
    declared_total = 0
    declared_measured = 0
    for lang in sorted(set(grouped) | set(declared_map)):
        entries = grouped.get(lang, {})
        records: dict[str, object] = {}
        measured: list[str] = []
        lang_measured = 0
        for detector in sorted(entries):
            record = normalize_potential_record(entries[detector])
            # Only a genuinely complete stored record is evidence; the
            # normalized copy above already encodes that in its flag.
            records[detector] = {
                "value": record["value"],
                "unit": record["unit"],
                "scope": record["scope"],
                "scan": record["scan"],
                "complete": record["complete"],
                "scoped": record["scoped"],
            }
            if is_scoring_excluded_detector(detector):
                continue
            if is_complete_potential(entries[detector]):
                lang_measured += int(cast(int, record["value"]))
                measured.append(detector)
                measured_all.add(detector)
            else:
                incomplete.add(detector)
        declared_raw = declared_map.get(lang)
        declared = (
            sorted(
                {
                    str(d)
                    for d in declared_raw
                    if isinstance(d, str)
                    and d
                    and not is_scoring_excluded_detector(d)
                }
            )
            if isinstance(declared_raw, (list, tuple, set, frozenset))
            else None
        )
        measured_total += lang_measured
        coverage: float | None = None
        if declared:
            hits = sum(1 for d in declared if d in measured)
            declared_total += len(declared)
            declared_measured += hits
            coverage = hits / len(declared)
        by_language[lang] = {
            "measured_checks": lang_measured,
            "records": records,
            "measured_detectors": measured,
            "declared_detectors": declared,
            "coverage": coverage,
        }
    return {
        "measured_checks": measured_total,
        "coverage": (declared_measured / declared_total) if declared_total else None,
        "measured_detectors": sorted(measured_all),
        "incomplete_detectors": sorted(incomplete),
        "by_language": by_language,
    }


def _potential_unit(detector: str) -> str:
    """The denominator unit a detector publishes its potential in."""
    policy = detector_policy(detector)
    if policy.use_loc_weight:
        return "loc_weight"
    return "file" if policy.file_based else "check"


def updated_potential_record(
    previous: object,
    raw_value: object,
    *,
    detector: str,
    eligible: bool,
    scope: str,
    scan: str | None,
) -> dict[str, object]:
    """Write one detector's two-slot record for a fresh measurement.

    An eligible write (full confirmed scan over project scope) replaces the
    headline as a complete record. Any other write — narrowed scope or an
    unconfirmed/unexecuted detector — lands in ``scoped`` only: a complete
    headline is never replaced by ineligible evidence, and detectors the
    scan did not report touch no record at all (callers simply do not call
    this for them). Whole records are built fresh; the previous ``scoped``
    mapping is copied by normalization, never mutated in place.
    """
    unit = _potential_unit(detector)
    new_value = potential_value(raw_value)
    scoped_new: dict[str, object] = {
        "value": new_value,
        "unit": unit,
        "scope": scope,
        "scan": scan,
    }
    previous_record = (
        normalize_potential_record(previous) if previous is not None else None
    )
    if eligible:
        return {
            "value": new_value,
            "unit": unit,
            "scope": "project",
            "scan": scan,
            "complete": True,
            "scoped": previous_record["scoped"] if previous_record else None,
        }
    headline: dict[str, object] = (
        previous_record
        if previous_record is not None
        else {
            "value": new_value,
            "unit": unit,
            "scope": scope,
            "scan": scan,
            "complete": False,
            "scoped": None,
        }
    )
    return {**headline, "scoped": scoped_new}


__all__ = [
    "build_score_evidence",
    "complete_detector_ids",
    "is_complete_potential",
    "normalize_potential_record",
    "potential_value",
    "updated_potential_record",
]
