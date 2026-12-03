"""Reconcile per-language state files whose language has no source files left.

A language that vanished from the tree is never detected again, so its
``state-<lang>.json`` stops being merged: the ordinary scan merges only the
detected language, and no future scan will ever revisit the absent one. Its
file-anchored findings persist as unmarked open records forever (the
whole-language variant of triage weakness #5). The scan command calls into
this module after a successful merge and from the scan refusals.

For each per-language state file whose language has no source files under the
scan path — and whose recorded scan scope matches this scan's — the recorded
files are verified against the tree. Open findings on files that no longer
exist resolve as ``file_deleted``. Nothing else is claimed:

* ``potentials`` is deliberately ``None``, so absence from a detector output
  cannot fire — no code was read this run, and "the detector stopped
  reporting" is exactly the claim the suspect guard exists to block.
* ``record_scan=False``: no scan count, history row, or denominator may be
  fabricated for a language nobody read.
* review-import records (file ``.``) and manual dispositions are untouched by
  the deletion probe.
* a language without a ``file_finder`` is never swept: emptiness cannot be
  proved, and refusing on an unproved fact is its own dishonesty.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from amussis.app.commands.helpers.by_language import detect_present_languages
from amussis.app.commands.scan.plan_reconcile import _collect_known_issue_ids
from amussis.app.commands.scan.plan_reconcile_progression import (
    _apply_plan_reconciliation,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS, PLAN_LOAD_EXCEPTIONS
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.schema import StateModel, get_state_dir
from amussis.engine._state.scope import scan_path_of
from amussis.engine.plan_state import load_plan, plan_lock, save_plan
from amussis.languages.framework import available_langs, get_lang
from amussis.state_io import mutate_state, save_state

logger = logging.getLogger(__name__)

_LANG_STATE_RE = re.compile(r"^state-([a-z0-9_]+)\.json$")
_PLAN_LOCK_TIMEOUT = 30.0

__all__ = ["reconcile_absent_language_states"]

def reconcile_absent_language_states(path: Path, scan_path_rel: str) -> list[str]:
    """Resolve deleted-file findings in state files of absent languages.

    A language is absent when its file finder finds nothing under *path*. For
    every ``state-<lang>.json`` whose language is absent and whose recorded
    scan scope is covered by *scan_path_rel* — a root scan covers every
    narrower scope, a narrower scan never covers a broader one — open findings
    whose source file no longer exists are auto-resolved as ``file_deleted``
    and the plan queue is reconciled the same way a scan reconciles it.

    Returns one human-readable summary line per reconciled state file; an
    empty list means nothing was stale. Failures are logged, never raised:
    reconciliation must not turn a successful scan into a failed one.
    """
    state_dir = get_state_dir()
    if not state_dir.is_dir():
        return []
    present = frozenset(detect_present_languages(path))
    summaries: list[str] = []
    for state_path in sorted(state_dir.glob("state-*.json")):
        match = _LANG_STATE_RE.match(state_path.name)
        if not match or match.group(1) in present:
            continue
        lang_name = match.group(1)
        if not _absence_is_provable(lang_name):
            continue
        resolved = _reconcile_state_file(state_path, lang_name, scan_path_rel)
        if resolved:
            summaries.append(
                f"reconciled {state_path.name}: {resolved} finding(s) on "
                f"deleted files marked file_deleted (no {lang_name} sources "
                f"remain under the scan path)"
            )
    return summaries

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

def _reconcile_state_file(state_path: Path, lang_name: str, scan_path_rel: str) -> int:
    """Sweep one absent language's state file; return the resolved count."""
    if not _looks_like_state_document(state_path):
        return 0

    def _sweep(state: StateModel) -> int:
        state_scope = scan_path_of(state) or "."
        current_scope = scan_path_rel or "."
        if current_scope != "." and not (
            state_scope == current_scope
            or state_scope.startswith(current_scope.rstrip("/") + "/")
        ):
            return 0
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
        resolved = int(diff.get("auto_resolved", 0) or 0)
        if resolved:
            save_state(state, state_path, rotate_backup=False)
            _supersede_swept_plan(state_path, state)
        return resolved

    try:
        return int(mutate_state(_sweep, state_path))
    except (OSError, TimeoutError, ValueError) as exc:
        logger.warning(
            "Absent-language reconcile could not sweep %s: %s",
            state_path.name,
            exc,
        )
        return 0

def _looks_like_state_document(state_path: Path) -> bool:
    """Fail closed on documents that are not states.

    ``load_state`` quarantines and replaces unparsable files, and a reconcile
    pass must never be the writer that does that. A raw parse that yields no
    ``work_items``/``issues`` mapping marks the file as malformed: skip it.
    """
    try:
        document = json.loads(state_path.read_text(encoding="utf-8"))
    except JSON_PARSE_EXCEPTIONS as exc:
        logger.warning(
            "Absent-language reconcile: %s is unreadable (%s); left untouched",
            state_path.name,
            exc,
        )
        return False
    if not isinstance(document, dict):
        return False
    items = document.get("work_items")
    if not isinstance(items, dict):
        items = document.get("issues")
    return isinstance(items, dict)

def _supersede_swept_plan(state_path: Path, state: StateModel) -> None:
    """Move plan references to swept findings into superseded, like a scan does.

    One plan document is shared by every language, so ids known to any sibling
    state are kept; only ids this sweep made non-open are superseded. The swept
    state document is written before this runs, inside the same state lock —
    the scan's own state -> plan order.
    """
    plan_path = state_path.parent / "plan.json"
    try:
        with plan_lock(plan_path, timeout=_PLAN_LOCK_TIMEOUT):
            plan = load_plan(plan_path)
            known_ids, has_unreadable = _collect_known_issue_ids(state_path, state)
            changed, _resurfaced = _apply_plan_reconciliation(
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
