"""SARIF 2.1.0 document builder for open work items.

Pure mapping from persisted work items to a SARIF ``runs[0]`` document:
no I/O, no state loading, no printing. The command handler owns the
filesystem and stream discipline; this module owns the wire shape so the
mapping is unit-testable without a project fixture.

Mapping decisions (packet-fixed where noted):

* One result per *open* issue. Suppressed and non-open records are
  omitted by default; this builder does not filter -- the handler hands
  it the open subset -- but :func:`is_exportable` encodes the predicate
  in one place.
* ``ruleId`` is the detector name. Rules are catalogued for every
  detector that appears in the results, with a synthesized fallback rule
  for a detector missing from the live registry (persisted state can
  name a detector this build no longer registers; a result must never
  reference a rule the document does not declare, and must never be
  dropped for a catalog gap).
* ``level`` follows the issue tier (``Tier`` enum: 1 auto-fix, 2 quick
  fix, 3 judgment, 4 major refactor) read as severity, most severe
  first: tier 4/3 -> ``error``, tier 2 -> ``warning``, tier 1 or
  anything unreadable -> ``note``. The packet named the levels
  critical/high/medium/low; the persisted field on this codebase is the
  integer tier, so the cut points land on the tiers that exist.
* ``region.startLine`` comes from ``detail.line`` (falling back to the
  first ``detail.lines`` entry) through
  :func:`amussis.base.coercions.coerce_line_numbers`, the same reader
  the terminal surfaces use. No valid line -> no ``region`` key at all:
  a file-level location is valid SARIF.
* ``properties`` carries the Amussis record fields a SARIF consumer
  cannot recover from the result itself: status, dimension (via
  ``get_dimension_for_detector``), confidence, tier, zone, provenance
  (``origin``), and the issue id. Absent dimension/zone are omitted
  rather than emitted empty -- detectors the scoring policy excludes
  have no dimension, and a fabricated ``null`` reads as data.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from amussis.base.coercions import coerce_line_numbers, coerce_mapping
from amussis.base.enums import Status, canonical_issue_status
from amussis.base.registry import DETECTORS
from amussis.state_scoring import get_dimension_for_detector

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
TOOL_NAME = "Amussis"
TOOL_INFORMATION_URI = "https://github.com/limbonggg/Amussis"

_LEVEL_BY_TIER: dict[int, str] = {4: "error", 3: "error", 2: "warning", 1: "note"}


def is_exportable(issue: Mapping[str, Any]) -> bool:
    """Whether *issue* belongs in the SARIF document.

    Open and not suppressed. Suppressed-while-open records stay out just
    like resolved ones: SARIF consumers treat every result as an active
    alert, and a suppression the operator recorded must not resurface as
    a fresh code-scanning alert.
    """
    if canonical_issue_status(issue.get("status")) != Status.OPEN:
        return False
    return issue.get("suppressed") is not True


def level_for_tier(tier: object) -> str:
    """SARIF ``level`` for a persisted issue tier (unreadable -> ``note``)."""
    if isinstance(tier, bool) or not isinstance(tier, int):
        return "note"
    return _LEVEL_BY_TIER.get(tier, "note")


def _start_line(detail: Mapping[str, Any]) -> int | None:
    """First valid persisted line in *detail*, or ``None`` when absent."""
    lines = coerce_line_numbers(detail.get("line"))
    if not lines:
        lines = coerce_line_numbers(detail.get("lines"))
    return lines[0] if lines else None


def _rule_for_detector(detector: str) -> dict[str, Any]:
    """SARIF rule object for one detector id.

    Catalogued from the live registry when present; synthesized from the
    id alone otherwise so a persisted-but-unregistered detector still
    yields a self-consistent document.
    """
    meta = DETECTORS.get(detector)
    if meta is None:
        return {
            "id": detector,
            "shortDescription": {"text": detector},
            "fullDescription": {"text": detector},
        }
    return {
        "id": detector,
        "name": detector,
        "shortDescription": {"text": meta.display},
        "fullDescription": {"text": meta.guidance},
        "help": {"text": meta.guidance},
    }


def _result_for_issue(issue: Mapping[str, Any]) -> dict[str, Any]:
    """One SARIF result object for one exportable work item."""
    detector = str(issue.get("detector") or "")
    detail = coerce_mapping(issue.get("detail"))
    file_value = str(issue.get("file") or "")
    # Persisted paths are project-relative with OS separators possible on
    # Windows; SARIF artifact URIs are posix relative URIs.
    uri = file_value.replace("\\", "/")
    physical_location: dict[str, Any] = {"artifactLocation": {"uri": uri}}
    start_line = _start_line(detail)
    if start_line is not None:
        physical_location["region"] = {"startLine": start_line}

    properties: dict[str, Any] = {
        "id": str(issue.get("id") or ""),
        "status": str(issue.get("status") or Status.OPEN.value),
        "confidence": str(issue.get("confidence") or ""),
        "tier": issue.get("tier"),
        "provenance": str(issue.get("origin") or ""),
    }
    dimension = get_dimension_for_detector(detector)
    if dimension is not None:
        properties["dimension"] = dimension.name
    zone = issue.get("zone")
    if zone:
        properties["zone"] = str(zone)

    return {
        "ruleId": detector,
        "level": level_for_tier(issue.get("tier")),
        "message": {"text": str(issue.get("summary") or "")},
        "locations": [{"physicalLocation": physical_location}],
        "properties": properties,
    }


def build_sarif_document(
    issues: Sequence[Mapping[str, Any]],
    *,
    tool_version: str,
) -> dict[str, Any]:
    """Build the SARIF 2.1.0 document for *issues* (already open-filtered).

    Results and rules are sorted by detector/id so two runs over the
    same state are byte-identical; the caller serializes with
    ``sort_keys=False`` but a stable list order is what makes the
    document deterministic regardless of state iteration order.
    """
    ordered = sorted(
        issues,
        key=lambda item: (
            str(item.get("detector") or ""),
            str(item.get("file") or ""),
            str(item.get("id") or ""),
        ),
    )
    detector_ids = sorted({str(item.get("detector") or "") for item in ordered})
    rules = [_rule_for_detector(detector) for detector in detector_ids if detector]
    results = [_result_for_issue(item) for item in ordered]
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "version": tool_version,
                        "informationUri": TOOL_INFORMATION_URI,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


__all__ = [
    "SARIF_SCHEMA",
    "SARIF_VERSION",
    "TOOL_INFORMATION_URI",
    "TOOL_NAME",
    "build_sarif_document",
    "is_exportable",
    "level_for_tier",
]
