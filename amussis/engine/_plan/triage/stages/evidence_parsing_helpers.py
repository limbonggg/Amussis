"""Parsing helpers kept beside :mod:`evidence_parsing`.

Split out so the evidence-parsing module stays within its size ratchet.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ClusterVerdict:
    """A cluster-level verdict from observe-stage sampling."""

    cluster_name: str
    verdict: str
    sample_count: int = 0
    false_positive_rate: float = 0.0
    recommendation: str = ""


def full_id_ci_index(valid_ids: set[str]) -> dict[str, str]:
    """Map each lowercased full issue ID to its canonical spelling.

    ``_flush_yaml_entry`` lowercases the report's ``- hash:`` token so a
    model's casing cannot break matching, then consulted ``valid_ids``
    case-sensitively. Every issue ID carrying an uppercase path segment --
    the ordinary shape of Python, TypeScript, C++, Kotlin and Java sources,
    and therefore most of any real corpus -- could never validate, so its
    entry was dropped and the issue read as "no verdict given".

    Collision-aware the same way :func:`~amussis.engine._plan.triage.parsing.build_short_id_maps`
    is: a key that would resolve to two distinct IDs is removed for good
    rather than silently overwritten, and the input is sorted so the result
    does not depend on set iteration order.
    """
    index: dict[str, str] = {}
    ambiguous: set[str] = set()
    for valid_id in sorted(valid_ids):
        key = valid_id.lower()
        if key in ambiguous:
            continue
        existing = index.get(key)
        if existing is None:
            index[key] = valid_id
        elif existing != valid_id:
            index.pop(key, None)
            ambiguous.add(key)
    return index


def parse_yaml_files_field(raw: str) -> list[str]:
    """Parse the files_read field — supports [a, b] list or single path."""
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    paths = [p.strip().strip("'\"") for p in raw.split(",")]
    return [p for p in paths if p]


def _flush_cluster_verdict(current: dict) -> ClusterVerdict | None:
    """Convert a collected cluster verdict dict into a ClusterVerdict."""
    cluster_name = current.get("cluster", "")
    if not cluster_name:
        return None
    raw_verdict = current.get("verdict", "")
    if not raw_verdict:
        return None
    return ClusterVerdict(
        cluster_name=cluster_name,
        verdict=raw_verdict.lower().strip(),
        sample_count=current.get("sample_count", 0),
        false_positive_rate=current.get("false_positive_rate", 0.0),
        recommendation=current.get("recommendation", ""),
    )
