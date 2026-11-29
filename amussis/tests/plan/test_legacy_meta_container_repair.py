"""A corrupt pre-v6 triage container must not vanish silently.

The ladder folds ``epic_synthesis_meta`` into ``epic_triage_meta`` AFTER the
load path's normalizer pass, and the repair the ladder performs there is not
reported to the load path. So a corrupt legacy container used to be replaced
with ``[]`` with no warning and no pre-repair copy — the user's data was
simply gone. The normalizer now guards both containers, so the load records
the repair, warns, and keeps the original bytes beside the plan.
"""

import json

import pytest

from amussis.base.repair import RepairReport, discarded_shape
from amussis.engine._plan.schema.normalize import (
    ensure_container_types,
    normalize_cluster_defaults,
)
from amussis.engine._plan.schema.version_upgrades import (
    migrate_synthesis_to_triage,
)
from amussis.engine.plan_state import load_plan

#: The id-list keys the legacy (pre-v6) container can carry.
LEGACY_META_ID_LIST_KEYS = (
    "synthesized_ids",
    "dismissed_ids",
    "active_triage_issue_ids",
    "undispositioned_issue_ids",
)

#: Shapes a hand-edited or truncated payload can leave behind.
CORRUPT_CONTAINERS = (
    pytest.param(None, id="null"),
    pytest.param(42, id="number"),
    pytest.param("review::a.py::x", id="string"),
    pytest.param({"review::a.py::x": True}, id="object"),
)

#: The same shapes minus ``object``: where the valid type *is* a mapping (the
#: top-level legacy meta and both stage-map spellings), a dict is the
#: structurally correct container, so it is not a repair case. The positive
#: half -- a dict at each of those three levels is untouched and unreported --
#: is pinned by ``test_mapping_shaped_containers_are_valid_and_not_reported``
#: rather than skipped inside the corrupt-shape parameters. An id-list key is
#: still a list: a dict there is corrupt, and that stays in the full set.
NON_DICT_CORRUPT_CONTAINERS = CORRUPT_CONTAINERS[:3]


def _write(path, payload: dict) -> None:
    path.write_text(json.dumps(payload))


# ---------------------------------------------------------------------------
# The normalizer repairs the legacy container and records it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("corrupt", CORRUPT_CONTAINERS)
def test_a_corrupt_legacy_container_is_replaced_and_reported(corrupt) -> None:
    """The container becomes ``[]`` and the replacement is recorded."""
    plan = {"epic_synthesis_meta": {"dismissed_ids": corrupt}}

    report = ensure_container_types(plan)

    assert plan["epic_synthesis_meta"]["dismissed_ids"] == []
    assert (
        report.replaced["epic_synthesis_meta[dismissed_ids]"]
        == discarded_shape(corrupt)
    )
    assert report.changed()
    assert "epic_synthesis_meta[dismissed_ids]" in report.summary()


@pytest.mark.parametrize("key", LEGACY_META_ID_LIST_KEYS)
def test_every_legacy_id_list_container_is_guarded(key) -> None:
    """Each id-list container under the legacy meta is guarded."""
    plan = {"epic_synthesis_meta": {key: "corrupt"}}

    report = ensure_container_types(plan)

    assert plan["epic_synthesis_meta"][key] == []
    assert f"epic_synthesis_meta[{key}]" in report.replaced


def test_a_valid_legacy_container_is_untouched_and_not_reported() -> None:
    """A healthy legacy list is neither rewritten nor reported."""
    plan = {"epic_synthesis_meta": {"dismissed_ids": ["review::a.py::x"]}}

    report = ensure_container_types(plan)

    assert plan["epic_synthesis_meta"]["dismissed_ids"] == ["review::a.py::x"]
    assert "epic_synthesis_meta[dismissed_ids]" not in report.replaced
    assert not report.changed()


# ---------------------------------------------------------------------------
# The load boundary makes the loss visible
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("corrupt", CORRUPT_CONTAINERS)
def test_a_corrupt_legacy_container_loads_and_the_repair_is_visible(
    tmp_path, capsys, corrupt
) -> None:
    """The plan loads, the user is told, and the original bytes are kept."""
    path = tmp_path / "plan.json"
    _write(
        path,
        {"version": 6, "epic_synthesis_meta": {"dismissed_ids": corrupt}},
    )

    plan = load_plan(path)

    stderr = capsys.readouterr().err
    assert "repaired" in stderr.lower()
    assert "dismissed_ids" in stderr
    # The pre-repair bytes are preserved beside the plan.
    assert len(list(tmp_path.glob("plan.json.corrupted*"))) == 1
    # The corrupt value is gone from the loaded plan.
    assert plan["epic_triage_meta"]["dismissed_ids"] == []


