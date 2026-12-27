"""Reconcile records of absent languages in the one project state file.

A language that vanished from the tree is never detected again, so its
records in ``state.json`` stop being merged: the ordinary scan merges only
the detected language, and no future scan will ever revisit the absent one.
Its file-anchored findings persist as unmarked open records forever (the
whole-language variant of triage weakness #5). The scan command calls into
this module after a successful merge and from the scan refusals.

Languages are derived from the document itself -- record lang stamps, the
per-language maps, ``scan_metadata``, and scan history -- never from file
names. For each derived language with no source files under the scan path
-- and whose recorded scan scope matches this scan's -- the recorded files
are verified against the tree. Open findings on files that no longer exist
resolve as ``file_deleted``; a remaining file-anchored open finding
resolves as ``lang_absent`` only when its OWN anchored file is
demonstrably absent from the tree -- a file that still exists (whatever
the finder made of it: outside its glob, gitignored, excluded) is live
evidence of a finding, not absence, and is never swept on finder-
emptiness alone. A language whose finder *fails* is not proved absent
either: its sweep does not run, its records stay open, and a reduced-
coverage ``file_finder`` record is persisted for it instead. Suppressed
records are never swept by the ``lang_absent`` path, matching the
suppressed precedence in ``merge_issues``. Nothing else is claimed:

* ``potentials`` is deliberately ``None``, so absence from a detector output
  cannot fire -- no code was read this run, and "the detector stopped
  reporting" is exactly the claim the suspect guard exists to block. The
  ``lang_absent`` resolution rests on the finder finding nothing, not on
  detector silence.
* ``record_scan=False``: no scan count, history row, or denominator may be
  fabricated for a language nobody read. (The reduced-coverage record for a
  failed finder is the one deliberate exception: it fabricates no scan --
  ``coverage_seq``/``updated_at`` aside it only merges a ``file_finder``
  reduction into the language's existing coverage entry.)
* review-import records (file ``.``), manual dispositions, lang-less
  records, and every other language's records are untouched.
* a language without a ``file_finder`` is never swept: emptiness cannot be
  proved, and refusing on an unproved fact is its own dishonesty.
* a corrupt document fails the whole sweep closed: the sweep never
  quarantines or replaces the store it cannot read, so ``.bak`` recovery
  stays with the load door alone.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.by_language import (
    detect_present_languages_detailed,
    languages_in_state,
)
from amussis.engine.plan_ops import (
    apply_plan_reconciliation,
    collect_known_issue_ids,
)
from amussis.base.discovery.paths import get_project_root
from amussis.engine.contracts.state_reads import lang_scan_metadata
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS
from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.engine.contracts.issues import utc_now
from amussis.state_ops import MergeScanOptions, merge_scan
from amussis.state_io import StateModel, get_state_dir, work_items_of
from amussis.state_ops import scan_path_of
from amussis.engine.plan_state import (
    empty_plan,
    plan_lock,
    plan_path_for_state,
    resolve_plan_load_status,
)
from amussis.languages.framework import available_langs, get_lang
from amussis.state_io import load_state, mutate_state

logger = logging.getLogger(__name__)

_PLAN_LOCK_TIMEOUT = 30.0

__all__ = ["reconcile_absent_language_states"]

def reconcile_absent_language_states(path: Path, scan_path_rel: str) -> list[str]:
    """Resolve deleted-file findings of absent languages in the one doc.

    A language is absent when its file finder ran under *path* and found
    nothing. For every language recorded in ``state.json`` that is absent
    and whose recorded scan scope is covered by *scan_path_rel* -- a root
    scan covers every narrower scope, a narrower scan never covers a
    broader one -- open findings whose source file no longer exists are
    auto-resolved as ``file_deleted``; a remaining file-anchored open
    finding resolves as ``lang_absent`` only when its own file is
    demonstrably absent, and the plan queue is reconciled the same way a
    scan reconciles it. A language whose finder failed is skipped
    entirely: its records stay open and a reduced-coverage record is
    persisted for it, because a finder that could not look proves no
    absence.

    Returns one human-readable summary line per swept (or finder-failed)
    language; an empty list means nothing was stale. Failures are logged,
    never raised: reconciliation must not turn a successful scan into a
    failed one.
    """
    state_dir = get_state_dir()
    state_path = state_dir / "state.json"
    document = _prepare_state_document(state_dir, state_path)
    if document is None:
        return []
    present_list, finder_errors = detect_present_languages_detailed(path)
    absent_langs, errored_langs = _classify_languages(
        document, frozenset(present_list), finder_errors
    )
    if not absent_langs and not errored_langs:
        return []
    try:
        swept, held_open = mutate_state(
            lambda state: _sweep_state(
                state,
                state_path,
                scan_path_rel,
                absent_langs,
                errored_langs,
                finder_errors,
            ),
            state_path,
            rotate_backup=False,
        )
    except (OSError, TimeoutError, ValueError) as exc:
        logger.warning(
            "Absent-language reconcile could not sweep %s: %s",
            state_path.name,
            exc,
        )
        return []
    return _format_summaries(state_path.name, swept, held_open, finder_errors)

def _prepare_state_document(state_dir: Path, state_path: Path) -> dict | None:
    """Read the sweepable state document, consolidating legacy siblings first."""
    if state_path.is_file():
        # Fail closed before any load door can quarantine the corrupt doc:
        # recovery belongs to the load flows that already ran this scan.
        if _read_state_document(state_path) is None:
            return None
    elif not _consolidate(state_path):
        return None
    if any(state_dir.glob("state-*.json")):
        # Mixed legacy sets consolidate through the load door first, so the
        # sweep's raw read sees every language's records in the one doc.
        # The all-absent refusal path reaches here with no prior load.
        if not _consolidate(state_path):
            return None
    if not state_path.is_file():
        return None
    return _read_state_document(state_path)

def _classify_languages(
    document: dict,
    present: frozenset[str],
    finder_errors: dict[str, str],
) -> tuple[list[str], list[str]]:
    """Split recorded languages into absent and finder-failed candidates.

    A finder that raised proves nothing: that language is neither present
    nor absent, so no sweep runs for it. Absence requires a finder that
    ran and found nothing.
    """
    state_langs = languages_in_state(document)
    errored_langs = [
        lang_name
        for lang_name in state_langs
        if lang_name in finder_errors and _absence_is_provable(lang_name)
    ]
    absent_langs = [
        lang_name
        for lang_name in state_langs
        if lang_name not in present
        and lang_name not in finder_errors
        and _absence_is_provable(lang_name)
    ]
    return absent_langs, errored_langs

def _sweep_state(
    state: StateModel,
    state_path: Path,
    scan_path_rel: str,
    absent_langs: list[str],
    errored_langs: list[str],
    finder_errors: dict[str, str],
) -> tuple[list[tuple[str, int, int]], dict[str, int]]:
    """Apply one sweep pass inside the state door's mutator."""
    swept: list[tuple[str, int, int]] = []
    for lang_name in absent_langs:
        deleted, lang_absent = _sweep_lang(state, lang_name, scan_path_rel)
        if deleted or lang_absent:
            swept.append((lang_name, deleted, lang_absent))
    held_open: dict[str, int] = {}
    for lang_name in errored_langs:
        _record_finder_failure_coverage(state, lang_name, finder_errors[lang_name])
        held_open[lang_name] = _open_record_count(state, lang_name)
    if swept:
        _supersede_swept_plan(state_path, state)
    return swept, held_open

