"""State schema/types, constants, and validation helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from amussis.base.coercions import coerce_number, coerce_percent, rename_key
from amussis.base.discovery.paths import get_project_root
from amussis.base.enums import Status, canonical_issue_status, issue_status_tokens
from amussis.base.repair import RepairReport, discarded_shape
from amussis.engine._state.issue_semantics import (
    ensure_work_item_semantics,
    WORK_ITEM_KINDS,
    WORK_ITEM_ORIGINS,
)
from amussis.engine._state.schema_scores import (
    json_default,
)
from amussis.engine._state.schema_types import (
    AssessmentImportAuditEntry,
    AttestationLogEntry,
    ConcernDismissal,
    DimensionScore,
    IgnoreIntegrityModel,
    Issue,
    WorkItem,
    LangCapability,
    ReviewCacheModel,
    ScanMetadataModel,
    ScanDiff,
    ScanHistoryEntry,
    ScoreConfidenceDetector,
    ScoreConfidenceModel,
    StateModel,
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


CURRENT_VERSION = 3


def utc_now() -> str:
    """Return current UTC timestamp with second-level precision."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def empty_state() -> StateModel:
    """Return a new empty state payload."""
    work_items: dict[str, WorkItem] = {}
    return {
        "version": CURRENT_VERSION,
        "created": utc_now(),
        "last_scan": None,
        "scan_count": 0,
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
    }


