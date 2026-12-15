"""Cross-language regression: one shared plan.json vs one state document.

State is a single project-wide document (``.amussis/state.json``, schema
v5) while the plan (``.amussis/plan.json``) is language-agnostic.  Legacy
per-language siblings (``.amussis/state-{lang}.json``) consolidate into the
single document on load (readable ones merge and rotate to ``.bak``;
unreadable ones are left in place for a later retry).  Post-scan
reconciliation runs against that consolidated document, so a plan id owned
by another language must not look dead merely because the scan that just
ran was Python's (SEAM C).

These tests pin the contract at the scan workflow seam
(``reconcile_plan_post_scan``, reached from ``scan/workflow.py`` on every
scan): reconciling after a Python scan must

* supersede a plan id that is absent from the consolidated state,
* keep a plan id that is alive in another language's records inside the
  consolidated state, even though the Python scan never heard of it,
* keep such ids everywhere they are referenced (queue, epic cluster
  memberships), and
* leave an unreadable sibling file untouched at load (fail closed there:
  not merged, not rotated, warned about by name) while ids the scanned
  document itself owns are still reconciled normally.

Real plan/state documents are used throughout: the plan is persisted with
``save_plan`` and read back with ``load_plan``; the states are real JSON
documents loaded through the production ``load_state`` (which performs the
sibling consolidation).  Nothing in the reconcile path is stubbed.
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
    issue_id: str,
    file: str,
    *,
    status: str = "open",
    detector: str = "complexity",
    kind: str = "mechanical_defect",
    origin: str = "scan",
) -> dict:
    """A fully valid work item (survives ``load_state`` repair)."""
    return {
        "id": issue_id,
        "detector": detector,
        "file": file,
        "status": status,
        "work_item_kind": kind,
        "origin": origin,
        "tier": 2,
        "reopen_count": 0,
    }


def _language_state_document(
    issues: dict[str, dict], *, lang: str | None = None
) -> dict:
    """A realistic state document (current v5 shape).

    Scan metadata scalars live in per-language ``scan_metadata`` entries;
    the flat v4 top-level ``scan_count``/``last_scan`` keys are gone.
    """
    metadata: dict[str, dict] = {}
    if lang is not None:
        metadata[lang] = {
            "scan_path": ".",
            "last_scan": "2026-11-25T00:00:00Z",
            "scan_count": 1,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        }
    return {
        "version": 5,
        "scan_metadata": metadata,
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
    """Scan Python: reconcile the shared plan against ``state.json``.

    The Python document is the single ``state.json``; sibling document
    values are legacy per-language files beside it (dicts serialized as
    JSON, or raw strings written verbatim to model malformed siblings).
    ``load_state`` consolidates readable siblings into the single document
    before reconciliation, exactly as a real scan load does.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    plan = empty_plan()
    plan["queue_order"] = list(queue_ids)
    if clusters:
        plan["clusters"] = clusters
    if skipped:
        plan["skipped"] = skipped
    if superseded:
        plan["superseded"] = superseded
    plan_path = state_dir / "plan.json"
    (state_dir / "state.json").write_text(
        json.dumps(
            _language_state_document(python_issues, lang="python"), indent=2
        ),
        encoding="utf-8",
    )
    save_plan(plan, state_dir / "state.json")
    for lang, document in sibling_documents.items():
        if isinstance(document, str):
            (state_dir / f"state-{lang}.json").write_text(
                document, encoding="utf-8"
            )
        else:
            (state_dir / f"state-{lang}.json").write_text(
                json.dumps(document, indent=2), encoding="utf-8"
            )

    return _run_python_scan(tmp_path, plan_path, force_rescan=force_rescan)