def _format_summaries(
    state_name: str,
    swept: list[tuple[str, int, int]],
    held_open: dict[str, int],
    finder_errors: dict[str, str],
) -> list[str]:
    """Build the one-line-per-language summaries returned to the scan."""
    summaries: list[str] = []
    for lang_name, deleted, lang_absent in swept:
        detail: list[str] = []
        if deleted:
            detail.append(
                f"{deleted} finding(s) on deleted files marked file_deleted"
            )
        if lang_absent:
            detail.append(
                f"language {lang_name} has no sources left: {lang_absent} "
                f"findings resolved (language absent)"
            )
        summaries.append(
            f"reconciled {state_name} [{lang_name}]: " + "; ".join(detail)
        )
    for lang_name, held in held_open.items():
        summaries.append(
            f"reconciled {state_name} [{lang_name}]: file finder failed "
            f"({finder_errors[lang_name]}); {held} finding(s) left open -- "
            f"reduced coverage recorded (language absence unproven)"
        )
    return summaries

def _consolidate(state_path: Path) -> bool:
    """Fold legacy per-language siblings into the one doc via the load door.

    ``load_state`` consolidates on load; a failure is logged and reads as
    "not swept" here, never as an exception out of the reconcile pass.
    """
    try:
        load_state(state_path)
    except (OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
        logger.warning(
            "Absent-language reconcile could not consolidate %s: %s",
            state_path.name,
            exc,
        )
        return False
    return True


def _absence_is_provable(lang_name: str) -> bool:
    """Only sweep languages whose file finder can prove emptiness."""
    if lang_name not in set(available_langs()):
        return False
    try:
        finder = getattr(get_lang(lang_name), "file_finder", None)
    except (AttributeError, KeyError, OSError, RuntimeError, ValueError) as exc:
        log_failure = f"probe file finder for language '{lang_name}'"
        logger.warning("Absent-language reconcile could not %s: %s", log_failure, exc)
        return False
    return finder is not None

def _lang_scan_scope(state: StateModel, lang_name: str) -> str:
    """The recorded scan scope for one language in the doc.

    ``scan_metadata[lang].scan_path`` is the per-language channel; the
    document scalar is the legacy fallback for single-language docs.
    """
    entry = lang_scan_metadata(state, lang_name)
    if entry.get("scan_path"):
        return str(entry["scan_path"])
    return scan_path_of(state) or "."

def _sweep_lang(
    state: StateModel, lang_name: str, scan_path_rel: str
) -> tuple[int, int]:
    """Sweep one absent language's records in the doc.

    Returns ``(file_deleted_count, lang_absent_count)``.
    """
    state_scope = _lang_scan_scope(state, lang_name)
    current_scope = scan_path_rel or "."
    if current_scope != "." and not (
        state_scope == current_scope
        or state_scope.startswith(current_scope.rstrip("/") + "/")
    ):
        return 0, 0
    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang=lang_name,
            project_root=str(get_project_root()),
            record_scan=False,
            potentials=None,
            scan_path=state_scope,
        ),
    )
    deleted = int(diff.get("auto_resolved", 0) or 0)
    lang_absent = _resolve_lang_absent_records(state, lang_name)
    return deleted, lang_absent