def _as_non_negative_int(value: Any, default: int = 0) -> int:
    """Read a persisted count, tolerating a numeric string.

    ``int()`` raised ``OverflowError`` for a stored ``Infinity`` — valid JSON,
    and the one exception the old ``except (TypeError, ValueError)`` did not
    catch — so a single corrupt field took down every command that loads state.
    Reading through ``coerce_number`` rejects ``NaN``, ``Infinity`` and booleans
    (a persisted ``true`` is a corrupt field, not a count) while keeping the
    numeric-string tolerance the schema has always had.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        # Keep the exact value: routing a large int through float would change
        # it once it exceeds 2**53.
        return value if value >= 0 else 0
    number = coerce_number(value)
    if number is None:
        return default
    return int(number) if number >= 0 else 0



def work_items_of(state: StateModel | dict[str, Any]) -> dict[str, WorkItem]:
    """Return the canonical work-item mapping. Never returns a copy.

    This is the only sanctioned way to reach work items. ``state["issues"]`` is
    a legacy *on-disk* name handled exclusively by :func:`migrate_state_keys`.
    """
    items = state.get("work_items")
    return cast(dict[str, WorkItem], items) if isinstance(items, dict) else {}


@dataclass(frozen=True)
class MigrationReport:
    """Result of running the state version ladder."""

    start: int
    final: int
    applied: list[str] = field(default_factory=list)


def _coerce_version(state: StateModel | dict[str, Any]) -> int:
    """Read the state version as an int; unversioned payloads are v1."""
    raw = state.get("version")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return 1


@dataclass(frozen=True)
class StateMigration:
    """One ordered, idempotent step of the state version ladder."""

    from_version: int
    to_version: int
    apply: Callable[[dict[str, Any]], None]


def migrate_state_keys(state: StateModel | dict[str, Any]) -> None:
    """Migrate legacy key names in-place.

    - ``"findings"`` → ``"work_items"``
    - legacy ``"issues"`` → ``"work_items"``
    - ``dimension_scores[dim]["issues"]`` → ``"failing"``
    """
    state_dict = cast(dict[str, Any], state)
    # ``work_items`` is a container: an empty ``{}`` carries no data, so the
    # legacy map is the only copy and must win. The ``failing``/``raw_issues``
    # counts keep the default mode, where a real ``0`` is data.
    rename_key(state_dict, "findings", "work_items", promote_falsy=True)
    rename_key(state_dict, "issues", "work_items", promote_falsy=True)

    scores = state_dict.get("dimension_scores")
    if isinstance(scores, dict):
        for ds in scores.values():
            if isinstance(ds, dict):
                rename_key(ds, "issues", "failing")

    # A non-list ``scan_history`` is repaired by ``ensure_state_defaults``.
    # Iterating it here used to raise (``for entry in 7``), which turned a
    # repairable shape error into a quarantine and lost the rest of the file.
    history = state_dict.get("scan_history")
    if isinstance(history, list):
        for entry in history:
            if not isinstance(entry, dict):
                continue
            rename_key(entry, "raw_findings", "raw_issues")
            entry_scores = entry.get("dimension_scores")
            if isinstance(entry_scores, dict):
                for ds in entry_scores.values():
                    if isinstance(ds, dict):
                        rename_key(ds, "issues", "failing")


# Ordered ladder. Each ``apply`` MUST be idempotent. v1 and v2 both need only the
# unconditional key renames that ``migrate_state_keys`` performs, so the ladder
# is seeded with one real step. The first structural change after this plan
# appends ``StateMigration(3, 4, _migrate_v3_to_v4)`` and bumps CURRENT_VERSION.
#
# v0 has no distinct shape on record: ``_coerce_version`` already reads an
# unversioned payload as v1, so a file that *declares* 0 is simply older than
# the ladder. Leaving it without a rung made it a dead end — the ladder raised
# "no state migration path from v0", the load path quarantined the file and the
# user lost their history. It takes the same idempotent v1 renames; the repair
# and validation steps that run right after the ladder still guard the shape.
STATE_MIGRATIONS: tuple[StateMigration, ...] = (
    StateMigration(0, CURRENT_VERSION, migrate_state_keys),
    StateMigration(1, CURRENT_VERSION, migrate_state_keys),
    StateMigration(2, CURRENT_VERSION, migrate_state_keys),
)


def migrate_state_version(state: StateModel | dict[str, Any]) -> MigrationReport:
    """Advance ``state["version"]`` through the ladder, stamping after each step.

    Nothing else may advance the version. ``ensure_state_defaults`` used to
    relabel any payload below ``CURRENT_VERSION`` *before* any migration ran,
    which made the number false rather than merely decorative: a v1 file was
    stamped v3 with v1's shape intact, so the next migration could not tell
    them apart.
    """
    start = _coerce_version(state)
    applied: list[str] = []
    for step in STATE_MIGRATIONS:
        if _coerce_version(state) != step.from_version:
            continue
        step.apply(state)
        state["version"] = step.to_version
        applied.append(f"v{step.from_version}->v{step.to_version}")
    final = _coerce_version(state)
    if final < CURRENT_VERSION:
        # No registered step covers this version: refuse to silently relabel.
        raise ValueError(f"no state migration path from v{final} to v{CURRENT_VERSION}")
    return MigrationReport(start=start, final=final, applied=applied)


def _normalize_ignore_integrity(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Normalize the persisted ignore/suppression summary to its declared shape.

    ``ignore_integrity`` is declared (``IgnoreIntegrityModel``) as four numeric
    fields, but the loader does not type-check it and three reporting surfaces
    read it with a bare ``int()``/``float()``. A persisted ``"ignored": "abc"``
    killed ``status`` and ``next``, ``NaN``/``Infinity`` raised ``ValueError``/
    ``OverflowError``, a negative count passed through, and a non-object block
    raised ``AttributeError`` on ``.get``. Reading through the shared coercions
    here means every reader downstream sees a number.
    """
    raw = state.get("ignore_integrity")
    # An absent (or explicitly null) block is a default, not a loss: reporting
    # it would quarantine a perfectly clean state file on every load. Same rule
    # ``scan_history`` uses above.
    source = raw if isinstance(raw, dict) else {}
    if raw is not None and not isinstance(raw, dict) and report is not None:
        report.replaced["ignore_integrity"] = discarded_shape(raw)

    normalized: dict[str, Any] = {}
    for name in ("ignored", "ignore_patterns", "raw_issues"):
        value = _as_non_negative_int(source.get(name), default=0)
        normalized[name] = value
        if report is not None and name in source and source[name] != value:
            report.fields_fixed.append(("ignore_integrity", name))
    percent = coerce_percent(source.get("suppressed_pct"))
    normalized["suppressed_pct"] = 0.0 if percent is None else percent
    if (
        report is not None
        and "suppressed_pct" in source
        and source["suppressed_pct"] != normalized["suppressed_pct"]
    ):
        report.fields_fixed.append(("ignore_integrity", "suppressed_pct"))

    state["ignore_integrity"] = cast(IgnoreIntegrityModel, normalized)


def _normalize_scan_metadata(state: StateModel | dict[str, Any]) -> None:
    raw_metadata = state.get("scan_metadata")
    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}

    source = _coerce_scan_source(state, metadata)
    normalized: ScanMetadataModel = {"source": source}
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


