"""Private normalization and repair helpers for the state schema.

Split from :mod:`amussis.engine._state.schema` so the public schema module's
repair stages stay concise. Everything here is package-private; callers go
through the schema module.
"""

from typing import Any, cast

from amussis.base.coercions import coerce_count, coerce_number, coerce_percent
from amussis.base.enums import Status, canonical_issue_status
from amussis.base.repair import RepairReport, discarded_shape
from amussis.engine.contracts.issues import (
    ensure_work_item_semantics,
    utc_now,
)
from amussis.engine.contracts.state_types import (
    IgnoreIntegrityModel,
    StateModel,
)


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
        return value if value >= 0 else 0
    number = coerce_number(value)
    if number is None:
        return default
    return int(number) if number >= 0 else 0


def _normalize_ignore_count(
    source: dict[str, Any], name: str, report: RepairReport | None
) -> int:
    value = _as_non_negative_int(source.get(name), default=0)
    if report is not None and name in source and source[name] != value:
        report.fields_fixed.append(("ignore_integrity", name))
    return value


def _normalize_suppressed_pct(
    source: dict[str, Any], report: RepairReport | None
) -> float:
    percent = coerce_percent(source.get("suppressed_pct"))
    value = 0.0 if percent is None else percent
    if (
        report is not None
        and "suppressed_pct" in source
        and source["suppressed_pct"] != value
    ):
        report.fields_fixed.append(("ignore_integrity", "suppressed_pct"))
    return value


def _normalized_ignore_fields(
    source: dict[str, Any], report: RepairReport | None
) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for name in ("ignored", "ignore_patterns", "raw_issues"):
        normalized[name] = _normalize_ignore_count(source, name, report)
    normalized["suppressed_pct"] = _normalize_suppressed_pct(source, report)
    return normalized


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
    source = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
    if raw is not None and not isinstance(raw, dict) and report is not None:
        report.replaced["ignore_integrity"] = discarded_shape(raw)
    state["ignore_integrity"] = cast(
        IgnoreIntegrityModel, _normalized_ignore_fields(source, report)
    )


