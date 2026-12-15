"""The persisted scan-metadata contract must not advertise unwritten flags.

``ScanMetadataModel`` declared ``inventory_available`` and
``metrics_available``, but nothing ever wrote them: availability is derived
from ``source`` by ``scan_inventory_available``/``scan_metrics_available``.
A consumer reading the declared flags would see ``None`` for every real scan.
"""

from __future__ import annotations

from amussis.engine.contracts.state_reads import (
    scan_inventory_available,
    scan_metadata_by_lang,
    scan_metrics_available,
    scan_profile_of,
    subjective_synthesis_suppressed,
)
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.schema import ensure_state_defaults
from amussis.engine.contracts.state_types import ScanMetadataModel
from amussis.state import empty_state


def test_scan_metadata_model_does_not_promise_unwritten_availability_flags() -> None:
    assert "inventory_available" not in ScanMetadataModel.__annotations__
    assert "metrics_available" not in ScanMetadataModel.__annotations__


def test_legacy_availability_flags_are_dropped_and_predicates_stay_authoritative() -> None:
    state = {
        "last_scan": "2026-04-01T00:00:00+00:00",
        "scan_metadata": {
            "source": "scan",
            "inventory_available": False,
            "metrics_available": False,
        },
    }

    ensure_state_defaults(state)

    # v5: the legacy top-level ``last_scan`` folds into the per-language
    # entry (no language evidence on this document -> ``unknown``); the
    # unwritten availability flags stay dropped.
    assert state["scan_metadata"] == {
        "source": "scan",
        "unknown": {
            "scan_path": None,
            "last_scan": "2026-04-01T00:00:00+00:00",
            "scan_count": 0,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }
    assert "last_scan" not in state
    assert scan_inventory_available(state) is True
    assert scan_metrics_available(state) is True


def _profile_state(entries: dict) -> dict:
    return {"scan_metadata": {"source": "scan", **entries}}


def test_scan_profile_of_explicit_lang_wins_then_latest():
    state = _profile_state(
        {
            "python": {"scan_profile": "objective", "last_scan": "2026-01-01T00:00:00+00:00"},
            "go": {"scan_profile": "full", "last_scan": "2026-02-01T00:00:00+00:00"},
        }
    )
    assert scan_profile_of(state, "python") == "objective"
    assert scan_profile_of(state, "Go") == "full"
    assert scan_profile_of(state) == "full"


def test_scan_profile_of_singleton_and_marker_only_state():
    state = _profile_state({"python": {"scan_profile": "objective"}})
    assert scan_profile_of(state) == "objective"
    assert scan_profile_of(state, "python") == "objective"
    assert subjective_synthesis_suppressed(state) is True


def test_scan_profile_of_tie_unreadable_and_absent_read_as_none():
    tied = _profile_state(
        {
            "python": {"scan_profile": "objective", "last_scan": "2026-01-01T00:00:00+00:00"},
            "go": {"scan_profile": "ci", "last_scan": "2026-01-01T00:00:00+00:00"},
        }
    )
    assert scan_profile_of(tied) is None
    assert subjective_synthesis_suppressed(tied) is False
    assert scan_profile_of(_profile_state({"python": {"scan_profile": 42}})) is None
    assert scan_profile_of(_profile_state({"python": {"scan_profile": "bogus"}})) is None
    assert scan_profile_of({}) is None
    assert scan_profile_of(_profile_state({"python": {"profile": "ci"}})) == "ci"
    assert subjective_synthesis_suppressed(_profile_state({"python": {"scan_profile": "ci"}})) is True
    assert subjective_synthesis_suppressed(_profile_state({"python": {"scan_profile": "full"}})) is False


def test_scan_profile_survives_normalization():
    state = {
        "scan_metadata": {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00+00:00",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
                "scan_profile": "objective",
            },
        }
    }
    ensure_state_defaults(state)
    assert state["scan_metadata"]["python"]["scan_profile"] == "objective"
    assert scan_profile_of(state, "python") == "objective"


def test_boundary_scan_persists_profile_but_deferred_scan_leaves_it():
    state = empty_state()

    def _merge(profile: str, *, deferred: bool) -> None:
        merge_scan(
            state,
            [],
            MergeScanOptions(
                lang="python",
                scan_path=".",
                potentials={},
                deferred=deferred,
                scan_profile=profile,
            ),
        )

    _merge("full", deferred=False)
    assert scan_profile_of(state, "python") == "full"
    _merge("objective", deferred=True)
    assert scan_profile_of(state, "python") == "full"

    def _unscored(state: dict) -> None:
        state["dimension_scores"] = {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "checks": 1,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "naming_quality",
                        "placeholder": True,
                    }
                },
            }
        }
        state["subjective_assessments"] = {
            "naming_quality": {"score": 0.0, "placeholder": True}
        }

    from amussis.engine._work_queue.snapshot import build_queue_snapshot

    # The deferred objective scan does not change presentation: the full
    # boundary profile still governs, so initial review is presented.
    _unscored(state)
    assert build_queue_snapshot(state, plan=None).all_initial_review_items

    _merge("objective", deferred=False)
    assert scan_profile_of(state, "python") == "objective"
    assert subjective_synthesis_suppressed(state) is True
    _unscored(state)
    assert build_queue_snapshot(state, plan=None).all_initial_review_items == ()


def test_existing_entry_profile_survives_v4_fold_and_default_fold_creates_no_entry():
    state = {
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_metadata": {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2025-01-01T00:00:00+00:00",
                "scan_count": 2,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
                "scan_profile": "objective",
            },
        },
    }
    ensure_state_defaults(state)
    assert state["scan_metadata"]["python"]["scan_profile"] == "objective"
    assert scan_profile_of(state, "python") == "objective"

    empty_fold = {"scan_count": 0, "scan_metadata": {"source": "scan"}}
    ensure_state_defaults(empty_fold)
    assert scan_metadata_by_lang(empty_fold) == {}
    assert scan_profile_of(empty_fold) is None