def ensure_state_defaults(state: StateModel | dict, *, report: RepairReport | None = None) -> None:
    """Normalize loose/legacy state payloads to a valid base shape in-place.

    ``report``, when supplied, collects every field this function silently
    coerces or drops so the caller can tell the user what happened. Coercion
    without a report is how "your history is gone" became invisible.
    """
    migrate_state_keys(state)

    mutable_state = cast(dict[str, Any], state)
    for key, value in empty_state().items():
        mutable_state.setdefault(key, value)
    version = mutable_state.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        # Unversioned payloads are treated as v1 and handed to the ladder.
        # ``ensure_state_defaults`` must NOT stamp CURRENT_VERSION over an
        # older number: that is what made the version field meaningless.
        mutable_state["version"] = 1

    if not isinstance(state.get("work_items"), dict):
        raw_work_items = state.get("work_items")
        if report is not None:
            report.replaced["work_items"] = discarded_shape(raw_work_items)
        legacy_items = state.get("issues")
        state["work_items"] = legacy_items if isinstance(legacy_items, dict) else {}
    # Keep the legacy alias available in-memory while internal call sites
    # migrate, but make ``work_items`` the canonical storage.
    state["issues"] = state["work_items"]
    if not isinstance(state.get("stats"), dict):
        if report is not None:
            report.replaced["stats"] = discarded_shape(state.get("stats"))
        state["stats"] = {}
    if not isinstance(state.get("scan_history"), list):
        # Absent history is a default, not a loss; only a present-but-wrong
        # shape discarded data.
        if report is not None and "scan_history" in state:
            report.replaced["scan_history"] = discarded_shape(
                state.get("scan_history")
            )
        state["scan_history"] = []
    for key in (
        "scan_coverage",
        "score_confidence",
        "scoring_integrity",
        "subjective_integrity",
    ):
        if not isinstance(state.get(key), dict):
            # Present-but-wrong shape is a loss, not a default: record it so
            # the repair report quarantines and warns (see the module
            # invariant at RepairReport.replaced).
            if report is not None:
                report.replaced[key] = discarded_shape(state.get(key))
            state[key] = {}
    # Optional mapping-typed keys ``empty_state`` does not declare are only
    # ``setdefault``'d when they are absent — a persisted ``null``/``5``/``[]``
    # survives defaulting and the first ``.items()``/``.get()`` reader raises
    # ``AttributeError`` on a repairable shape error. Coerce like ``stats``.
    for optional_mapping_key in (
        "subjective_assessments",
        "dimension_scores",
        "potentials",
        "review_cache",
        "dimension_contexts",
        "lang_capabilities",
        "codebase_metrics",
        "reminder_history",
        "concern_dismissals",
        "scan_completeness",
        "zone_distribution",
    ):
        if optional_mapping_key in state and not isinstance(
            state[optional_mapping_key], dict
        ):
            if report is not None:
                report.replaced[optional_mapping_key] = discarded_shape(
                    state.get(optional_mapping_key)
                )
            state[optional_mapping_key] = {}
    audit_log = state.get("assessment_import_audit")
    if audit_log is not None and not isinstance(audit_log, list):
        if report is not None:
            report.replaced["assessment_import_audit"] = discarded_shape(audit_log)
        state["assessment_import_audit"] = []
    # ``attestation_log`` is declared by ``StateModel`` but by neither
    # ``empty_state()`` nor the optional-mapping loop above, so a persisted
    # ``{}``/``"x"`` survived defaulting and the first
    # ``setdefault(..., []).append(...)`` in ``suppress`` raised
    # ``AttributeError`` — after the config had already been saved. A present
    # ``null`` is the same shape error and is coerced too; an absent key stays
    # absent (it is optional), matching ``assessment_import_audit``.
    if "attestation_log" in state and not isinstance(state["attestation_log"], list):
        if report is not None:
            report.replaced["attestation_log"] = discarded_shape(
                state.get("attestation_log")
            )
        state["attestation_log"] = []
    _normalize_ignore_integrity(state, report)
    _normalize_scan_metadata(state)

    all_issues = state["work_items"]
    to_remove: list[str] = []
    for issue_id, issue in all_issues.items():
        if not isinstance(issue, dict):
            to_remove.append(issue_id)
            if report is not None:
                report.dropped[str(issue_id)] = ["not an object"]
            continue

        issue.setdefault("id", issue_id)
        issue.setdefault("detector", "unknown")

        raw_kind = issue.get("work_item_kind", issue.get("issue_kind"))
        raw_origin = issue.get("origin")
        ensure_work_item_semantics(issue)
        if report is not None:
            if raw_kind is not None and raw_kind != issue["work_item_kind"]:
                report.fields_fixed.append((str(issue_id), "work_item_kind"))
            if raw_origin is not None and raw_origin != issue["origin"]:
                report.fields_fixed.append((str(issue_id), "origin"))

        issue.setdefault("file", "")
        issue.setdefault("tier", 3)
        issue.setdefault("confidence", "low")
        issue.setdefault("summary", "")
        issue.setdefault("detail", {})
        if not isinstance(issue["detail"], dict):
            # ``detail`` is a persisted mapping read via ``.get()`` all over the
            # app; a non-dict value crashes every one of those readers. A string
            # is the legacy suggestion form ``_normalize_issue_detail`` already
            # understands — preserve its text instead of discarding it.
            raw_detail = issue["detail"]
            if isinstance(raw_detail, str):
                issue["detail"] = {"suggestion": raw_detail}
            else:
                issue["detail"] = {}
                if report is not None:
                    report.fields_fixed.append((str(issue_id), "detail"))
        raw_attestation = issue.get("resolution_attestation")
        if raw_attestation is not None and not isinstance(raw_attestation, dict):
            issue.pop("resolution_attestation", None)
            if report is not None:
                report.fields_fixed.append((str(issue_id), "resolution_attestation"))
        raw_snapshot = issue.get("wontfix_snapshot")
        if raw_snapshot is not None and not isinstance(raw_snapshot, dict):
            issue.pop("wontfix_snapshot", None)
            if report is not None:
                report.fields_fixed.append((str(issue_id), "wontfix_snapshot"))
        issue.setdefault("status", Status.OPEN)
        raw_status = issue.get("status")
        issue["status"] = canonical_issue_status(
            issue.get("status"),
            default=Status.OPEN,
        )
        if report is not None and raw_status is not None and raw_status != issue["status"]:
            report.fields_fixed.append((str(issue_id), "status"))
        issue.setdefault("note", None)
        issue.setdefault("first_seen", state.get("created") or utc_now())
        issue.setdefault("last_seen", issue["first_seen"])
        issue.setdefault("resolved_at", None)
        raw_reopen_count = issue.get("reopen_count", 0)
        issue["reopen_count"] = _as_non_negative_int(raw_reopen_count, default=0)
        if (
            report is not None
            and raw_reopen_count is not None
            and raw_reopen_count != issue["reopen_count"]
        ):
            report.fields_fixed.append((str(issue_id), "reopen_count"))
        issue.setdefault("suppressed", False)
        issue.setdefault("suppressed_at", None)
        issue.setdefault("suppression_pattern", None)

    for issue_id in to_remove:
        all_issues.pop(issue_id, None)

    clean_history: list[dict] = []
    dropped_history = 0
    for entry in state["scan_history"]:
        if not isinstance(entry, dict):
            dropped_history += 1
            continue
        clean_history.append(entry)
    if dropped_history:
        if report is not None:
            report.dropped["scan_history"] = [
                f"{dropped_history} non-object entr{'y' if dropped_history == 1 else 'ies'}"
            ]
        state["scan_history"] = clean_history

    for entry_index, entry in enumerate(state["scan_history"]):
        integrity = entry.get("subjective_integrity")
        if integrity is not None and not isinstance(integrity, dict):
            entry["subjective_integrity"] = None
            if report is not None:
                report.fields_fixed.append(
                    (f"scan_history[{entry_index}]", "subjective_integrity")
                )
        history_scores = entry.get("dimension_scores")
        if history_scores is not None and not isinstance(history_scores, dict):
            entry["dimension_scores"] = {}
            if report is not None:
                report.fields_fixed.append(
                    (f"scan_history[{entry_index}]", "dimension_scores")
                )

    state["scan_count"] = _as_non_negative_int(state.get("scan_count", 0), default=0)
    return None


