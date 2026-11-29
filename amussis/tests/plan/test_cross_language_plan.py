"""Cross-language regression: one shared plan.json vs per-language state files.

State is partitioned per language (``.amussis/state-{lang}.json``) while the
plan (``.amussis/plan.json``) is language-agnostic.  Post-scan reconciliation
runs against a single language's state, so a plan id belonging to another
language used to look dead and got superseded — the plan quietly emptied as the
user scanned language after language (SEAM C).

These tests pin the contract at the scan workflow seam
(``reconcile_plan_post_scan``, reached from ``scan/workflow.py`` on every
scan): reconciling after a Python scan must

* supersede a plan id that is absent from **every** language state file,
* keep a plan id that is alive in another language's state file
  (``state-typescript.json``), even though the reconciled Python state never
  heard of it,
* keep such ids everywhere they are referenced (queue, epic cluster
  memberships), and
* fail closed when a sibling state file is unreadable: ids absent from the
  scanned state may belong to it, so they are not superseded, while ids the
  scanned state itself owns are still reconciled normally.

Real plan/state documents are used throughout: the plan is persisted with
``save_plan`` and read back with ``load_plan``; the per-language states are
real v3 JSON documents loaded through the production ``load_state``.  Nothing
in the reconcile path is stubbed.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import amussis.app.commands.scan.plan_reconcile as plan_reconcile_mod
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.persistence import load_state
from amussis.engine.plan_state import load_plan, save_plan

PYTHON_ID = "complexity::src/app.py::7"
PY_RESOLVED_ID = "complexity::src/app.py::9"
TYPESCRIPT_ID = "complexity::src/auth/session.ts::12"
DEAD_ID = "complexity::src/removed_module.py::3"
REVIEW_TS_ID = "review::src/auth/session.ts::12"
REVIEW_DEAD_ID = "review::src/removed_module.py::3"


def _scan_work_item(
    issue_id: str, file: str, *, status: str = "open", detector: str = "complexity"
) -> dict:
    """A fully valid scan-origin work item (survives ``load_state`` repair)."""
    return {
        "id": issue_id,
        "detector": detector,
        "file": file,
        "status": status,
        "work_item_kind": "mechanical_defect",
        "origin": "scan",
        "tier": 2,
        "reopen_count": 0,
    }


def _language_state_document(issues: dict[str, dict]) -> dict:
    """A realistic per-language state document (current v3 shape)."""
    return {
        "version": 3,
        "scan_count": 1,
        "last_scan": "2026-11-25T00:00:00Z",
        "dimension_scores": {},
        "subjective_assessments": {},
        "work_items": issues,
    }


def _epic_cluster(name: str, issue_ids: list[str]) -> dict:
    """A realistic epic cluster document."""
    return {
        "name": name,
        "thesis": "x",
        "direction": "delete",
        "issue_ids": list(issue_ids),
        "dismissed": [],
        "status": "pending",
        "auto": True,
        "cluster_key": f"epic::{name}",
    }


def _tombstone(issue_id: str, *, file: str, detector: str = "complexity") -> dict:
    """A tombstone shaped like the entries ``_supersede_id`` writes."""
    return {
        "original_id": issue_id,
        "original_detector": detector,
        "original_file": file,
        "original_summary": "",
        "status": "superseded",
        "superseded_at": "2026-11-01T00:00:00Z",
        "remapped_to": None,
        "candidates": [],
    }

def _durable_skip(issue_id: str, kind: str = "false_positive") -> dict:
    """A user-owned durable skip entry (``false_positive``/``wontfix``)."""
    return {
        "issue_id": issue_id,
        "kind": kind,
        "reason": "not a defect",
        "note": None,
        "attestation": "reviewed by hand",
        "created_at": "2026-10-01T00:00:00Z",
        "review_after": None,
        "skipped_at_scan": 1,
    }

def _reconcile_after_python_scan(
    tmp_path: Path,
    *,
    python_issues: dict[str, dict],
    sibling_documents: dict[str, dict | str],
    queue_ids: list[str],
    clusters: dict[str, dict] | None = None,
    skipped: dict[str, dict] | None = None,
    superseded: dict[str, dict] | None = None,
    force_rescan: bool = False,
) -> dict:
    """Scan Python: reconcile the shared plan against ``state-python.json``.

    Sibling document values are dicts (serialized as JSON) or raw strings
    (written verbatim, to model malformed sibling files).
    """
    plan = empty_plan()
    plan["queue_order"] = list(queue_ids)
    if clusters:
        plan["clusters"] = clusters
    if skipped:
        plan["skipped"] = skipped
    if superseded:
        plan["superseded"] = superseded
    plan_path = tmp_path / "plan.json"
    save_plan(plan, plan_path)

    documents: dict[str, dict | str] = {
        "python": _language_state_document(python_issues),
    }
    documents.update(sibling_documents)
    for lang, document in documents.items():
        if isinstance(document, str):
            (tmp_path / f"state-{lang}.json").write_text(document, encoding="utf-8")
        else:
            (tmp_path / f"state-{lang}.json").write_text(
                json.dumps(document, indent=2), encoding="utf-8"
            )

    return _run_python_scan(tmp_path, plan_path, force_rescan=force_rescan)


def _run_python_scan(tmp_path: Path, plan_path: Path, *, force_rescan: bool = False) -> dict:
    """Load the Python state through production ``load_state`` and reconcile."""
    python_state_path = tmp_path / "state-python.json"
    state = load_state(python_state_path)
    runtime = SimpleNamespace(
        state=state,
        state_path=python_state_path,
        config={},
        force_rescan=force_rescan,
    )
    plan_reconcile_mod.reconcile_plan_post_scan(runtime)
    return load_plan(plan_path)


class TestCrossLanguagePlanReconcile:
    """A Python scan must not treat other languages' plan ids as dead."""

    def test_python_scan_keeps_typescript_plan_id_alive(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={
                "typescript": _language_state_document(
                    {
                        TYPESCRIPT_ID: _scan_work_item(
                            TYPESCRIPT_ID, "src/auth/session.ts"
                        )
                    }
                )
            },
            queue_ids=[TYPESCRIPT_ID, DEAD_ID, PYTHON_ID],
        )
        # The TypeScript id is alive in state-typescript.json; a Python scan
        # must not move it to plan["superseded"] nor drop it from the queue.
        assert TYPESCRIPT_ID not in reconciled["superseded"]
        assert TYPESCRIPT_ID in reconciled["queue_order"]

    def test_plan_id_absent_from_every_language_state_is_superseded(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={
                "typescript": _language_state_document(
                    {
                        TYPESCRIPT_ID: _scan_work_item(
                            TYPESCRIPT_ID, "src/auth/session.ts"
                        )
                    }
                )
            },
            queue_ids=[TYPESCRIPT_ID, DEAD_ID, PYTHON_ID],
        )
        # The dead id exists in no language state, so it is genuinely gone.
        assert DEAD_ID in reconciled["superseded"]
        assert DEAD_ID not in reconciled["queue_order"]

    def test_epic_cluster_members_of_other_language_survive_python_scan(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={
                "typescript": _language_state_document(
                    {
                        TYPESCRIPT_ID: _scan_work_item(
                            TYPESCRIPT_ID, "src/auth/session.ts"
                        )
                    }
                )
            },
            queue_ids=[TYPESCRIPT_ID, DEAD_ID, PYTHON_ID],
            clusters={
                "epic/auth": _epic_cluster("epic/auth", [TYPESCRIPT_ID, PYTHON_ID]),
                "epic/dead": _epic_cluster("epic/dead", [DEAD_ID]),
            },
        )
        # Cross-language membership survives; an epic whose members exist in
        # no language state is still cleaned up.
        assert reconciled["clusters"]["epic/auth"]["issue_ids"] == [
            TYPESCRIPT_ID,
            PYTHON_ID,
        ]
        assert "epic/dead" not in reconciled["clusters"]
        assert TYPESCRIPT_ID not in reconciled["superseded"]
        assert TYPESCRIPT_ID in reconciled["queue_order"]

    def test_unreadable_sibling_state_fails_closed(
        self, tmp_path: Path, caplog
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={
                PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py"),
                PY_RESOLVED_ID: _scan_work_item(
                    PY_RESOLVED_ID, "src/app.py", status="fixed"
                ),
            },
            sibling_documents={"typescript": "{ this is not json"},
            queue_ids=[TYPESCRIPT_ID, DEAD_ID, PY_RESOLVED_ID, PYTHON_ID],
        )
        # Fail closed: the unreadable sibling may own any id absent from the
        # scanned state, so neither the TypeScript id nor the dead id may be
        # superseded this scan.
        assert TYPESCRIPT_ID not in reconciled["superseded"]
        assert TYPESCRIPT_ID in reconciled["queue_order"]
        assert DEAD_ID not in reconciled["superseded"]
        assert DEAD_ID in reconciled["queue_order"]
        # Reconciliation of ids the scanned state owns continues: the Python
        # id resolved in this state is still superseded as nonactionable.
        assert PY_RESOLVED_ID in reconciled["superseded"]
        assert PY_RESOLVED_ID not in reconciled["queue_order"]
        assert PYTHON_ID in reconciled["queue_order"]
        # The failure is reported, not silent.
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.WARNING
        ]
        assert any("state-typescript.json" in message for message in warnings)

    def test_sibling_state_without_issue_mapping_fails_closed(
        self, tmp_path: Path, caplog
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={"typescript": {"version": 3}},
            queue_ids=[TYPESCRIPT_ID, DEAD_ID, PYTHON_ID],
        )
        # A sibling document with no issue mapping at all is malformed, not an
        # empty state: it may own any id the scanned state lacks.
        assert TYPESCRIPT_ID not in reconciled["superseded"]
        assert TYPESCRIPT_ID in reconciled["queue_order"]
        assert DEAD_ID not in reconciled["superseded"]
        assert DEAD_ID in reconciled["queue_order"]
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.WARNING
        ]
        assert any("state-typescript.json" in message for message in warnings)

    def test_empty_sibling_state_is_readable_and_does_not_fail_closed(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={
                "typescript": _language_state_document({}),
            },
            queue_ids=[TYPESCRIPT_ID, DEAD_ID, PYTHON_ID],
        )
        # A valid state with an empty issue mapping is readable: it owns no
        # id, so ids absent from every state are still superseded.
        assert TYPESCRIPT_ID in reconciled["superseded"]
        assert DEAD_ID in reconciled["superseded"]
        assert PYTHON_ID in reconciled["queue_order"]