def test_a_valid_legacy_container_loads_without_a_repair_warning(
    tmp_path, capsys
) -> None:
    """A healthy legacy plan is neither rewritten nor reported."""
    path = tmp_path / "plan.json"
    _write(
        path,
        {"version": 6, "epic_synthesis_meta": {"synthesized_ids": ["review::a.py::x"]}},
    )

    plan = load_plan(path)

    assert plan["epic_triage_meta"]["triaged_ids"] == ["review::a.py::x"]
    assert "repaired" not in capsys.readouterr().err.lower()
    assert not list(tmp_path.glob("plan.json.corrupted*"))


# ---------------------------------------------------------------------------
# S2 — a hostile cluster name must not reach stderr/logs through report keys
# ---------------------------------------------------------------------------

#: A repo-controlled cluster name carrying a newline and an ANSI escape: the
#: sort of payload that forges terminal output when echoed raw.
HOSTILE_CLUSTER_NAME = "evil\nname\x1b[31m"


def test_a_hostile_cluster_name_is_sanitized_in_report_keys() -> None:
    """The repair report embeds the cluster name; it must be control-free."""
    from amussis.engine._plan.schema.normalize import normalize_cluster_defaults

    plan = {
        "clusters": {
            HOSTILE_CLUSTER_NAME: {
                "issue_ids": "corrupt",
                "action_steps": [1, {"title": "ok"}],
            }
        }
    }

    report = RepairReport()
    normalize_cluster_defaults(plan, report=report)

    keys = list(report.replaced) + list(report.dropped)
    assert any("issue_ids" in key for key in keys)
    assert any("action_steps" in key for key in keys)
    for key in keys:
        assert "\x1b" not in key
        assert "\n" not in key
    summary = report.summary()
    assert "\x1b" not in summary
    assert summary.count("\n") == 0


def test_a_hostile_cluster_name_repair_warns_without_control_chars(
    tmp_path, capsys
) -> None:
    """The load-time repair warning must not echo terminal control codes."""
    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "clusters": {HOSTILE_CLUSTER_NAME: {"issue_ids": "corrupt"}},
        },
    )

    load_plan(path)

    stderr = capsys.readouterr().err
    assert "repaired" in stderr.lower()
    assert "\x1b" not in stderr
    assert "evil\nname" not in stderr


# ---------------------------------------------------------------------------
# S3 — a non-dict top-level ``epic_synthesis_meta`` must be dropped loudly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("corrupt", NON_DICT_CORRUPT_CONTAINERS)
def test_a_non_dict_top_level_legacy_meta_is_replaced_and_reported(corrupt) -> None:
    """``{"epic_synthesis_meta": corrupt}`` is a recorded repair, not a
    silent discard by the ladder's fold."""
    plan = {"epic_synthesis_meta": corrupt}

    report = ensure_container_types(plan)

    assert plan["epic_synthesis_meta"] == {}
    assert report.replaced["epic_synthesis_meta"] == discarded_shape(corrupt)
    assert "epic_synthesis_meta" in report.summary()


def test_a_non_dict_top_level_legacy_meta_loads_with_a_warning(
    tmp_path, capsys
) -> None:
    """The load path warns and quarantines, like the canonical container."""
    path = tmp_path / "plan.json"
    _write(path, {"version": 6, "epic_synthesis_meta": 42})

    plan = load_plan(path)

    stderr = capsys.readouterr().err
    assert "repaired" in stderr.lower()
    assert "epic_synthesis_meta" in stderr
    assert len(list(tmp_path.glob("plan.json.corrupted*"))) == 1
    assert "epic_synthesis_meta" not in plan
    # The legacy container is not the protection record: no fail-closed marker.
    assert "epic_triage_meta_corrupt" not in plan


# ---------------------------------------------------------------------------
# N1 — the fold's container shapes are guarded and its repairs are recorded
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("corrupt", NON_DICT_CORRUPT_CONTAINERS)
def test_a_corrupt_canonical_stage_map_container_is_repaired_and_reported(
    corrupt,
) -> None:
    """``triage_stages`` is a container the readers index raw; a non-dict one
    must be repaired and recorded like the id lists."""
    plan = {"epic_triage_meta": {"triage_stages": corrupt}}

    report = ensure_container_types(plan)

    assert plan["epic_triage_meta"]["triage_stages"] == {}
    assert (
        report.replaced["epic_triage_meta[triage_stages]"]
        == discarded_shape(corrupt)
    )


