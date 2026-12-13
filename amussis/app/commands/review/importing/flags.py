"""Flag/config validation helpers for review import flows."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.base.config import ConfigView
from amussis.state_io import StateModel
from amussis.engine.contracts.state_reads import scan_count_total
from amussis.state_io import utc_now
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
)

from amussis.intelligence.review.importing.parse import ImportParseOptions


@dataclass(frozen=True)
class ReviewImportConfig:
    """Configuration bundle for review import/validate flows.

    ``attested_external`` is typed by the operator: an attested external
    import pairs ``--attested-external`` with ``--attest`` and valid blind
    packet provenance.
    ``operator_attested`` pairs ``--operator-attested`` with ``--attest``
    alone — the retroactive recovery path for unsigned batches.
    """

    config: ConfigView | None = None
    allow_partial: bool = False
    trusted_assessment_source: bool = False
    trusted_assessment_label: str | None = None
    attested_external: bool = False
    operator_attested: bool = False
    manual_override: bool = False
    manual_attest: str | None = None
    # RV-P0-3/D-E: opt-in fixed disposition for unreported findings in
    # covered dimensions (default quarantines instead).
    resolve_missing: bool = False


def build_import_load_config(
    *,
    lang_name: str | None,
    import_config: ReviewImportConfig,
    override_enabled: bool,
    override_attest: str | None,
    drift_state: object = None,
    drift_packet: object = None,
    drift_project_root: object = None,
) -> ImportParseOptions:
    return ImportParseOptions(
        lang_name=lang_name,
        allow_partial=import_config.allow_partial,
        trusted_assessment_source=import_config.trusted_assessment_source,
        trusted_assessment_label=import_config.trusted_assessment_label,
        attested_external=import_config.attested_external,
        operator_attested=import_config.operator_attested,
        manual_override=override_enabled,
        manual_attest=override_attest,
        drift_state=drift_state,
        drift_packet=drift_packet,
        drift_project_root=drift_project_root,  # type: ignore[arg-type]
    )


def imported_assessment_keys(issues_data: NormalizedReviewImportPayload) -> set[str]:
    """Return normalized assessment dimension keys from payload."""
    raw_assessments = issues_data["assessments"]
    keys: set[str] = set()
    for raw_key in raw_assessments:
        normalized = normalize_dimension_name(str(raw_key))
        if normalized:
            keys.add(normalized)
    return keys


# RV-P0-4: provisional manual-override scores expire at scan_count+2, not
# +1. The documented happy path is ``--import --scan-after-import``: the
# follow-up scan spawned by the importing command itself is scan N+1 and
# must NOT expire the just-stamped scores before the operator reads them;
# the next independent scan (N+2) does. The scan-side expiry compares
# ``expires_at <= scan_count+1``, so +2 survives exactly the follow-up
# scan and dies at the following one.
PROVISIONAL_EXPIRY_OFFSET = 2


def mark_manual_override_assessments_provisional(
    state: StateModel,
    *,
    assessment_keys: set[str],
) -> int:
    """Mark imported manual override assessments provisional until scan+2."""
    if not assessment_keys:
        return 0
    store: object = state["subjective_assessments"]
    if not isinstance(store, dict):
        return 0

    now = utc_now()
    expires_scan = (scan_count_total(state) or 0) + PROVISIONAL_EXPIRY_OFFSET
    marked = 0
    for key in sorted(assessment_keys):
        payload = store.get(key)
        if not isinstance(payload, dict):
            continue
        payload["source"] = "manual_override"
        payload["assessed_at"] = now
        payload["provisional_override"] = True
        payload["provisional_until_scan"] = expires_scan
        payload.pop("placeholder", None)
        marked += 1
    return marked


def clear_provisional_override_flags(
    state: StateModel,
    *,
    assessment_keys: set[str],
) -> int:
    """Clear provisional override flags when trusted assessments replace them."""
    if not assessment_keys:
        return 0
    store: object = state["subjective_assessments"]
    if not isinstance(store, dict):
        return 0

    cleared = 0
    for key in sorted(assessment_keys):
        payload = store.get(key)
        if not isinstance(payload, dict):
            continue
        if payload.pop("provisional_override", None) is not None:
            cleared += 1
        payload.pop("provisional_until_scan", None)
        if payload.get("source") == "manual_override":
            payload["source"] = "holistic"
    return cleared


__all__ = [
    "PROVISIONAL_EXPIRY_OFFSET",
    "ReviewImportConfig",
    "build_import_load_config",
    "clear_provisional_override_flags",
    "imported_assessment_keys",
    "mark_manual_override_assessments_provisional",
]
