"""Per-dimension coverage ratios for holistic review imports."""

from __future__ import annotations

from amussis.intelligence.review.dimensions import normalize_dimension_name


def _normalized_expected_map(expected_evidence: object) -> dict[str, object]:
    raw_expected_map = expected_evidence if isinstance(expected_evidence, dict) else {}
    # Key the joined map by normalized dimension (the spelling ratios are
    # stored under), first spelling wins, so a raw coverage key still joins.
    expected_map: dict[str, object] = {}
    for key, value in raw_expected_map.items():
        if isinstance(key, str):
            normalized_key = normalize_dimension_name(key)
            if normalized_key and normalized_key not in expected_map:
                expected_map[normalized_key] = value
    return expected_map


def _string_set(value: object, *, allow_tuple: bool = False) -> set[str]:
    accepted = (list, tuple) if allow_tuple else list
    if not isinstance(value, accepted):
        return set()
    return {item for item in value if isinstance(item, str)}


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _valid_extra(extra: object) -> bool:
    return (
        isinstance(extra, int) and not isinstance(extra, bool) and extra >= 0
    )


def _joined_pair(joined: object) -> tuple[list | tuple, int] | None:
    if not isinstance(joined, tuple) or len(joined) != 2:
        return None
    files, extra = joined
    if not isinstance(files, (list, tuple)) or not _valid_extra(extra):
        return None
    return files, extra


def _ratio_from_joined(entry: dict, joined: object) -> float | None:
    pair = _joined_pair(joined)
    if pair is None:
        return None
    files, extra = pair
    total = len(files) + extra
    if total <= 0:
        return None
    read_set = _string_set(entry.get("files_read"))
    expected_set = _string_set(files, allow_tuple=True)
    denominator = max(total, len(expected_set))
    if denominator:
        return len(read_set & expected_set) / denominator
    return 0.0


def _direct_ratio(entry: dict, total: int) -> float:
    listed = _string_set(entry.get("expected_evidence_files"))
    read_set = _string_set(entry.get("files_read"))
    denominator = max(total, len(listed))
    return len(read_set & listed) / denominator if denominator else 0.0


def _dimension_coverage_ratios(
    coverage: object,
    expected_evidence: object,
) -> dict[str, float]:
    """Per-dimension read/expected ratios from joined coverage, or ``{}``.

    Only dimensions with a *joined* expectation (``files_expected`` is a
    positive int and the frozen evidence list is present) yield a ratio;
    an unknown expectation never fabricates one. The ratio reuses the
    coverage command's denominator rule (never smaller than the listed
    evidence) so the gate and the display agree.
    """
    ratios: dict[str, float] = {}
    coverage_map = coverage if isinstance(coverage, dict) else {}
    expected_map = _normalized_expected_map(expected_evidence)
    for dimension, entry in coverage_map.items():
        if not isinstance(entry, dict):
            continue
        normalized_dimension = normalize_dimension_name(str(dimension))
        total = _positive_int(entry.get("files_expected"))
        if total is not None:
            ratios[normalized_dimension] = _direct_ratio(entry, total)
            continue
        ratio = _ratio_from_joined(entry, expected_map.get(normalized_dimension))
        if ratio is not None:
            ratios[normalized_dimension] = ratio
    return ratios
