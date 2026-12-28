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

from collections.abc import Iterator, Mapping, Set as AbstractSet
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


def _normalize_record(
    record: Mapping[str, object],
    *,
    unit: str,
    scope: str,
    scan: str | None,
) -> dict[str, object]:
    number = coerce_number(record.get("value"))
    readable = number is not None and number >= 0
    normalized_value = int(number) if number is not None and number >= 0 else 0
    return {
        "value": normalized_value,
        "unit": str(record.get("unit") or unit),
        "scope": str(record.get("scope") or scope),
        "scan": record.get("scan") if isinstance(record.get("scan"), str) else scan,
        "complete": record.get("complete") is True and readable,
        "scoped": _normalize_scoped(record.get("scoped")),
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
        return _normalize_record(
            cast(Mapping[str, object], value), unit=unit, scope=scope, scan=scan
        )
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


def _is_incomplete_potential(value: object) -> bool:
    """Whether *value* is a readable headline that is not complete evidence."""
    return (
        _is_potential_record(value)
        and not is_complete_potential(value)
        and _potential_number(value) is not None
    )


def incomplete_only_detector_scopes(
    potentials: Mapping[str, object],
) -> dict[str, list[str]]:
    """Detectors measured only by incomplete headlines, with their scopes.

    A detector qualifies when it has at least one readable entry and every
    readable entry (across languages, flat or nested) is an incomplete
    two-slot record. A plain int or numeric string is a legacy readable
    measurement rather than a record, so it disqualifies the detector, as
    does a complete record in any language. Scoring-excluded
    pseudo-detectors never qualify: they are not headline evidence either
    way. Scopes are the distinct recorded headline scopes, sorted.
    """
    scopes_by_detector: dict[str, set[str]] = {}
    disqualified: set[str] = set()
    for detector, index in _potential_entries(potentials):
        if is_scoring_excluded_detector(detector):
            continue
        if _potential_number(index) is None:
            continue
        if _is_incomplete_potential(index):
            if detector in disqualified:
                continue
            record = normalize_potential_record(index)
            scopes = scopes_by_detector.setdefault(detector, set())
            scopes.add(str(record["scope"]))
        else:
            disqualified.add(detector)
            scopes_by_detector.pop(detector, None)
    return {
        detector: sorted(scopes)
        for detector, scopes in sorted(scopes_by_detector.items())
        if detector not in disqualified
    }


def only_incomplete_potentials(potentials: Mapping[str, object]) -> bool:
    """Whether every readable non-excluded potential is an incomplete record.

    ``True`` only when at least one such potential exists: a state with no
    potentials at all has measured nothing, which is a different fact from
    "measured only incompletely", and callers abstain on the former through
    their own empty-paths.
    """
    incomplete = incomplete_only_detector_scopes(potentials)
    if not incomplete:
        return False
    for detector, index in _potential_entries(potentials):
        if is_scoring_excluded_detector(detector):
            continue
        if _potential_number(index) is None:
            continue
        if detector not in incomplete:
            return False
    return True


def incomplete_entry_scopes(
    potentials: Mapping[str, object],
) -> dict[str, list[str]]:
    """Scopes of every incomplete headline entry, per detector.

    Unlike :func:`incomplete_only_detector_scopes`, a complete entry in
    another language does not disqualify the detector: this names the
    incomplete share of a mixed measurement, which is what a degraded
    marking must see through. Scoring-excluded pseudo-detectors are
    skipped, as in every other evidence read here.
    """
    scopes_by_detector: dict[str, set[str]] = {}
    for detector, index in _potential_entries(potentials):
        if is_scoring_excluded_detector(detector):
            continue
        if not _is_incomplete_potential(index):
            continue
        scopes = scopes_by_detector.setdefault(detector, set())
        scopes.add(str(normalize_potential_record(index)["scope"]))
    return {
        detector: sorted(scopes)
        for detector, scopes in sorted(scopes_by_detector.items())
    }


def scorable_potentials(
    potentials: Mapping[str, object],
    *,
    detectors_with_findings: AbstractSet[str],
) -> dict[str, dict[str, object]]:
    """Per-language potentials with clean incomplete entries removed.

    An incomplete record contributes its headline only while its detector
    carries counted findings (the caller names those detectors); a clean
    incomplete entry abstains whatever language it sits in, so a complete
    record in one language can neither be inflated by nor bless an
    incomplete sibling in another. Complete records, plain legacy values
    and unreadable entries pass through untouched — the merge decides
    what a readable number is. The result is grouped per language, the
    shape ``merge_potentials`` sums.
    """
    grouped: dict[str, dict[str, object]] = {}
    for lang, entries in _index_by_language(potentials).items():
        kept: dict[str, object] = {}
        for detector, index in entries.items():
            if _is_incomplete_potential(index) and detector not in detectors_with_findings:
                continue
            kept[str(detector)] = index
        grouped[str(lang)] = kept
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


def _declared_map(declared_by_lang: Mapping[str, object] | None) -> dict[str, object]:
    if declared_by_lang is None:
        return {}
    return {str(lang): value for lang, value in coerce_mapping(declared_by_lang).items()}


def _score_records(entries: Mapping[str, object]) -> dict[str, dict[str, object]]:
    return {d: normalize_potential_record(entries[d]) for d in sorted(entries)}


def _measure_language(
    entries: Mapping[str, object],
    records: Mapping[str, dict[str, object]],
    incomplete: set[str],
) -> tuple[list[str], int]:
    measured: list[str] = []
    lang_measured = 0
    for detector in sorted(entries):
        if is_scoring_excluded_detector(detector):
            continue
        if not is_complete_potential(entries[detector]):
            incomplete.add(detector)
            continue
        lang_measured += int(cast(int, records[detector]["value"]))
        measured.append(detector)
    return measured, lang_measured


def _declared_detectors(declared_raw: object) -> list[str] | None:
    if not isinstance(declared_raw, (list, tuple, set, frozenset)):
        return None
    return sorted(
        {
            str(d)
            for d in declared_raw
            if isinstance(d, str) and d and not is_scoring_excluded_detector(d)
        }
    )


def _coverage_totals(
    declared: list[str] | None, measured: list[str]
) -> tuple[float | None, int, int]:
    if not declared:
        return None, 0, 0
    measured_set = set(measured)
    hits = sum(1 for d in declared if d in measured_set)
    return hits / len(declared), len(declared), hits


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
    declared_map = _declared_map(declared_by_lang)
    by_language: dict[str, object] = {}
    measured_total = 0
    incomplete: set[str] = set()
    measured_all: set[str] = set()
    declared_total = 0
    declared_measured = 0
    for lang in sorted(set(grouped) | set(declared_map)):
        entries = grouped.get(lang, {})
        # Only a complete stored record is evidence; normalization encodes the flag.
        records = _score_records(entries)
        measured, lang_measured = _measure_language(entries, records, incomplete)
        measured_all.update(measured)
        declared = _declared_detectors(declared_map.get(lang))
        coverage, declared_count, declared_hits = _coverage_totals(declared, measured)
        measured_total += lang_measured
        declared_total += declared_count
        declared_measured += declared_hits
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


def incomplete_scope_qualification(
    potentials: Mapping[str, object],
) -> str | None:
    """Visible scope note for a state measured only by incomplete headlines.

    Names the recorded scopes when they are paths, so a narrowed scan says
    what it actually measured; an unconfirmed/project scope or an unknown
    one only proves the measurement was incomplete, and the note says
    exactly that and no more.
    """
    if not only_incomplete_potentials(potentials):
        return None
    scopes = sorted(
        {
            scope
            for detector_scopes in incomplete_only_detector_scopes(
                potentials
            ).values()
            for scope in detector_scopes
            if scope and scope != "unknown"
        }
    )
    named = [scope for scope in scopes if scope != "project"]
    if named:
        joined = ", ".join(named)
        return (
            f"only a scoped scan of {joined} has been measured — "
            "no complete project scan yet"
        )
    return "no complete project measurement yet (incomplete potentials only)"


__all__ = [
    "build_score_evidence",
    "complete_detector_ids",
    "incomplete_entry_scopes",
    "incomplete_only_detector_scopes",
    "incomplete_scope_qualification",
    "is_complete_potential",
    "normalize_potential_record",
    "only_incomplete_potentials",
    "potential_value",
    "scorable_potentials",
    "updated_potential_record",
]