def _repair_work_items_container(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    mutable = cast(dict[str, Any], state)
    if not isinstance(mutable.get("work_items"), dict):
        raw_work_items = mutable.get("work_items")
        if report is not None:
            report.replaced["work_items"] = discarded_shape(raw_work_items)
        legacy_items = mutable.get("issues")
        mutable["work_items"] = legacy_items if isinstance(legacy_items, dict) else {}
    mutable["issues"] = mutable["work_items"]


def _replace_mapping_container(
    state: StateModel | dict[str, Any], key: str, report: RepairReport | None
) -> None:
    mutable = cast(dict[str, Any], state)
    if isinstance(mutable.get(key), dict):
        return
    if report is not None:
        report.replaced[key] = discarded_shape(mutable.get(key))
    mutable[key] = {}


def _replace_scan_history_container(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    mutable = cast(dict[str, Any], state)
    if isinstance(mutable.get("scan_history"), list):
        return
    if report is not None and "scan_history" in mutable:
        report.replaced["scan_history"] = discarded_shape(mutable.get("scan_history"))
    mutable["scan_history"] = []


def _repair_declared_containers(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Replace declared top-level containers persisted with a wrong shape.

    ``work_items`` falls back to the legacy ``issues`` mapping when its own
    shape is wrong, then ``work_items`` becomes the canonical storage with the
    in-memory ``issues`` alias pointing at it. The other declared containers
    are replaced with their empty shape, and every replacement is reported so
    the repair report quarantines and warns.
    """
    _repair_work_items_container(state, report)
    _replace_mapping_container(state, "stats", report)
    _replace_scan_history_container(state, report)
    for key in (
        "scan_coverage",
        "score_confidence",
        "scoring_integrity",
        "subjective_integrity",
    ):
        _replace_mapping_container(state, key, report)


_OPTIONAL_MAPPING_KEYS = (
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
    "dimension_coverage",
    "runner_usage",
)


def _repair_optional_mapping(
    state: StateModel | dict[str, Any], key: str, report: RepairReport | None
) -> None:
    mutable = cast(dict[str, Any], state)
    if key not in mutable or isinstance(mutable[key], dict):
        return
    if report is not None:
        report.replaced[key] = discarded_shape(mutable.get(key))
    mutable[key] = {}


def _repair_optional_list(
    state: StateModel | dict[str, Any],
    key: str,
    report: RepairReport | None,
    *,
    replace_null: bool,
) -> None:
    mutable = cast(dict[str, Any], state)
    if key not in mutable:
        return
    value = mutable[key]
    if isinstance(value, list):
        return
    if value is None and not replace_null:
        return
    if report is not None:
        report.replaced[key] = discarded_shape(value)
    mutable[key] = []


def _repair_optional_collections(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Coerce optional collections that are present but carry a wrong shape.

    Optional keys ``empty_state`` does not declare are only coerced when
    present-but-wrong — a persisted ``null``/``5``/``[]`` survives defaulting
    and the first ``.items()``/``.get()`` reader raises ``AttributeError`` on
    a repairable shape error. An absent key stays absent.
    """
    for key in _OPTIONAL_MAPPING_KEYS:
        _repair_optional_mapping(state, key, report)
    _repair_optional_list(
        state, "assessment_import_audit", report, replace_null=False
    )
    _repair_optional_list(state, "attestation_log", report, replace_null=True)


_CODEBASE_METRIC_COUNT_FIELDS = ("total_files", "total_loc", "total_directories")


def _coerce_metric_language_entry(
    language: str, entry: dict[str, Any], report: RepairReport | None
) -> dict[str, Any]:
    """Coerce one per-language metrics mapping's count fields in a copy."""
    clean: dict[str, Any] = dict(entry)
    for field_name in _CODEBASE_METRIC_COUNT_FIELDS:
        if field_name not in clean:
            continue
        raw_value = clean[field_name]
        count = coerce_count(raw_value)
        if count is None:
            clean.pop(field_name)
            if report is not None:
                report.replaced[f"codebase_metrics.{language}.{field_name}"] = (
                    discarded_shape(raw_value)
                )
        else:
            clean[field_name] = count
            if count != raw_value and report is not None:
                report.fields_fixed.append(
                    (f"codebase_metrics.{language}", field_name)
                )
    return clean


def _coerce_flat_metric_count(
    key: str, raw_value: Any, report: RepairReport | None
) -> int | None:
    count = coerce_count(raw_value)
    if count is None:
        if report is not None:
            report.replaced[f"codebase_metrics.{key}"] = discarded_shape(raw_value)
        return None
    if count != raw_value and report is not None:
        report.fields_fixed.append(("codebase_metrics", key))
    return count


def _normalize_metric_value(
    key: str, raw_entry: Any, report: RepairReport | None
) -> Any:
    if isinstance(raw_entry, dict):
        return _coerce_metric_language_entry(key, raw_entry, report)
    if key in _CODEBASE_METRIC_COUNT_FIELDS:
        return _coerce_flat_metric_count(key, raw_entry, report)
    if report is not None:
        report.replaced[f"codebase_metrics.{key}"] = discarded_shape(raw_entry)
    return {}


def _normalize_codebase_metrics(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Coerce the ``codebase_metrics`` counts to non-negative ints.

    The declared shape is ``dict[str, dict[str, Any]]`` and every reader sums
    ``total_files``/``total_loc``/``total_directories`` across languages.  The
    optional-collection repair above only guarantees the top-level mapping, so
    a persisted ``{"python": {"total_files": "12"}}`` reached the aggregate
    with a string — and one such value crashed the whole ``status`` render
    inside ``sum()``.  A numeric string is a measurement and is coerced (the
    reader boundary treats it the same), and anything that stays unreadable is
    dropped so the aggregate's existing *unknown* path — never a silent zero —
    carries the count.

    Two shapes are live input, and both are preserved rather than erased:

    * the canonical per-language mapping, coerced field by field;
    * the legacy *flat* shape ``{"total_files": 12, ...}`` — the collector's
      own keys persisted at the top level — which
      ``review/importing/holistic_cache._resolve_total_files`` deliberately
      reads as a fallback source.  Count-named scalar entries are therefore
      coerced in place, never dropped as if they were corrupt languages.

    A non-mapping value under any other key is corrupt shape; it is coerced to
    the empty mapping every reader already sees for it (``coerce_mapping``)
    and the replacement is reported.
    """
    metrics = state.get("codebase_metrics")
    if not isinstance(metrics, dict):
        return
    normalized: dict[str, Any] = {}
    for key, raw_entry in metrics.items():
        value = _normalize_metric_value(key, raw_entry, report)
        if value is not None:
            normalized[key] = value
    state["codebase_metrics"] = normalized


def _record_work_item_fix(
    report: RepairReport | None, issue_id: str, field_name: str
) -> None:
    if report is not None:
        report.fields_fixed.append((str(issue_id), field_name))


def _apply_work_item_semantics(
    issue: dict[str, Any], issue_id: str, report: RepairReport | None
) -> None:
    """Run the semantics normalizer, reporting the kind/origin changes it made.

    ``raw_kind``/``raw_origin`` are captured before the normalizer runs, so a
    value it defaults is never reported as a fix.
    """
    raw_kind = issue.get("work_item_kind", issue.get("issue_kind"))
    raw_origin = issue.get("origin")
    ensure_work_item_semantics(issue)
    if report is not None:
        if raw_kind is not None and raw_kind != issue["work_item_kind"]:
            report.fields_fixed.append((str(issue_id), "work_item_kind"))
        if raw_origin is not None and raw_origin != issue["origin"]:
            report.fields_fixed.append((str(issue_id), "origin"))


def _repair_detail_field(
    issue: dict[str, Any], issue_id: str, report: RepairReport | None
) -> None:
    issue.setdefault("detail", {})
    if isinstance(issue["detail"], dict):
        return
    raw_detail = issue["detail"]
    if isinstance(raw_detail, str):
        issue["detail"] = {"suggestion": raw_detail}
        return
    issue["detail"] = {}
    _record_work_item_fix(report, issue_id, "detail")


def _drop_non_mapping_field(
    issue: dict[str, Any],
    issue_id: str,
    field_name: str,
    report: RepairReport | None,
) -> None:
    raw_value = issue.get(field_name)
    if raw_value is None or isinstance(raw_value, dict):
        return
    issue.pop(field_name, None)
    _record_work_item_fix(report, issue_id, field_name)


def _repair_work_item_shaped_fields(
    issue: dict[str, Any], issue_id: str, report: RepairReport | None
) -> None:
    """Repair fields whose persisted shape can break their readers.

    ``detail`` is a persisted mapping read via ``.get()`` all over the app; a
    non-dict value crashes every one of those readers. A string is the legacy
    suggestion form ``_normalize_issue_detail`` already understands — its text
    is preserved instead of discarded. ``resolution_attestation`` and
    ``wontfix_snapshot`` are simply dropped when they are not mappings.
    """
    _repair_detail_field(issue, issue_id, report)
    _drop_non_mapping_field(issue, issue_id, "resolution_attestation", report)
    _drop_non_mapping_field(issue, issue_id, "wontfix_snapshot", report)


def _normalize_work_item_identity(
    issue: dict[str, Any], issue_id: str, report: RepairReport | None
) -> None:
    issue.setdefault("id", issue_id)
    issue.setdefault("detector", "unknown")
    if not isinstance(issue["detector"], str) or not issue["detector"]:
        issue["detector"] = "unknown"
        _record_work_item_fix(report, issue_id, "detector")
    _apply_work_item_semantics(issue, issue_id, report)
    issue.setdefault("file", "")
    if not isinstance(issue["file"], str):
        issue["file"] = ""
        _record_work_item_fix(report, issue_id, "file")
    issue.setdefault("tier", 3)
    issue.setdefault("confidence", "low")
    issue.setdefault("summary", "")


def _normalize_work_item_status(
    issue: dict[str, Any], issue_id: str, report: RepairReport | None
) -> None:
    issue.setdefault("status", Status.OPEN)
    raw_status = issue.get("status")
    issue["status"] = canonical_issue_status(
        issue.get("status"),
        default=Status.OPEN,
    )
    if report is not None and raw_status is not None and raw_status != issue["status"]:
        report.fields_fixed.append((str(issue_id), "status"))
    issue.setdefault("note", None)
    if issue["note"] is not None and not isinstance(issue["note"], str):
        issue["note"] = None
        _record_work_item_fix(report, issue_id, "note")


def _normalize_reopen_count(
    issue: dict[str, Any], issue_id: str, report: RepairReport | None
) -> None:
    raw_reopen_count = issue.get("reopen_count", 0)
    issue["reopen_count"] = _as_non_negative_int(raw_reopen_count, default=0)
    if (
        report is not None
        and raw_reopen_count is not None
        and raw_reopen_count != issue["reopen_count"]
    ):
        report.fields_fixed.append((str(issue_id), "reopen_count"))


def _normalize_work_item_timestamps(
    issue: dict[str, Any],
    issue_id: str,
    state: StateModel | dict[str, Any],
    report: RepairReport | None,
) -> None:
    issue.setdefault("first_seen", state.get("created") or utc_now())
    issue.setdefault("last_seen", issue["first_seen"])
    issue.setdefault("resolved_at", None)
    # ``last_reopened_at`` has no default to seed: it is written only by
    # a reopen door, so an absent key must keep reading as "never
    # reopened (or reopened before the stamp existed)".
    raw_last_reopened_at = issue.get("last_reopened_at")
    if raw_last_reopened_at is not None and not isinstance(raw_last_reopened_at, str):
        issue.pop("last_reopened_at", None)
        _record_work_item_fix(report, issue_id, "last_reopened_at")
    _normalize_reopen_count(issue, issue_id, report)


def _normalize_work_item(
    issue: dict[str, Any],
    issue_id: str,
    state: StateModel | dict[str, Any],
    report: RepairReport | None,
) -> None:
    """Apply the per-item field defaults and repairs to one work item in place."""
    _normalize_work_item_identity(issue, issue_id, report)
    _repair_work_item_shaped_fields(issue, issue_id, report)
    _normalize_work_item_status(issue, issue_id, report)
    _normalize_work_item_timestamps(issue, issue_id, state, report)
    issue.setdefault("suppressed", False)
    issue.setdefault("suppressed_at", None)
    issue.setdefault("suppression_pattern", None)


def _normalize_work_items(
    state: StateModel | dict[str, Any], report: RepairReport | None
) -> None:
    """Normalize every work item in place; drop entries that are not objects."""
    all_issues = state["work_items"]
    to_remove: list[str] = []
    for issue_id, issue in all_issues.items():
        if not isinstance(issue, dict):
            to_remove.append(issue_id)
            if report is not None:
                report.dropped[str(issue_id)] = ["not an object"]
            continue
        _normalize_work_item(issue, issue_id, state, report)
    for issue_id in to_remove:
        all_issues.pop(issue_id, None)