def validate_work_item(issue_id: str, issue: object) -> list[str]:
    """Return the list of problems with one work item. Empty list means valid.

    Split out of :func:`validate_state_invariants` so the repair step can ask
    the *same* question per item instead of duplicating the rules.
    """
    if not isinstance(issue, dict):
        return ["not an object"]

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
    tier = issue.get("tier")
    if not isinstance(tier, int) or isinstance(tier, bool) or tier < 1 or tier > 4:
        problems.append("invalid tier")
    reopen_count = issue.get("reopen_count")
    if not isinstance(reopen_count, int) or reopen_count < 0:
        problems.append("invalid reopen_count")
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
        issue = items[key]
        if not isinstance(issue, dict):
            # ``ensure_state_defaults`` already dropped these, but a caller may
            # invoke repair directly on a raw document.
            report.dropped[str(key)] = ["not an object"]
            items.pop(key, None)
            continue

        real_id = issue.get("id")
        if isinstance(real_id, str) and real_id and real_id != key:
            if real_id not in items:
                items[real_id] = items.pop(key)
                issue["id"] = real_id
                report.rekeyed[str(key)] = real_id
                key = real_id
            else:
                # Target already exists: keep the entry under its map key.
                issue["id"] = key
                report.fields_fixed.append((str(key), "id"))

        tier = issue.get("tier")
        if not isinstance(tier, int) or isinstance(tier, bool) or tier < 1 or tier > 4:
            coerced = _coerce_tier(tier)
            issue["tier"] = coerced if coerced is not None else 3
            report.fields_fixed.append((str(key), "tier"))

        problems = validate_work_item(str(key), issue)
        if problems:
            items.pop(key, None)
            report.dropped[str(key)] = problems

    return report


