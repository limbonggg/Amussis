"""State schema implementation (persistence-internal).

Defaults, repair, validation, and the version ladder. The document
shapes live in the contracts read port
(:mod:`amussis.engine.contracts.state_types`) and the shared read
helpers in :mod:`amussis.engine.contracts.state_reads`; both are
re-exported here for this package's own callers. Outside `_state`,
consume the ports (or the `engine.state_api` umbrella), never this
module directly.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from amussis.engine.contracts.issues import utc_now
from amussis.base.coercions import rename_key
from amussis.base.discovery.paths import get_project_root
from amussis.base.enums import issue_status_tokens
from amussis.base.repair import RepairReport, discarded_shape
from amussis.engine.contracts.issues import (
    WORK_ITEM_KINDS,
    WORK_ITEM_ORIGINS,
)
from amussis.engine._state.versioning import declared_or_legacy_version
from amussis.engine._state.id_migration import (
    migrate_v3_to_v4,
    migrate_v4_to_v5, migrate_v5_to_v6,
    normalize_v5_scan_metadata,
    reconcile_security_ids,
    validate_lang_scan_entries,
)
from amussis.engine._state.schema_plan import empty_plan_seed, migrate_v6_to_v7
from amussis.engine._state.schema_scores import (
    json_default,
)
from amussis.engine._state.schema_repair import (
    _as_non_negative_int as _as_non_negative_int,
    _normalize_codebase_metrics,
    _normalize_ignore_integrity,
    _normalize_work_items,
    _repair_declared_containers,
    _repair_optional_collections,
)
from amussis.engine.contracts.state_reads import (
    _coerce_scan_source, carry_measurement_metadata, preserve_integrity_target,
    scan_inventory_available,
    scan_metadata,
    scan_metrics_available,
    scan_reconstructed_issue_count,
    scan_source,
    work_items_of,
)
from amussis.engine.contracts.state_types import (
    AssessmentImportAuditEntry,
    AttestationLogEntry,
    ConcernDismissal,
    DimensionScore,
    IgnoreIntegrityModel,
    Issue,
    WorkItem,
    LangCapability,
    ReviewCacheModel,
    SCAN_METADATA_RESERVED_KEYS, ScanMetadataModel,
    ScanDiff,
    ScanHistoryEntry,
    ScoreConfidenceDetector,
    ScoreConfidenceModel,
    StateModel,
    StatePayload,
    StateStats,
    SubjectiveAssessment,
    SubjectiveAssessmentJudgment,
    SubjectiveIntegrity,
    TierStats,
)

__all__ = [
    "ConcernDismissal",
    "AssessmentImportAuditEntry",
    "AttestationLogEntry",
    "Issue",
    "WorkItem",
    "TierStats",
    "StateStats",
    "DimensionScore",
    "ScoreConfidenceDetector",
    "ScoreConfidenceModel",
    "ScanHistoryEntry",
    "SubjectiveAssessment",
    "SubjectiveAssessmentJudgment",
    "SubjectiveIntegrity",
    "LangCapability",
    "ReviewCacheModel",
    "IgnoreIntegrityModel",
    "ScanMetadataModel",
    "StateModel",
    "ScanDiff",
    "get_state_dir",
    "get_state_file",
    "CURRENT_VERSION",
    "utc_now",
    "empty_state",
    "ensure_state_defaults",
    "scan_source",
    "scan_metadata",
    "scan_inventory_available",
    "scan_metrics_available",
    "scan_reconstructed_issue_count",
    "validate_state_invariants",
    "validate_work_item",
    "repair_state_document",
    "normalize_and_repair",
    "RepairReport",
    "MigrationReport",
    "StateMigration",
    "STATE_MIGRATIONS",
    "migrate_state_version",
    "work_items_of",
    "json_default",
    "migrate_state_keys",
    "preserve_integrity_target",
]

_ALLOWED_ISSUE_STATUSES: set[str] = {
    *issue_status_tokens(),
}
_SCAN_METADATA_SOURCES = {"empty", "scan", "plan_reconstruction"}


def get_state_dir() -> Path:
    """Return the active state directory for the current runtime context."""
    return get_project_root() / ".amussis"

def get_state_file() -> Path:
    """Return the default state file for the current runtime context."""
    return get_state_dir() / "state.json"
CURRENT_VERSION = 7


def empty_state() -> StateModel:
    """Return a new empty state payload."""
    work_items: dict[str, WorkItem] = {}
    return {
        "version": CURRENT_VERSION,
        "created": utc_now(),
        "overall_score": 0,
        "objective_score": 0,
        "strict_score": 0,
        "verified_strict_score": 0,
        "stats": {},
        "work_items": work_items,
        "issues": work_items,
        "scan_coverage": {},
        "score_confidence": {},
        "scoring_integrity": {},
        "scan_metadata": {"source": "empty"},
        "subjective_integrity": {},
        "subjective_assessments": {},
        "plan": empty_plan_seed(),
    }


@dataclass(frozen=True)
class MigrationReport:
    """Result of running the state version ladder."""

    start: int
    final: int
    applied: list[str] = field(default_factory=list)


def _coerce_version(state: StateModel | dict[str, Any]) -> int:
    """Read the state version as the persistence gate does; unversioned is v1."""
    return declared_or_legacy_version(state)


@dataclass(frozen=True)
class StateMigration:
    """One ordered, idempotent step of the state version ladder."""

    from_version: int
    to_version: int
    apply: Callable[[dict[str, Any]], None]


def _rename_dimension_score_keys(container: object) -> None:
    if not isinstance(container, dict):
        return
    for ds in container.values():
        if isinstance(ds, dict):
            rename_key(ds, "issues", "failing")


def _rename_scan_history_keys(history: object) -> None:
    if not isinstance(history, list):
        return
    for entry in history:
        if not isinstance(entry, dict):
            continue
        rename_key(entry, "raw_findings", "raw_issues")
        _rename_dimension_score_keys(entry.get("dimension_scores"))


def migrate_state_keys(state: StateModel | dict[str, Any]) -> None:
    """Migrate legacy key names in-place.

    - ``"findings"`` → ``"work_items"``
    - legacy ``"issues"`` → ``"work_items"``
    - ``dimension_scores[dim]["issues"]`` → ``"failing"``
    """
    state_dict = cast(dict[str, Any], state)
    rename_key(state_dict, "findings", "work_items", promote_falsy=True)
    rename_key(state_dict, "issues", "work_items", promote_falsy=True)
    _rename_dimension_score_keys(state_dict.get("dimension_scores"))
    _rename_scan_history_keys(state_dict.get("scan_history"))

STATE_MIGRATIONS: tuple[StateMigration, ...] = (
    StateMigration(0, 3, migrate_state_keys),
    StateMigration(1, 3, migrate_state_keys),
    StateMigration(2, 3, migrate_state_keys),
    StateMigration(3, 4, migrate_v3_to_v4),
    StateMigration(4, 5, migrate_v4_to_v5),
    StateMigration(5, 6, migrate_v5_to_v6),
    StateMigration(6, CURRENT_VERSION, migrate_v6_to_v7),
)

def migrate_state_version(state: StateModel | dict[str, Any]) -> MigrationReport:
    """Advance ``state["version"]`` through the ladder, stamping after each step.

    Nothing else may advance the version: relabeling a payload below
    ``CURRENT_VERSION`` before any migration ran made the number false — a
    v1 file stamped v3 kept v1's shape, so the next migration could not
    tell them apart.
    """
    start = _coerce_version(state)
    applied: list[str] = []
    for step in STATE_MIGRATIONS:
        if _coerce_version(state) != step.from_version:
            continue
        step.apply(cast(dict[str, Any], state))
        state["version"] = step.to_version
        applied.append(f"v{step.from_version}->v{step.to_version}")
    final = _coerce_version(state)
    if final < CURRENT_VERSION:
        raise ValueError(f"no state migration path from v{final} to v{CURRENT_VERSION}")
    return MigrationReport(start=start, final=final, applied=applied)


def _normalize_scan_metadata(state: StateModel | dict[str, Any]) -> None:
    normalize_v5_scan_metadata(cast(dict[str, Any], state))
    raw_metadata = state.get("scan_metadata")
    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}

    source = _coerce_scan_source(state, metadata)
    normalized: ScanMetadataModel = {"source": source}
    carry_measurement_metadata(normalized, metadata)  # measurement keys survive
    cast(dict[str, Any], normalized).update({k: v for k, v in metadata.items() if isinstance(v, dict) and k not in SCAN_METADATA_RESERVED_KEYS})
    if source == "plan_reconstruction":
        normalized["plan_queue_available"] = bool(metadata.get("plan_queue_available"))
        work_item_count = metadata.get(
            "reconstructed_work_item_count",
            metadata.get("reconstructed_issue_count", 0),
        )
        if isinstance(work_item_count, int) and not isinstance(work_item_count, bool):
            normalized["reconstructed_issue_count"] = max(0, work_item_count)
        else:
            normalized["reconstructed_issue_count"] = 0

    state["scan_metadata"] = normalized


def _seed_state_defaults_and_version(state: StateModel | dict[str, Any]) -> None:
    """Install every absent ``empty_state`` key, then coerce unversioned payloads to v1.

    Unversioned payloads are treated as v1 and handed to the migration ladder; a readable
    spelling ("7", 7.0) keeps its int, and the version field is never stamped over an older number.
    """
    mutable_state = cast(dict[str, Any], state)
    for key, value in empty_state().items():
        mutable_state.setdefault(key, value)
    version = mutable_state.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        mutable_state["version"] = declared_or_legacy_version(mutable_state)


def _is_str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_non_negative_int_value(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _coverage_entry_is_valid(entry: object) -> bool:
    """True when a persisted coverage entry matches the declared shape."""
    if not isinstance(entry, dict):
        return False
    if not _is_str_list(entry.get("files_read")):
        return False
    if "expected_evidence_files" in entry and not _is_str_list(
        entry["expected_evidence_files"]
    ):
        return False
    files_expected = entry.get("files_expected")
    if files_expected is None:
        return True
    return _is_non_negative_int_value(files_expected)


def _repair_dimension_coverage(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Drop coverage entries whose persisted shape no reader can trust.

    ``files_read``, ``expected_evidence_files`` and ``files_expected`` are the
    fields every coverage surface reads; a wrong shape there is not coercible
    without inventing a measurement, so the entry is dropped and reported.
    Absent optional fields are left alone (older entries may predate the
    expected list).
    """
    coverage = state.get("dimension_coverage")
    if not isinstance(coverage, dict):
        return
    for dimension in list(coverage):
        entry = coverage[dimension]
        if _coverage_entry_is_valid(entry):
            continue
        coverage.pop(dimension, None)
        if report is not None:
            report.replaced[f"dimension_coverage.{dimension}"] = discarded_shape(
                entry
            )


