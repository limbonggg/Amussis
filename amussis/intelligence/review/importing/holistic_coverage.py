"""Per-dimension coverage ratios for holistic review imports."""

from __future__ import annotations

from amussis.intelligence.review.dimensions import normalize_dimension_name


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
    raw_expected_map = expected_evidence if isinstance(expected_evidence, dict) else {}
    # Key the joined map by normalized dimension (the spelling ratios are
    # stored under), first spelling wins, so a raw coverage key still joins.
    expected_map: dict[str, object] = {}
    for key, value in raw_expected_map.items():
        if isinstance(key, str):
            normalized_key = normalize_dimension_name(key)
            if normalized_key and normalized_key not in expected_map:
                expected_map[normalized_key] = value
    for dimension, entry in coverage_map.items():
        if not isinstance(entry, dict):
            continue
        total = entry.get("files_expected")
        if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
            joined = expected_map.get(normalize_dimension_name(str(dimension)))
            if isinstance(joined, tuple) and len(joined) == 2:
                files, extra = joined
                if (
                    not isinstance(files, (list, tuple))
                    or isinstance(extra, bool)
                    or not isinstance(extra, int)
                    or extra < 0
                ):
                    continue
                total = len(files) + extra
                if total <= 0:
                    continue
                files_read = entry.get("files_read")
                read_set = (
                    {p for p in files_read if isinstance(p, str)}
                    if isinstance(files_read, list)
                    else set()
                )
                expected_set = (
                    {p for p in files if isinstance(p, str)}
                    if isinstance(files, (list, tuple))
                    else set()
                )
                denominator = max(total, len(expected_set))
                ratios[normalize_dimension_name(str(dimension))] = (
                    len(read_set & expected_set) / denominator if denominator else 0.0
                )
                continue
            continue
        evidence = entry.get("expected_evidence_files")
        listed = (
            {p for p in evidence if isinstance(p, str)}
            if isinstance(evidence, list)
            else set()
        )
        files_read = entry.get("files_read")
        read_set = (
            {p for p in files_read if isinstance(p, str)}
            if isinstance(files_read, list)
            else set()
        )
        denominator = max(total, len(listed))
        ratios[normalize_dimension_name(str(dimension))] = (
            len(read_set & listed) / denominator if denominator else 0.0
        )
    return ratios