def normalize_and_repair(state: StateModel | dict[str, Any]) -> RepairReport:
    """Default, migrate, and repair one state document; return what changed."""
    report = RepairReport()
    ensure_state_defaults(state, report=report)
    report.merge(repair_state_document(state))
    return report


def validate_state_invariants(state: StateModel) -> None:
    """Raise ValueError when core state invariants are violated."""
    if not isinstance(state.get("work_items"), dict):
        raise ValueError("state.work_items must be a dict")
    if not isinstance(state.get("stats"), dict):
        raise ValueError("state.stats must be a dict")
    metadata = state.get("scan_metadata")
    if not isinstance(metadata, dict):
        raise ValueError("state.scan_metadata must be a dict")
    source = metadata.get("source")
    if source not in _SCAN_METADATA_SOURCES:
        raise ValueError(f"state.scan_metadata.source has invalid value {source!r}")
    if source == "plan_reconstruction":
        issue_count = metadata.get("reconstructed_issue_count", 0)
        if not isinstance(issue_count, int) or isinstance(issue_count, bool) or issue_count < 0:
            raise ValueError(
                "state.scan_metadata.reconstructed_issue_count must be a non-negative int"
            )

    all_issues = state["work_items"]
    for issue_id, issue in all_issues.items():
        problems = validate_work_item(issue_id, issue)
        if problems:
            raise ValueError(f"issue {issue_id!r}: {', '.join(problems)}")


def _coerce_scan_source(
    state: StateModel | dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> str:
    raw_metadata = metadata if isinstance(metadata, dict) else state.get("scan_metadata")
    metadata_dict = raw_metadata if isinstance(raw_metadata, dict) else {}
    raw_source = metadata_dict.get("source")
    source = raw_source if isinstance(raw_source, str) else ""
    if state.get("last_scan"):
        return "scan"
    if source == "plan_reconstruction":
        return source
    return "empty"


def scan_source(state: StateModel | dict[str, Any]) -> str:
    """Return the normalized source that backs the current runtime state."""
    metadata = state.get("scan_metadata")
    return _coerce_scan_source(state, metadata if isinstance(metadata, dict) else None)


def scan_metadata(state: StateModel | dict[str, Any]) -> ScanMetadataModel:
    """Return normalized scan metadata for capability-aware command logic."""
    raw = state.get("scan_metadata")
    if isinstance(raw, dict):
        return cast(ScanMetadataModel, raw)
    if state.get("last_scan"):
        return {"source": "scan"}
    return empty_state()["scan_metadata"]


def scan_inventory_available(state: StateModel | dict[str, Any]) -> bool:
    """Whether command consumers can rely on the current issue inventory."""
    return scan_source(state) in {"scan", "plan_reconstruction"}


def scan_metrics_available(state: StateModel | dict[str, Any]) -> bool:
    """Whether scan-derived metrics/timestamps are present."""
    return scan_source(state) == "scan"


def scan_reconstructed_issue_count(state: StateModel | dict[str, Any]) -> int:
    """Return the number of issues reconstructed from a saved plan, if any."""
    if scan_source(state) != "plan_reconstruction":
        return 0
    metadata = scan_metadata(state)
    value = metadata.get("reconstructed_issue_count", 0)
    if isinstance(value, int) and not isinstance(value, bool):
        return max(0, value)
    return 0
