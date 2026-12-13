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
resolve as ``file_deleted``; any remaining file-anchored open findings
resolve as ``lang_absent`` -- the finder proved no sources remain, so no
detector will ever run for the language again. Nothing else is claimed:

* ``potentials`` is deliberately ``None``, so absence from a detector output
  cannot fire -- no code was read this run, and "the detector stopped
  reporting" is exactly the claim the suspect guard exists to block. The
  ``lang_absent`` resolution rests on the finder finding nothing, not on
  detector silence.
* ``record_scan=False``: no scan count, history row, or denominator may be
  fabricated for a language nobody read.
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
from pathlib import Path

from amussis.app.commands.helpers.by_language import (
    detect_present_languages,
    languages_in_state,
)
from amussis.engine.plan_ops import (
    apply_plan_reconciliation,
    collect_known_issue_ids,
)
from amussis.base.discovery.paths import get_project_root
from amussis.engine.contracts.state_reads import lang_scan_metadata
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS, PLAN_LOAD_EXCEPTIONS
from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.engine.contracts.issues import utc_now
from amussis.state_ops import MergeScanOptions, merge_scan
from amussis.state_io import StateModel, get_state_dir, work_items_of
from amussis.state_ops import scan_path_of
from amussis.engine.plan_state import load_plan, plan_lock, save_plan
from amussis.languages.framework import available_langs, get_lang
from amussis.state_io import load_state, mutate_state, save_state

logger = logging.getLogger(__name__)

_PLAN_LOCK_TIMEOUT = 30.0

__all__ = ["reconcile_absent_language_states"]

def reconcile_absent_language_states(path: Path, scan_path_rel: str) -> list[str]:
    """Resolve deleted-file findings of absent languages in the one doc.

    A language is absent when its file finder finds nothing under *path*.
    For every language recorded in ``state.json`` that is absent and whose
    recorded scan scope is covered by *scan_path_rel* -- a root scan covers
    every narrower scope, a narrower scan never covers a broader one --
    open findings whose source file no longer exists are auto-resolved as
    ``file_deleted``; remaining file-anchored open findings resolve as
    ``lang_absent``, and the plan queue is reconciled the same way a scan
    reconciles it.

    Returns one human-readable summary line per swept language; an empty
    list means nothing was stale. Failures are logged, never raised:
    reconciliation must not turn a successful scan into a failed one.
    """
    state_dir = get_state_dir()
    state_path = state_dir / "state.json"
    if state_path.is_file():
        # Fail closed before any load door can quarantine the corrupt doc:
        # recovery belongs to the load flows that already ran this scan.
        if _read_state_document(state_path) is None:
            return []
    elif not _consolidate(state_path):
        return []
    if any(state_dir.glob("state-*.json")):
        # Mixed legacy sets consolidate through the load door first, so the
        # sweep's raw read sees every language's records in the one doc.
        # The all-absent refusal path reaches here with no prior load.
        if not _consolidate(state_path):
            return []
    if not state_path.is_file():
        return []
    document = _read_state_document(state_path)
    if document is None:
        return []
    present = frozenset(detect_present_languages(path))
    absent_langs = [
        lang_name
        for lang_name in languages_in_state(document)
        if lang_name not in present and _absence_is_provable(lang_name)
    ]
    if not absent_langs:
        return []

    def _sweep(state: StateModel) -> list[tuple[str, int, int]]:
        swept: list[tuple[str, int, int]] = []
        for lang_name in absent_langs:
            deleted, lang_absent = _sweep_lang(state, lang_name, scan_path_rel)
            if deleted or lang_absent:
                swept.append((lang_name, deleted, lang_absent))
        if swept:
            save_state(state, state_path, rotate_backup=False)
            _supersede_swept_plan(state_path, state)
        return swept

    try:
        swept = mutate_state(_sweep, state_path)
    except (OSError, TimeoutError, ValueError) as exc:
        logger.warning(
            "Absent-language reconcile could not sweep %s: %s",
            state_path.name,
            exc,
        )
        return []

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
        if detail:
            summaries.append(
                f"reconciled {state_path.name} [{lang_name}]: "
                + "; ".join(detail)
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
    """Resolve surviving-file OPEN records of a finder-empty language.

    Finder-emptiness is direct tree evidence -- the same class as
    ``file_deleted`` -- because no detector will ever run for the language
    again under this scan path. Only OPEN, file-anchored records stamped
    with this language resolve: manual dispositions keep their status,
    project-level review records (file ``.``) are not file-anchored, records
    explicitly naming another language are not this sweep's to claim, and
    lang-less records are attributed to no sweep at all.
    """
    items = work_items_of(state) or coerce_mapping(state.get("issues"))
    now = utc_now()
    resolved = 0
    for record in items.values():
        if not isinstance(record, dict) or record.get("status") != Status.OPEN:
            continue
        if record.get("lang") != lang_name:
            continue
        record_file = record.get("file")
        if not record_file or record_file == ".":
            continue
        record["status"] = Status.AUTO_RESOLVED
        record["resolved_at"] = now
        record["resolution_kind"] = "lang_absent"
        record["note"] = (
            f"Auto-resolved: no {lang_name} sources remain under scan path"
        )
        resolved += 1
    return resolved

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
    the doc keep their queue places. The swept state document is written
    before this runs, inside the same state lock -- the scan's own
    state -> plan order.
    """
    plan_path = state_path.parent / "plan.json"
    try:
        with plan_lock(plan_path, timeout=_PLAN_LOCK_TIMEOUT):
            plan = load_plan(plan_path)
            known_ids, has_unreadable = collect_known_issue_ids(state_path, state)
            changed, _resurfaced = apply_plan_reconciliation(
                plan,
                state,
                known_ids=known_ids,
                has_unreadable_sibling=has_unreadable,
            )
            if not changed:
                return
            try:
                save_plan(plan, plan_path)
            except (*PLAN_LOAD_EXCEPTIONS, TypeError) as exc:
                logger.warning("Absent-language reconcile: plan save failed: %s", exc)
    except TimeoutError as exc:
        logger.warning("Absent-language reconcile: plan lock busy (%s)", exc)
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Absent-language reconcile: plan left untouched (%s)", exc)