def _run_python_scan(tmp_path: Path, plan_path: Path, *, force_rescan: bool = False) -> dict:
    """Load the single state through production ``load_state`` and reconcile."""
    python_state_path = tmp_path / ".amussis" / "state.json"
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
        """An unreadable sibling fails closed end to end.

        Consolidation warns about it by name and leaves the file in place
        for a later retry — never merged, never rotated — and ids absent
        from the scanned document may belong to it, so they are not
        superseded, while ids the scanned document itself owns reconcile
        normally.
        """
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
        sibling = tmp_path / ".amussis" / "state-typescript.json"
        assert sibling.read_text(encoding="utf-8") == "{ this is not json"
        assert not sibling.with_name("state-typescript.json.bak").exists()
        assert TYPESCRIPT_ID not in reconciled["superseded"]
        assert TYPESCRIPT_ID in reconciled["queue_order"]
        assert DEAD_ID not in reconciled["superseded"]
        assert DEAD_ID in reconciled["queue_order"]
        assert PY_RESOLVED_ID in reconciled["superseded"]
        assert PY_RESOLVED_ID not in reconciled["queue_order"]
        assert PYTHON_ID in reconciled["queue_order"]
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.WARNING
        ]
        assert any("state-typescript.json" in message for message in warnings)

    def test_sibling_state_without_issue_mapping_is_repaired_empty(
        self, tmp_path: Path
    ) -> None:
        """A mapping-less sibling repairs to a readable empty state at load.

        Under v5 it consolidates as an empty readable sibling (merged,
        then rotated to ``.bak``) instead of failing closed; ids the
        scanned document itself owns reconcile normally.
        """
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={"typescript": {"version": 3}},
            queue_ids=[TYPESCRIPT_ID, DEAD_ID, PYTHON_ID],
        )
        state_dir = tmp_path / ".amussis"
        assert not (state_dir / "state-typescript.json").exists()
        assert (state_dir / "state-typescript.json.bak").exists()
        assert PYTHON_ID in reconciled["queue_order"]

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
                            REVIEW_TS_ID,
                            "src/auth/session.ts",
                            detector="review",
                            kind="review_defect",
                            origin="review_import",
                        )
                    }
                )
            },
            queue_ids=[REVIEW_TS_ID, REVIEW_DEAD_ID, PYTHON_ID],
        )
        assert REVIEW_TS_ID in reconciled["queue_order"]
        assert REVIEW_TS_ID not in reconciled["superseded"]
        assert REVIEW_DEAD_ID not in reconciled["queue_order"]
        assert REVIEW_DEAD_ID in reconciled["superseded"]

    def test_force_rescan_unreadable_sibling_left_in_place(
        self, tmp_path: Path
    ) -> None:
        """Force-rescan fails closed on an unreadable sibling end to end.

        The file is preserved byte-identical (never merged or rotated),
        review ids absent from the scanned document may belong only to
        the unreadable sibling so they stay queued and untombstoned, and
        ids the scanned document owns reconcile normally.
        """
        reconciled = _reconcile_after_python_scan(
            tmp_path,
            force_rescan=True,
            python_issues={PYTHON_ID: _scan_work_item(PYTHON_ID, "src/app.py")},
            sibling_documents={"typescript": "{ this is not json"},
            queue_ids=[REVIEW_TS_ID, REVIEW_DEAD_ID, PYTHON_ID],
        )
        sibling = tmp_path / ".amussis" / "state-typescript.json"
        assert sibling.read_text(encoding="utf-8") == "{ this is not json"
        assert not sibling.with_name("state-typescript.json.bak").exists()
        assert REVIEW_TS_ID in reconciled["queue_order"]
        assert REVIEW_DEAD_ID in reconciled["queue_order"]
        assert REVIEW_TS_ID not in reconciled["superseded"]
        assert REVIEW_DEAD_ID not in reconciled["superseded"]
        assert PYTHON_ID in reconciled["queue_order"]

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
        assert reconciled["skipped"][TYPESCRIPT_ID]["kind"] == "false_positive"
        assert TYPESCRIPT_ID not in reconciled["superseded"]

    def test_unreadable_sibling_left_in_place_with_durable_skip_and_tombstone(
        self, tmp_path: Path
    ) -> None:
        """A durable skip and tombstone for an id only an unreadable sibling
        could own survive the reconcile untouched.

        The sibling file is preserved byte-identical at load, the durable
        skip stays inert (the id may be alive elsewhere), and the
        tombstone clears on that possibly-alive evidence.
        """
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
        sibling = tmp_path / ".amussis" / "state-typescript.json"
        assert sibling.read_text(encoding="utf-8") == "{ this is not json"
        assert not sibling.with_name("state-typescript.json.bak").exists()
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
        assert DEAD_ID not in reconciled["skipped"]
        assert DEAD_ID in reconciled["superseded"]