def _resolve_lang_absent_records(state: StateModel, lang_name: str) -> int:
    """Resolve OPEN records of a finder-empty language, per-record proved.

    Finder-emptiness at the language level is NOT evidence about any
    individual record: the finder may have missed the record's file
    because it sits outside the finder's glob, is gitignored or excluded,
    or because the finder could not look at all. A record therefore
    resolves ``lang_absent`` only when its OWN anchored file is
    demonstrably absent from the tree -- the same existence probe
    ``merge_issues`` uses for ``file_deleted``. A file that exists is
    detectable evidence of presence and the record stays open. (In the
    normal sweep the preceding ``merge_scan`` has already resolved
    missing-file records as ``file_deleted``; this branch is the
    belt-and-braces proof for anything it did not claim.) Suppressed
    records are never swept here: operator suppression outranks absence
    inference, as in ``merge_issues``' zone/scan_absent branches. Only
    OPEN, file-anchored, unsuppressed records stamped with this language
    resolve: manual dispositions keep their status, project-level review
    records (file ``.``) are not file-anchored, records explicitly naming
    another language are not this sweep's to claim, and lang-less records
    are attributed to no sweep at all.
    """
    items = work_items_of(state) or coerce_mapping(state.get("issues"))
    project_root = str(get_project_root())
    now = utc_now()
    return sum(
        1
        for record in items.values()
        if _resolve_absent_record(record, lang_name, project_root, now)
    )

def _resolve_absent_record(
    record: object, lang_name: str, project_root: str, now: str
) -> bool:
    """Resolve one OPEN record as ``lang_absent`` when its own file is gone."""
    if not isinstance(record, dict):
        return False
    if record.get("status") != Status.OPEN or record.get("lang") != lang_name:
        return False
    if record.get("suppressed"):
        return False
    record_file = record.get("file")
    if not record_file or record_file == ".":
        return False
    if os.path.exists(os.path.join(project_root, str(record_file))):
        return False
    record["status"] = Status.AUTO_RESOLVED
    record["resolved_at"] = now
    record["resolution_kind"] = "lang_absent"
    record["note"] = f"Auto-resolved: no {lang_name} sources remain under scan path"
    return True

def _open_record_count(state: StateModel, lang_name: str) -> int:
    """Count OPEN records stamped with *lang_name* (finder-failure report)."""
    items = work_items_of(state) or coerce_mapping(state.get("issues"))
    return sum(
        1
        for record in items.values()
        if isinstance(record, dict)
        and record.get("status") == Status.OPEN
        and record.get("lang") == lang_name
    )