class TestCrossLanguageForceRescanReviewQueue:
    """--force-rescan must reconcile review queue ids across all languages.

    ``reconcile_plan`` collects ``known_ids``/``has_unreadable_sibling`` at the
    scan seam but never handed them to the boundary pipeline, so the
    ``review::``/``concerns::`` queue prune ran against the scanned language
    only and dropped ids owned by sibling states.
    """

    def test_force_rescan_python_scan_keeps_typescript_review_queue_id(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            force_rescan=True,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={
                "typescript": _language_state_document(
                    {
                        REVIEW_TS_ID: _scan_work_item(
                            REVIEW_TS_ID, "src/auth/session.ts", detector="review"
                        )
                    }
                )
            },
            queue_ids=[REVIEW_TS_ID, REVIEW_DEAD_ID, PYTHON_ID],
        )
        # The TypeScript review id is alive in state-typescript.json; even the
        # force-rescan boundary reconcile must keep its queue placement.
        assert REVIEW_TS_ID in reconciled["queue_order"]
        assert REVIEW_TS_ID not in reconciled["superseded"]
        # A review id no readable language state knows is genuinely stale.
        assert REVIEW_DEAD_ID not in reconciled["queue_order"]
        assert REVIEW_DEAD_ID in reconciled["superseded"]

    def test_force_rescan_fail_closed_keeps_absent_review_queue_ids(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            force_rescan=True,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={"typescript": "{ this is not json"},
            queue_ids=[REVIEW_TS_ID, REVIEW_DEAD_ID, PYTHON_ID],
        )
        # Fail closed: the unreadable sibling may own either id, so the
        # force-rescan queue prune keeps both.
        assert REVIEW_TS_ID in reconciled["queue_order"]
        assert REVIEW_DEAD_ID in reconciled["queue_order"]
        assert REVIEW_TS_ID not in reconciled["superseded"]
        assert REVIEW_DEAD_ID not in reconciled["superseded"]

