"""W65-D regression: the version ladder must RENAME legacy triage ids, not drop them.

The epic triage record has two container eras: v5 payloads stored it under
``epic_synthesis_meta`` (writer shape: ``synthesized_ids``, ``last_run``,
``version``, ``dismissed_ids``, ``finding_snapshot_hash``, ``strategy_summary``,
``trigger``), and during the v5->v6 window a payload could carry the record
under ``epic_triage_meta`` with the legacy alias names still inside. The
ladder must rename the aliases onto the canonical names — dropping them
silently re-runs triage over already-dispositioned issues — and when BOTH
container eras are present it must fold them instead of letting one
overwrite the other.

Merge rule (implemented in ``schema/helpers._merge_epic_triage_meta``):
``epic_triage_meta`` is canonical and wins conflicts; ``triaged_ids`` and
``triage_stages`` union (canonical entries first, then legacy-only entries
in legacy order, de-duplicated); every other legacy key promotes only into
an absent/``None`` canonical slot; both sides have their aliases renamed
before the fold.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from amussis.engine._plan.policy.stale import compute_new_issue_ids
from amussis.engine._plan.schema.normalize import ensure_container_types
from amussis.engine._plan.schema.version_upgrades import (
    migrate_synthesis_to_triage,
    upgrade_plan_to_v7,
)
from amussis.engine.plan_state import load_plan


def _plan_payload(**extra: Any) -> dict[str, Any]:
    """A minimal legacy plan skeleton; the ladder repairs missing containers."""
    plan: dict[str, Any] = {
        "version": 5,
        "queue_order": ["r1"],
        "deferred": [],
        "skipped": {},
        "clusters": {},
        "epic_triage_meta": {},
    }
    plan.update(extra)
    return plan


def _v5_synthesis_meta() -> dict[str, Any]:
    """The record the v5 writer persisted under ``epic_synthesis_meta``."""
    return {
        "synthesized_ids": ["r1", "r2"],
        "last_run": "2026-01-05T10:00:00+00:00",
        "version": 5,
        "dismissed_ids": ["r3"],
        "finding_snapshot_hash": "abc12345",
        "strategy_summary": "focus on error handling",
        "trigger": "manual",
    }


def test_triage_container_with_legacy_aliases_keeps_the_baseline() -> None:
    """A pre-v6 payload whose meta lives under ``epic_triage_meta`` with the
    legacy alias names must come out of the upgrade with the ids RENAMED to
    ``triaged_ids``, none lost."""
    plan = _plan_payload(
        version=6,
        epic_triage_meta={
            "synthesized_ids": ["r1", "r2", "r5"],
            "synthesis_stages": {"observe": {}, "reflect": {}},
        },
    )

    upgrade_plan_to_v7(plan)

    meta = plan["epic_triage_meta"]
    assert meta["triaged_ids"] == ["r1", "r2", "r5"]
    assert meta["triage_stages"] == {"observe": {}, "reflect": {}}
    assert "synthesized_ids" not in meta
    assert "synthesis_stages" not in meta


def test_stray_legacy_alias_on_a_current_plan_is_renamed_not_dropped() -> None:
    """A v7-era plan whose canonical meta still carries ``synthesized_ids``
    (the alias the container normalizer leaves for the ladder) keeps the
    baseline under ``triaged_ids``."""
    plan = _plan_payload(
        version=7,
        epic_triage_meta={"synthesized_ids": ["r9"]},
    )

    upgrade_plan_to_v7(plan)

    assert plan["epic_triage_meta"]["triaged_ids"] == ["r9"]
    assert "synthesized_ids" not in plan["epic_triage_meta"]


def test_synthesis_only_payload_upgrades_with_the_full_record() -> None:
    """The v5-only path keeps working: every field of the writer record lands
    under ``epic_triage_meta`` with aliases renamed."""
    plan = _plan_payload(epic_synthesis_meta=_v5_synthesis_meta())

    upgrade_plan_to_v7(plan)

    assert "epic_synthesis_meta" not in plan
    meta = plan["epic_triage_meta"]
    assert meta["triaged_ids"] == ["r1", "r2"]
    assert meta["last_run"] == "2026-01-05T10:00:00+00:00"
    assert meta["dismissed_ids"] == ["r3"]
    assert meta["issue_snapshot_hash"] == "abc12345"
    assert meta["strategy_summary"] == "focus on error handling"
    assert meta["trigger"] == "manual"
    assert "synthesized_ids" not in meta
    assert "synthesis_stages" not in meta
    assert "finding_snapshot_hash" not in meta


def test_both_meta_containers_merge_without_losing_either_side() -> None:
    """When both eras are present the containers fold: the id and stage
    baselines union, canonical snapshot fields win, legacy-only fields
    survive."""
    plan = _plan_payload(
        epic_triage_meta={
            "triaged_ids": ["r1", "r4"],
            "triage_stages": {"observe": {}, "reflect": {}},
            "last_run": "2026-02-01T09:00:00+00:00",
            "issue_snapshot_hash": "canonical-hash",
        },
        epic_synthesis_meta={
            "synthesized_ids": ["r2", "r1", "r5"],
            "synthesis_stages": {"reflect": {}, "organize": {}},
            "last_run": "2026-01-05T10:00:00+00:00",
            "finding_snapshot_hash": "legacy-hash",
            "strategy_summary": "focus on error handling",
            "trigger": "manual",
            "dismissed_ids": ["r3"],
        },
    )

    upgrade_plan_to_v7(plan)

    assert "epic_synthesis_meta" not in plan
    meta = plan["epic_triage_meta"]
    # Union: canonical entries first, then legacy-only entries in legacy
    # order, de-duplicated — nothing from either side is lost.
    assert meta["triaged_ids"] == ["r1", "r4", "r2", "r5"]
    assert meta["triage_stages"] == {
        "observe": {},
        "reflect": {},
        "organize": {},
    }
    # Canonical snapshot fields win over the legacy era.
    assert meta["last_run"] == "2026-02-01T09:00:00+00:00"
    assert meta["issue_snapshot_hash"] == "canonical-hash"
    # Legacy-only fields survive the fold.
    assert meta["strategy_summary"] == "focus on error handling"
    assert meta["trigger"] == "manual"
    assert meta["dismissed_ids"] == ["r3"]
    # No alias survives the merge.
    for alias in ("synthesized_ids", "synthesis_stages", "finding_snapshot_hash"):
        assert alias not in meta


def test_meta_merge_is_deterministic() -> None:
    """The same legacy payload upgrades to the identical meta every run."""
    payload = _plan_payload(
        epic_triage_meta={"triaged_ids": ["r1"], "triage_stages": {"observe": {}}},
        epic_synthesis_meta={
            "synthesized_ids": ["r2", "r1"],
            "synthesis_stages": {"organize": {}},
            "trigger": "manual",
        },
    )

    first: dict[str, Any] = copy.deepcopy(payload)
    second: dict[str, Any] = copy.deepcopy(payload)
    upgrade_plan_to_v7(first)
    upgrade_plan_to_v7(second)

    assert first["epic_triage_meta"] == second["epic_triage_meta"]


def test_payload_without_legacy_keys_leaves_the_baseline_untouched() -> None:
    """A v5 payload with no synthesis artifacts upgrades with an empty meta;
    a current payload with a canonical baseline is not modified at all."""
    plan = _plan_payload()
    upgrade_plan_to_v7(plan)
    assert plan["epic_triage_meta"] == {}
    assert plan["version"] == 7

    current = _plan_payload(
        version=7,
        epic_triage_meta={
            "triaged_ids": ["r1", "r2"],
            "triage_stages": {"observe": {}},
            "last_run": "2026-02-01T09:00:00+00:00",
        },
    )
    changed = upgrade_plan_to_v7(current)
    assert changed is False
    assert current["epic_triage_meta"] == {
        "triaged_ids": ["r1", "r2"],
        "triage_stages": {"observe": {}},
        "last_run": "2026-02-01T09:00:00+00:00",
    }


def test_corrupt_legacy_meta_never_replaces_the_canonical_record() -> None:
    """A non-dict ``epic_synthesis_meta`` is corruption: it contributes
    nothing and never clobbers the canonical record."""
    plan = _plan_payload(
        epic_triage_meta={"triaged_ids": ["r1"]},
        epic_synthesis_meta="corrupt",
    )

    upgrade_plan_to_v7(plan)

    assert plan["epic_triage_meta"] == {"triaged_ids": ["r1"]}
    assert "epic_synthesis_meta" not in plan


def test_bare_synthesis_migration_folds_both_eras_including_the_hash_alias() -> None:
    """Direct callers of ``migrate_synthesis_to_triage`` (no container repair
    in front) get the same fold: aliases renamed on both sides, baselines
    unioned, snapshot hash promoted into the canonical slot."""
    plan = {
        "queue_order": ["synthesis::r1"],
        "skipped": {},
        "clusters": {},
        "epic_triage_meta": {
            "triaged_ids": ["r1"],
            "triage_stages": {"observe": {}},
        },
        "epic_synthesis_meta": {
            "synthesized_ids": ["r2"],
            "synthesis_stages": {"reflect": {}},
            "finding_snapshot_hash": "abc12345",
        },
    }

    migrate_synthesis_to_triage(plan)

    meta = plan["epic_triage_meta"]
    assert meta["triaged_ids"] == ["r1", "r2"]
    assert meta["triage_stages"] == {"observe": {}, "reflect": {}}
    assert meta["issue_snapshot_hash"] == "abc12345"
    for alias in ("synthesized_ids", "synthesis_stages", "finding_snapshot_hash"):
        assert alias not in meta


# ---------------------------------------------------------------------------
# A corrupt legacy container must not reach the canonical record
#
# The fold runs AFTER the normalizer's last pass, so a legacy value the
# normalizer would have rejected used to land in the canonical container
# unchecked: ``dismissed_ids: "garbage"`` reached ``triage/prompt.py``,
# which iterates the container raw (one entry per character), and
# ``active_triage_issue_ids: 42`` reached the readers that hash it
# (``set(42)`` raises ``TypeError``).
# ---------------------------------------------------------------------------


def _load_payload(tmp_path, payload: dict[str, Any]) -> dict[str, Any]:
    """Write a plan payload and load it through the real load path."""
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(payload))
    return load_plan(path)


def _state() -> dict[str, Any]:
    """A state with one open objective item and no review item."""
    return {
        "issues": {
            "objective::a.py::thing": {
                "status": "open",
                "detector": "objective",
                "file": "a.py",
                "summary": "objective item",
            }
        },
        "scan_count": 1,
    }


def test_a_corrupt_legacy_dismissed_ids_never_reaches_the_canonical_record(
    tmp_path,
) -> None:
    """A legacy ``dismissed_ids`` that is not a list folds in as ``[]``.

    ``triage/prompt.py`` iterates ``dismissed_ids`` raw, so a string folds
    in as one entry per character — the corrupt value must never reach the
    canonical record.
    """
    plan = _load_payload(
        tmp_path,
        {
            "version": 8,
            "epic_triage_meta": {},
            "epic_synthesis_meta": {"dismissed_ids": "garbage"},
        },
    )

    meta = plan["epic_triage_meta"]
    assert meta["dismissed_ids"] == []
    # The corrupt value is gone from the payload, not merely shadowed.
    assert "garbage" not in json.dumps(plan)
    # Nothing corrupt survived the ladder: the repair authority has nothing
    # left to repair, so no ``epic_triage_meta[dismissed_ids]`` repair was
    # needed here.
    report = ensure_container_types(plan)
    assert not report.changed()
    assert "epic_triage_meta[dismissed_ids]" not in report.replaced


def test_a_corrupt_legacy_active_scope_never_breaks_the_set_readers(
    tmp_path,
) -> None:
    """The readers hash these containers raw, so ``set(42)`` must never be
    reachable from a legacy container."""
    plan = _load_payload(
        tmp_path,
        {
            "version": 8,
            "epic_triage_meta": {},
            "epic_synthesis_meta": {"active_triage_issue_ids": 42},
        },
    )

    meta = plan["epic_triage_meta"]
    assert meta["active_triage_issue_ids"] == []
    assert set(meta.get("active_triage_issue_ids", [])) == set()
    assert set(meta.get("triaged_ids", [])) == set()
    assert list(meta.get("dismissed_ids", [])) == []
    # A real reader survives the upgraded plan.
    assert compute_new_issue_ids(plan, _state()) == set()


def test_the_repair_authority_records_the_shape_it_replaces() -> None:
    """The contrast case: a corrupt container IN the canonical record is
    replaced, and the replacement is recorded under
    ``epic_triage_meta[<key>]`` — the key style the load path reports."""
    report = ensure_container_types(
        {"epic_triage_meta": {"dismissed_ids": "garbage"}}
    )

    assert report.changed()
    assert "epic_triage_meta[dismissed_ids]" in report.replaced


def test_a_corrupt_legacy_alias_never_surfaces_as_a_corrupt_triaged_ids(
    tmp_path,
) -> None:
    """``synthesized_ids`` is renamed to ``triaged_ids``: a corrupt legacy
    alias must be dropped, not renamed into the canonical container."""
    plan = _load_payload(
        tmp_path,
        {
            "version": 8,
            "epic_triage_meta": {},
            "epic_synthesis_meta": {"synthesized_ids": "garbage"},
        },
    )

    meta = plan["epic_triage_meta"]
    assert meta.get("triaged_ids", []) == []
    assert "garbage" not in json.dumps(plan)
    report = ensure_container_types(plan)
    assert not report.changed()


def test_a_legacy_alias_baseline_survives_the_real_load_path(tmp_path) -> None:
    """The rename is baseline-preserving through the production entry: the
    ids the legacy record already triaged are still triaged after the load."""
    plan = _load_payload(
        tmp_path,
        {
            "version": 5,
            "queue_order": ["r1"],
            "epic_triage_meta": {},
            "epic_synthesis_meta": {"synthesized_ids": ["r1", "r2"]},
        },
    )

    assert plan["epic_triage_meta"]["triaged_ids"] == ["r1", "r2"]
    assert "synthesized_ids" not in plan["epic_triage_meta"]