@pytest.mark.parametrize("corrupt", NON_DICT_CORRUPT_CONTAINERS)
def test_a_corrupt_legacy_stage_map_container_is_repaired_and_reported(
    corrupt,
) -> None:
    """The legacy spelling ``synthesis_stages`` is guarded under both eras'
    names, exactly like ``synthesized_ids``."""
    plan = {"epic_synthesis_meta": {"synthesis_stages": corrupt}}

    report = ensure_container_types(plan)

    assert plan["epic_synthesis_meta"]["synthesis_stages"] == {}
    assert (
        report.replaced["epic_synthesis_meta[synthesis_stages]"]
        == discarded_shape(corrupt)
    )


def test_mapping_shaped_containers_are_valid_and_not_reported() -> None:
    """A dict is the shape these three containers are supposed to have.

    The repaired-path parameters above carry only the non-dict shapes for the
    top-level legacy meta and both stage-map spellings; this is the positive
    half they deliberately exclude. A mapping at any of those levels is left
    byte-for-byte and records no repair.
    """
    plan = {
        "epic_synthesis_meta": {
            "triage_stages": {"observe": {"report": "x"}},
            "synthesis_stages": {"observe": {"report": "y"}},
        },
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "z"}}},
    }

    report = ensure_container_types(plan)

    assert plan["epic_synthesis_meta"] == {
        "triage_stages": {"observe": {"report": "x"}},
        "synthesis_stages": {"observe": {"report": "y"}},
    }
    assert plan["epic_triage_meta"] == {
        "triage_stages": {"observe": {"report": "z"}},
    }
    assert not report.changed()


def test_the_fold_reports_repairs_when_given_a_report() -> None:
    """Repairs the fold performs — on containers no normalizer pass ran
    over — land in the caller's report.

    ``upgrade_plan_to_v8`` runs ``ensure_container_types`` BEFORE the fold,
    so through the load path every guarded ``epic_synthesis_meta`` key
    arrives already repaired and only the pre-pass's record appears. Direct
    ladder callers that skip the pre-pass still fold a corrupt legacy
    container, and the substitutions the fold performs must be recorded,
    not absorbed. ``triage_stages`` exercises the union path and
    ``dismissed_ids`` the promote path — one record each pins both.
    """
    report = RepairReport()
    # A legacy meta that passes the pre-pass shape-guard (it is a dict) but
    # whose guarded values are corrupt.
    plan = {
        "epic_synthesis_meta": {
            "triage_stages": "corrupt",
            "dismissed_ids": "corrupt",
        },
        "epic_triage_meta": {},
    }

    migrate_synthesis_to_triage(plan, report=report)

    meta = plan["epic_triage_meta"]
    assert "epic_synthesis_meta" not in plan
    assert meta["dismissed_ids"] == []
    # A corrupt union side contributes nothing: the fold must not write a
    # shape the readers cannot index, and the loss is recorded.
    assert "triage_stages" not in meta
    assert (
        report.replaced["epic_synthesis_meta[triage_stages]"]
        == discarded_shape("corrupt")
    )
    assert (
        report.replaced["epic_synthesis_meta[dismissed_ids]"]
        == discarded_shape("corrupt")
    )


def test_a_corrupt_triage_stages_loads_with_a_warning(tmp_path, capsys) -> None:
    """A stage-map repair through the load path warns like every other."""
    path = tmp_path / "plan.json"
    _write(
        path,
        {"version": 8, "epic_triage_meta": {"triage_stages": "corrupt"}},
    )

    load_plan(path)

    stderr = capsys.readouterr().err
    assert "repaired" in stderr.lower()
    assert "triage_stages" in stderr
    assert len(list(tmp_path.glob("plan.json.corrupted*"))) == 1


def test_a_renamed_legacy_key_repair_is_recorded_not_silent(
    tmp_path, capsys
) -> None:
    """``uncommitted_findings`` is renamed into ``uncommitted_issues`` inside
    ``ensure_container_types`` AFTER the container guard ran, so the corrupt
    value used to reach the ladder unrecorded. The normalizer re-checks the
    landing slot after the rename, recording the repair in the load
    pre-pass."""
    path = tmp_path / "plan.json"
    _write(path, {"version": 8, "uncommitted_findings": "junk"})

    plan = load_plan(path)

    stderr = capsys.readouterr().err
    assert "repaired" in stderr.lower()
    assert "uncommitted_issues" in stderr
    assert plan["uncommitted_issues"] == []
    assert len(list(tmp_path.glob("plan.json.corrupted*"))) == 1