class TestCrossLanguageTombstoneSkips:
    """A tombstone must not eat a durable skip whose issue another language owns.

    ``_prune_existing_superseded_references`` restored a tombstone only when
    the issue existed in the scanned state, and its skip cleanup then deleted
    ``plan["skipped"]`` entries for every surviving tombstone — a Python scan
    destroyed a TypeScript finding's ``false_positive``/``wontfix`` disposition.
    """

    def test_sibling_alive_durable_skip_survives_and_tombstone_clears(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={
                "typescript": _language_state_document(
                    {
                        TYPESCRIPT_ID: _scan_work_item(
                            TYPESCRIPT_ID, "src/auth/session.ts"
                        )
                    }
                )
            },
            queue_ids=[PYTHON_ID],
            skipped={TYPESCRIPT_ID: _durable_skip(TYPESCRIPT_ID)},
            superseded={
                TYPESCRIPT_ID: _tombstone(TYPESCRIPT_ID, file="src/auth/session.ts")
            },
        )
        # The deliberate disposition survives the non-owner-language scan and
        # the now-stale tombstone is cleared, permitting owner-language re-entry.
        assert reconciled["skipped"][TYPESCRIPT_ID]["kind"] == "false_positive"
        assert TYPESCRIPT_ID not in reconciled["superseded"]

    def test_unreadable_sibling_durable_skip_survives_and_tombstone_clears(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={"typescript": "{ this is not json"},
            queue_ids=[PYTHON_ID],
            skipped={TYPESCRIPT_ID: _durable_skip(TYPESCRIPT_ID)},
            superseded={
                TYPESCRIPT_ID: _tombstone(TYPESCRIPT_ID, file="src/auth/session.ts")
            },
        )
        # Fail closed: ownership is uncertain, so the tombstone may not eat
        # the durable skip this scan either.
        assert reconciled["skipped"][TYPESCRIPT_ID]["kind"] == "false_positive"
        assert TYPESCRIPT_ID not in reconciled["superseded"]

    def test_dead_everywhere_tombstone_still_cleans_durable_skip(
        self, tmp_path: Path
    ) -> None:
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={
                "typescript": _language_state_document(
                    {
                        TYPESCRIPT_ID: _scan_work_item(
                            TYPESCRIPT_ID, "src/auth/session.ts"
                        )
                    }
                )
            },
            queue_ids=[PYTHON_ID],
            skipped={DEAD_ID: _durable_skip(DEAD_ID)},
            superseded={DEAD_ID: _tombstone(DEAD_ID, file="src/removed_module.py")},
        )
        # An id dead in every readable state still follows existing tombstone
        # cleanup: the skip is eaten and the tombstone remains until TTL.
        assert DEAD_ID not in reconciled["skipped"]
        assert DEAD_ID in reconciled["superseded"]