def _record_finder_failure_coverage(
    state: StateModel, lang_name: str, error_text: str
) -> None:
    """Merge a reduced ``file_finder`` coverage record for *lang_name*.

    A failed finder is a coverage loss in the same sense as a crashed
    detector phase: the language's evidence this run is incomplete, so the
    persisted ``scan_coverage`` entry reads ``reduced`` at confidence 0.0
    under a ``file_finder`` detector id, merged into (never replacing) any
    existing entry for the language. Mirrors the persisted shape
    ``persist_scan_coverage`` writes so status-side readers
    (``reduced_coverage_entries``/``reduced_coverage_message``) surface it
    without a second dialect.
    """
    coverage = _copied_entry_map(state.get("scan_coverage"))
    entry: dict[str, Any] = dict(coverage.get(lang_name) or {})
    detectors = _copied_entry_map(entry.get("detectors"))
    detectors["file_finder"] = _file_finder_failure_record(lang_name, error_text)
    entry["detectors"] = detectors
    entry["warnings"] = [
        dict(record)
        for record in detectors.values()
        if str(record.get("status") or "").strip().lower() == "reduced"
    ]
    entry["status"] = "reduced"
    entry["confidence"] = 0.0
    if not isinstance(entry.get("external_test_file_count"), int):
        entry["external_test_file_count"] = 0
    entry["coverage_seq"] = _next_coverage_sequence(coverage)
    entry["updated_at"] = utc_now()
    coverage[lang_name] = entry
    state["scan_coverage"] = coverage  # type: ignore[typeddict-item]

def _copied_entry_map(raw: object) -> dict[str, dict[str, Any]]:
    """Copy a ``str -> dict`` mapping, dropping non-mapping entries."""
    if not isinstance(raw, dict):
        return {}
    return {
        str(name): dict(entry)
        for name, entry in raw.items()
        if isinstance(entry, dict)
    }

def _next_coverage_sequence(coverage: dict[str, dict[str, Any]]) -> int:
    """Next coverage sequence across all languages in *coverage*."""
    next_sequence = 1
    for existing in coverage.values():
        sequence = existing.get("coverage_seq")
        if isinstance(sequence, int) and not isinstance(sequence, bool):
            next_sequence = max(next_sequence, sequence + 1)
    return next_sequence

def _file_finder_failure_record(lang_name: str, error_text: str) -> dict[str, Any]:
    """Reduced ``file_finder`` detector record for a failed finder."""
    return {
        "detector": "file_finder",
        "status": "reduced",
        "confidence": 0.0,
        "summary": (
            f"File finder for '{lang_name}' failed ({error_text}); "
            "the language's absence could not be proved."
        ),
        "impact": (
            "Findings for this language were left open instead of being "
            "resolved as language-absent, because absence is unproven."
        ),
        "remediation": (
            "Fix the finder failure (permissions, broken links, plugin "
            "error), then rescan."
        ),
        "tool": "",
        "reason": "file_finder_error",
    }

def _read_state_document(state_path: Path) -> dict | None:
    """Parse the raw document, or ``None`` when it cannot be read as one."""
    try:
        document = json.loads(state_path.read_text(encoding="utf-8"))
    except JSON_PARSE_EXCEPTIONS as exc:
        logger.warning(
            "Absent-language reconcile: %s is unreadable (%s); left untouched",
            state_path.name,
            exc,
        )
        return None
    return document if isinstance(document, dict) else None

def _looks_like_state_document(state_path: Path) -> bool:
    """Fail closed on documents that are not states.

    ``load_state`` quarantines and replaces unparsable files, and a reconcile
    pass must never be the writer that does that. A raw parse that yields no
    ``work_items``/``issues`` mapping marks the file as malformed: skip it.
    """
    document = _read_state_document(state_path)
    if document is None:
        return False
    items = document.get("work_items")
    if not isinstance(items, dict):
        items = document.get("issues")
    return isinstance(items, dict)

def _supersede_swept_plan(state_path: Path, state: StateModel) -> None:
    """Move plan references to swept findings into superseded, like a scan does.

    Only ids this sweep made non-open are superseded; ids still known to
    the doc keep their queue places. Runs inside the state door's mutator
    and writes nothing itself: it folds the reconciled plan into ``state``
    and the door persists state and plan once. A failure here aborts the
    whole sweep - the scan boundary already swallows it and the sweep
    retries on the next run - so a swept state can never outlive an
    unsuperseded plan.
    """
    plan_path = plan_path_for_state(state_path)
    with plan_lock(plan_path, timeout=_PLAN_LOCK_TIMEOUT):
        status = resolve_plan_load_status(plan_path)
        plan = status.plan if status.plan is not None else empty_plan()
        raw_members = status.raw_members
        known_ids, has_unreadable = collect_known_issue_ids(state_path, state)
        changed, _resurfaced = apply_plan_reconciliation(
            plan,
            state,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable,
            raw_members=raw_members,
        )
        if not changed:
            return
        state["plan"] = plan