def _repair_runner_usage(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Drop runner-usage entries that are not objects."""
    usage = state.get("runner_usage")
    if not isinstance(usage, dict):
        return
    for batch_key in list(usage):
        entry = usage[batch_key]
        if isinstance(entry, dict):
            continue
        usage.pop(batch_key, None)
        if report is not None:
            report.replaced[f"runner_usage.{batch_key}"] = discarded_shape(entry)


def _repair_history_mapping(
    entry: ScanHistoryEntry | dict[str, Any],
    label: str,
    field_name: str,
    replacement: Any,
    report: RepairReport | None,
) -> None:
    entry_dict = cast(dict[str, Any], entry)
    value = entry_dict.get(field_name)
    if value is None or isinstance(value, dict):
        return
    entry_dict[field_name] = replacement
    if report is not None:
        report.fields_fixed.append((label, field_name))


def _repair_history_entry_fields(
    entry: ScanHistoryEntry | dict[str, Any],
    entry_index: int,
    report: RepairReport | None,
) -> None:
    """Coerce one entry's optional mapping fields to their declared shapes."""
    label = f"scan_history[{entry_index}]"
    _repair_history_mapping(entry, label, "subjective_integrity", None, report)
    _repair_history_mapping(entry, label, "dimension_scores", {}, report)
    _repair_history_mapping(entry, label, "score_attribution", None, report)


def _normalize_scan_history(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Drop non-object history entries, then repair per-entry mapping fields."""
    clean_history: list[ScanHistoryEntry] = []
    dropped_history = 0
    for entry in cast(list[object], state["scan_history"]):
        if not isinstance(entry, dict):
            dropped_history += 1
            continue
        clean_history.append(cast(ScanHistoryEntry, entry))
    if dropped_history:
        if report is not None:
            report.dropped["scan_history"] = [
                f"{dropped_history} non-object entr{'y' if dropped_history == 1 else 'ies'}"
            ]
        state["scan_history"] = clean_history

    for entry_index, entry in enumerate(state["scan_history"]):
        _repair_history_entry_fields(entry, entry_index, report)


def ensure_state_defaults(state: StatePayload | StateModel | dict[str, Any], *, report: RepairReport | None = None) -> None:
    """Normalize loose/legacy state payloads to a valid base shape in-place.

    ``report``, when supplied, collects every field this function silently coerces or
    drops so the caller can tell the user what happened. Coercion without a report is
    how "your history is gone" became invisible.

    Stage order is load-bearing: key migration first, then ``empty_state`` seeding (later
    stages read the guaranteed ``created``/``version`` fields), then the container shape
    repairs guarantee the ``work_items``/``scan_history`` collections later stages iterate.
    """
    view = cast(dict[str, Any], state)
    migrate_state_keys(view)
    _seed_state_defaults_and_version(view)
    _repair_declared_containers(view, report)
    _repair_optional_collections(view, report)
    _repair_dimension_coverage(view, report)
    _repair_runner_usage(view, report)
    _normalize_codebase_metrics(view, report)
    _normalize_ignore_integrity(view, report)
    _normalize_scan_metadata(view)
    _normalize_work_items(view, report)
    _normalize_scan_history(view, report)


def _is_valid_work_item_tier(tier: object) -> bool:
    return isinstance(tier, int) and not isinstance(tier, bool) and 1 <= tier <= 4


def _work_item_identity_problems(issue_id: str, issue: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if issue.get("id") != issue_id:
        problems.append("id mismatch")
    issue_kind = issue.get("work_item_kind", issue.get("issue_kind"))
    if issue_kind not in WORK_ITEM_KINDS:
        problems.append("invalid work_item_kind")
    if issue.get("origin") not in WORK_ITEM_ORIGINS:
        problems.append("invalid origin")
    if issue.get("status") not in _ALLOWED_ISSUE_STATUSES:
        problems.append("invalid status")
    return problems


def _work_item_field_problems(issue: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not _is_valid_work_item_tier(issue.get("tier")):
        problems.append("invalid tier")
    note = issue.get("note")
    if note is not None and not isinstance(note, str):
        problems.append("invalid note")
    detector = issue.get("detector")
    if not isinstance(detector, str) or not detector:
        problems.append("invalid detector")
    if not isinstance(issue.get("file"), str):
        problems.append("invalid file")
    return problems


def _work_item_reopen_problems(issue: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    reopen_count = issue.get("reopen_count")
    if not isinstance(reopen_count, int) or reopen_count < 0:
        problems.append("invalid reopen_count")
    last_reopened_at = issue.get("last_reopened_at")
    if last_reopened_at is not None and not isinstance(last_reopened_at, str):
        problems.append("invalid last_reopened_at")
    return problems


def validate_work_item(issue_id: str, issue: object) -> list[str]:
    """Return the list of problems with one work item. Empty list means valid.

    Split out of :func:`validate_state_invariants` so the repair step can ask
    the *same* question per item instead of duplicating the rules.
    """
    if not isinstance(issue, dict):
        return ["not an object"]
    problems = _work_item_identity_problems(issue_id, issue)
    problems.extend(_work_item_field_problems(issue))
    problems.extend(_work_item_reopen_problems(issue))
    return problems


def _coerce_tier(value: object) -> int | None:
    """Coerce a tier-ish value to 1..4, or None when it is unusable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 4 else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            parsed = int(text)
            return parsed if 1 <= parsed <= 4 else None
    return None


def _rekey_work_item(
    items: dict[str, Any],
    key: str,
    issue: dict[str, Any],
    report: RepairReport,
) -> str:
    """Move one work item under its persisted string id, or reconcile the id."""
    real_id = issue.get("id")
    if not isinstance(real_id, str) or not real_id or real_id == key:
        return key
    if real_id not in items:
        items[real_id] = items.pop(key)
        issue["id"] = real_id
        report.rekeyed[str(key)] = real_id
        return real_id
    issue["id"] = key
    report.fields_fixed.append((str(key), "id"))
    return key


def _repair_work_item_tier(
    issue: dict[str, Any], key: str, report: RepairReport
) -> None:
    tier = issue.get("tier")
    if _is_valid_work_item_tier(tier):
        return
    coerced = _coerce_tier(tier)
    issue["tier"] = coerced if coerced is not None else 3
    report.fields_fixed.append((str(key), "tier"))


def repair_state_document(state: StateModel | dict[str, Any]) -> RepairReport:
    """Repair what can be repaired, drop what cannot, and report both.

    Runs *after* :func:`ensure_state_defaults`, so it only ever sees values that
    survived defaulting. The two repairs it performs are the two that are
    actually reconstructible:

    * a work item whose ``id`` disagrees with its map key (the key wins)
    * a tier that is a string or out of range (coerced, else defaulted to 3)

    Anything else that still fails :func:`validate_work_item` is dropped rather
    than aborting the whole load. The caller quarantines the pre-repair file, so
    a drop is recoverable rather than terminal.
    """
    report = RepairReport()
    items = work_items_of(state)
    if not isinstance(state.get("work_items"), dict):
        return report

    for key in list(items):
        issue: object = items[key]
        if not isinstance(issue, dict):
            report.dropped[str(key)] = ["not an object"]
            items.pop(key, None)
            continue

        key = _rekey_work_item(items, key, issue, report)
        _repair_work_item_tier(issue, key, report)

        problems = validate_work_item(str(key), issue)
        if problems:
            items.pop(key, None)
            report.dropped[str(key)] = problems

    return report


def normalize_and_repair(state: StateModel | dict[str, Any]) -> RepairReport:
    """Default, migrate, and repair one state document; return what changed."""
    report = RepairReport()
    ensure_state_defaults(state, report=report)
    reconcile_security_ids(state, report)
    report.merge(repair_state_document(state))
    return report


def _validate_scan_metadata_shape(state: StatePayload | StateModel) -> None:
    metadata = state.get("scan_metadata")
    if not isinstance(metadata, dict):
        raise ValueError("state.scan_metadata must be a dict")
    source = metadata.get("source")
    if source not in _SCAN_METADATA_SOURCES:
        raise ValueError(f"state.scan_metadata.source has invalid value {source!r}")
    validate_lang_scan_entries(metadata)
    if source == "plan_reconstruction":
        issue_count = metadata.get("reconstructed_issue_count", 0)
        if not _is_non_negative_int_value(issue_count):
            raise ValueError(
                "state.scan_metadata.reconstructed_issue_count must be a non-negative int"
            )


def validate_state_invariants(state: StatePayload | StateModel) -> None:
    """Raise ValueError when core state invariants are violated.

    Typed for the pre-cast payload because the isinstance checks are honest
    only before normalization is trusted; post-load ``StateModel`` callers
    validate the same runtime object through the second union arm (mypy does
    not treat required-key models as subtypes of optional-key payloads).
    """
    if not isinstance(state.get("work_items"), dict):
        raise ValueError("state.work_items must be a dict")
    if not isinstance(state.get("stats"), dict):
        raise ValueError("state.stats must be a dict")
    _validate_scan_metadata_shape(state)

    all_issues = state["work_items"]
    for issue_id, issue in all_issues.items():
        problems = validate_work_item(issue_id, issue)
        if problems:
            raise ValueError(f"issue {issue_id!r}: {', '.join(problems)}")
