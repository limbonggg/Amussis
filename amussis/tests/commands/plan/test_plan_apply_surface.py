"""Surface tests for `plan apply` / `plan schema`.

These drive the REAL engine materializer through the facade
(``amussis.engine.plan_ops`` lazy exports) and the real
``plan_state_transaction`` door, against a seeded state+plan pair in
``tmp_path``. A fake is used for exactly one path — a materializer
that mutates then raises — to pin transaction rollback; its signature
mirrors the real
``apply_plan_payload(plan, payload, *, repo_root, state, target_strict)``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

import amussis.app.commands.plan.cmd as plan_cmd
import amussis.engine.plan_ops as plan_ops
from amussis import state as state_mod
from amussis.app.commands.plan.apply import cmd_plan_apply, cmd_plan_schema
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    PlanGateBlockedError,
    TargetOutsideProjectError,
    UsageError,
)
from amussis.cli import create_parser
from amussis.engine._state.schema import empty_state
from amussis.engine.plan_ops import MAX_PAYLOAD_BYTES, payload_schema_document
from amussis.engine.plan_state import empty_plan, load_plan, save_plan

QUEUE = (
    "detector::src/a.py::one",
    "detector::src/b.py::two",
    "detector::src/c.py::three",
)


def _seed(tmp_path: Path, *, queue: tuple[str, ...] = QUEUE) -> tuple[Path, Path]:
    """State (with work items for every queued id) + plan beside it."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state = empty_state()
    for issue_id in queue:
        state["work_items"][issue_id] = {
            "id": issue_id,
            "status": "open",
            "detector": "detector",
            "file": "src/a.py",
            "summary": f"defect {issue_id}",
            "confidence": "high",
            "tier": 3,
            "detail": {},
            "work_item_kind": "mechanical_defect",
            "origin": "scan",
            "reopen_count": 0,
        }
    state_file = state_dir / "state.json"
    plan = empty_plan()
    plan["queue_order"] = list(queue)
    state["plan"] = plan
    state_file.write_text(json.dumps(state), encoding="utf-8")
    plan_file = state_file
    save_plan(plan, plan_file)
    return state_file, plan_file


def _write_payload(tmp_path: Path, payload: object) -> Path:
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    return payload_file


def _apply_args(
    payload_file: Path, state_file: Path | None, *, dry_run: bool = False
):
    return argparse.Namespace(
        plan_action="apply",
        payload_file=str(payload_file),
        dry_run=dry_run,
        state=str(state_file) if state_file is not None else None,
        output=None,
        cluster_action=None,
    )


def _queue_payload(issue_id: str) -> dict:
    return {
        "schema_version": 1,
        "actions": [{"action": "queue", "ids": [issue_id], "position": "top"}],
    }


# --- wiring + parser surface ---------------------------------------------


def test_apply_and_schema_registered_with_handlers() -> None:
    assert plan_cmd._PLAN_ACTION_HANDLERS["apply"] is cmd_plan_apply
    assert plan_cmd._PLAN_ACTION_HANDLERS["schema"] is cmd_plan_schema


def test_parser_apply_positional_and_dry_run() -> None:
    parser = create_parser()
    args = parser.parse_args(["plan", "apply", "payload.json", "--dry-run"])
    assert args.plan_action == "apply"
    assert args.payload_file == "payload.json"
    assert args.dry_run is True

    plain = parser.parse_args(["plan", "apply", "payload.json"])
    assert plain.dry_run is False


def test_parser_apply_state_accepted_in_both_positions() -> None:
    parser = create_parser()
    leading = parser.parse_args(["plan", "--state", "s.json", "apply", "p.json"])
    trailing = parser.parse_args(["plan", "apply", "p.json", "--state", "s.json"])
    assert leading.state == trailing.state == "s.json"
    assert parser.parse_args(["plan", "apply", "p.json"]).state is None


def test_parser_apply_requires_payload_file(capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        create_parser().parse_args(["plan", "apply"])
    assert excinfo.value.code == 2
    assert "PAYLOAD_FILE" in capsys.readouterr().err


def test_parser_schema_takes_no_arguments() -> None:
    args = create_parser().parse_args(["plan", "schema"])
    assert args.plan_action == "schema"


# --- payload file reading -------------------------------------------------


def test_missing_payload_file_is_usage_error_naming_file(tmp_path: Path) -> None:
    state_file, _plan_file = _seed(tmp_path)
    missing = tmp_path / "nope.json"
    with pytest.raises(UsageError) as excinfo:
        cmd_plan_apply(_apply_args(missing, state_file))
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "nope.json" in excinfo.value.message


def test_bad_json_payload_is_usage_error_naming_file(tmp_path: Path) -> None:
    state_file, _plan_file = _seed(tmp_path)
    payload_file = tmp_path / "broken.json"
    payload_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(UsageError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file))
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "broken.json" in excinfo.value.message


def test_oversized_payload_file_is_usage_error_naming_limit(
    tmp_path: Path,
) -> None:
    state_file, _plan_file = _seed(tmp_path)
    payload_file = tmp_path / "huge.json"
    payload_file.write_bytes(b" " * (MAX_PAYLOAD_BYTES + 1))

    with pytest.raises(UsageError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file))

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "huge.json" in excinfo.value.message
    assert str(MAX_PAYLOAD_BYTES) in excinfo.value.message


def test_invalid_utf8_payload_is_usage_error_naming_file(tmp_path: Path) -> None:
    state_file, _plan_file = _seed(tmp_path)
    payload_file = tmp_path / "binary.json"
    payload_file.write_bytes(b"\xff\xfe")

    with pytest.raises(UsageError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file))

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "binary.json" in excinfo.value.message
    assert "UTF-8" in excinfo.value.message


# --- validation-first + exit mapping (real engine) ------------------------


def test_violations_name_all_and_persist_nothing(tmp_path: Path) -> None:
    state_file, plan_file = _seed(tmp_path)
    before = plan_file.read_bytes()
    payload_file = _write_payload(
        tmp_path,
        {
            "schema_version": 99,
            "actions": [
                {"action": "explode", "ids": [QUEUE[0]]},
                {"action": "queue", "ids": [], "position": "top"},
            ],
        },
    )
    with pytest.raises(UsageError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file))
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "schema_version" in excinfo.value.message
    assert "explode" in excinfo.value.message
    assert plan_file.read_bytes() == before


def test_unknown_plan_id_is_usage_error_and_persists_nothing(
    tmp_path: Path, set_project_root
) -> None:
    state_file, plan_file = _seed(tmp_path)
    before = plan_file.read_bytes()
    payload_file = _write_payload(
        tmp_path, _queue_payload("detector::src/z.py::gone")
    )
    with pytest.raises(UsageError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file))
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "detector::src/z.py::gone" in excinfo.value.message
    assert plan_file.read_bytes() == before


def test_dry_run_on_corrupt_state_documents_loader_quarantine(
    tmp_path: Path, set_project_root, capsys
) -> None:
    """Dry-run writes no state or plan, but the loader may preserve a
    corrupt primary under its quarantine name (documented in plan schema)."""
    state_file, plan_file = _seed(tmp_path)
    state_file.write_text("{broken", encoding="utf-8")
    payload_file = _write_payload(tmp_path, _queue_payload(QUEUE[0]))

    cmd_plan_apply(_apply_args(payload_file, state_file, dry_run=True))
    capsys.readouterr()

    assert (state_file.parent / "state.json.corrupted").exists()
    assert state_file.read_text(encoding="utf-8") == "{broken"
    assert load_plan(plan_file)["queue_order"] == list(QUEUE)


def test_synthetic_id_is_blocked_exit3_and_persists_nothing(
    tmp_path: Path, set_project_root
) -> None:
    queue = ("triage::organize", *QUEUE)
    state_file, plan_file = _seed(tmp_path, queue=queue)
    before = plan_file.read_bytes()
    payload_file = _write_payload(tmp_path, _queue_payload("triage::organize"))
    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file))
    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert plan_file.read_bytes() == before


def test_raising_materializer_rolls_back_transaction(
    monkeypatch, tmp_path: Path, set_project_root
) -> None:
    """A fake that mutates then raises: the door persists nothing.

    Also pins the surface's side of the engine contract: explicit
    ``repo_root`` from ``get_project_root()`` plus state/target supplied
    together (so the engine's single reconcile runs).
    """
    state_file, plan_file = _seed(tmp_path)
    before = plan_file.read_bytes()
    seen: dict = {}

    def fake_apply(plan, payload, *, repo_root, state=None, target_strict=None):
        seen["repo_root"] = repo_root
        seen["state"] = state
        seen["target_strict"] = target_strict
        plan["queue_order"] = list(reversed(plan["queue_order"]))
        raise PlanGateBlockedError("injected refusal after mutation")

    monkeypatch.setattr(plan_ops, "apply_plan_payload", fake_apply, raising=True)
    payload_file = _write_payload(tmp_path, _queue_payload(QUEUE[2]))

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file))

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert seen["repo_root"] == tmp_path
    assert seen["state"] is not None
    assert isinstance(seen["target_strict"], float)
    assert plan_file.read_bytes() == before


# --- dry run + real apply (real engine) ------------------------------------


def test_dry_run_emits_summary_and_persists_nothing(
    tmp_path: Path, set_project_root, capsys
) -> None:
    state_file, plan_file = _seed(tmp_path)
    before = plan_file.read_bytes()
    payload_file = _write_payload(tmp_path, _queue_payload(QUEUE[2]))

    cmd_plan_apply(_apply_args(payload_file, state_file, dry_run=True))

    captured = capsys.readouterr()
    document = json.loads(captured.out)
    assert document["applied"] == 1
    assert document["actions"] == {"cluster": 0, "defer": 0, "queue": 1}
    assert document["dry_run"] is True
    assert "(dry run" in captured.err
    assert plan_file.read_bytes() == before
    assert load_plan(plan_file)["queue_order"] == list(QUEUE)


def test_real_apply_queue_persists_and_emits_summary(
    tmp_path: Path, set_project_root, capsys
) -> None:
    state_file, plan_file = _seed(tmp_path)
    payload_file = _write_payload(tmp_path, _queue_payload(QUEUE[2]))

    cmd_plan_apply(_apply_args(payload_file, state_file))

    document = json.loads(capsys.readouterr().out)
    assert document == {
        "applied": 1,
        "actions": {"cluster": 0, "defer": 0, "queue": 1},
    }
    assert load_plan(plan_file)["queue_order"][0] == QUEUE[2]


def test_real_apply_defer_and_cluster_persist(
    tmp_path: Path, set_project_root, capsys
) -> None:
    state_file, plan_file = _seed(tmp_path)
    payload_file = _write_payload(
        tmp_path,
        {
            "schema_version": 1,
            "actions": [
                {
                    "action": "cluster",
                    "ids": [QUEUE[0], QUEUE[1]],
                    "cluster": "fix-batch",
                },
                {"action": "defer", "ids": [QUEUE[2]]},
            ],
        },
    )

    cmd_plan_apply(_apply_args(payload_file, state_file))

    document = json.loads(capsys.readouterr().out)
    assert document["applied"] == 2
    assert document["actions"] == {"cluster": 1, "defer": 1, "queue": 0}
    plan = load_plan(plan_file)
    # Defer parks the id out of the queue; the reconcile that runs in the
    # same transaction normalizes the deferred park into a temporary skip
    # (the existing lifecycle — temporary skips resurface, they do not
    # complete the item).
    assert QUEUE[2] not in plan["queue_order"]
    assert QUEUE[2] not in plan["deferred"]
    assert plan["skipped"][QUEUE[2]]["kind"] == "temporary"
    assert "fix-batch" in plan["clusters"]
    assert plan["clusters"]["fix-batch"]["issue_ids"] == [QUEUE[0], QUEUE[1]]


# --- state resolution -------------------------------------------------------


def test_real_apply_default_state_path_persists_beside_default_state(
    tmp_path: Path, set_project_root, capsys
) -> None:
    """No `--state`: the default `.amussis/state.json` + plan beside it."""
    _state_file, plan_file = _seed(tmp_path)
    payload_file = _write_payload(tmp_path, _queue_payload(QUEUE[1]))

    cmd_plan_apply(_apply_args(payload_file, None))

    document = json.loads(capsys.readouterr().out)
    assert document["applied"] == 1
    assert load_plan(plan_file)["queue_order"][0] == QUEUE[1]


def test_state_outside_project_is_refused(tmp_path: Path, set_project_root) -> None:
    """Explicit `--state` outside the project (and no `.amussis/`) refuses."""
    _state_file, _plan_file = _seed(tmp_path)
    outside = tmp_path.parent / "elsewhere" / "state.json"
    payload_file = _write_payload(tmp_path, _queue_payload(QUEUE[0]))

    with pytest.raises(TargetOutsideProjectError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, outside))

    assert excinfo.value.exit_code == EXIT_USAGE
    assert not outside.exists()
    assert not outside.with_name("plan.json").exists()


# --- schema + --output capability split ------------------------------------


def test_schema_emits_document_to_stdout(capsys) -> None:
    cmd_plan_schema(argparse.Namespace(plan_action="schema"))
    document = json.loads(capsys.readouterr().out)
    assert document == payload_schema_document()
    assert document["schema_version"] == 1


def test_schema_output_flag_writes_document_file(tmp_path: Path, capsys) -> None:
    target = tmp_path / "schema.json"
    plan_cmd.cmd_plan(
        argparse.Namespace(
            plan_action="schema", cluster_action=None, output=str(target)
        )
    )
    assert json.loads(target.read_text(encoding="utf-8")) == (
        payload_schema_document()
    )
    assert capsys.readouterr().out == ""


def test_apply_refuses_output_flag(tmp_path: Path) -> None:
    """`apply` is not output-capable, dry-run included: stdout is its channel."""
    target = tmp_path / "report.json"
    with pytest.raises(UsageError) as excinfo:
        plan_cmd.cmd_plan(
            argparse.Namespace(
                plan_action="apply",
                cluster_action=None,
                output=str(target),
                payload_file="payload.json",
                dry_run=True,
                state=None,
            )
        )
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--output" in excinfo.value.message
    assert not target.exists()


# --- Defer parity: bulk guard, state flip + unskip reopen -------


def test_bulk_defer_without_confirm_is_blocked_exit3_and_persists_nothing(
    tmp_path: Path, set_project_root
) -> None:
    queue = tuple(f"detector::src/{letter}.py::x" for letter in "abcdef")
    _state_file, plan_file = _seed(tmp_path, queue=queue)
    before = plan_file.read_bytes()
    payload_file = _write_payload(
        tmp_path,
        {
            "schema_version": 1,
            "actions": [
                {"action": "defer", "ids": list(queue), "note": "later"}
            ],
        },
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, _state_file))

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "confirm" in excinfo.value.message
    assert plan_file.read_bytes() == before


def test_bulk_defer_dry_run_reports_the_same_refusal(
    tmp_path: Path, set_project_root, capsys
) -> None:
    queue = tuple(f"detector::src/{letter}.py::x" for letter in "abcdef")
    state_file, plan_file = _seed(tmp_path, queue=queue)
    before = plan_file.read_bytes()
    payload_file = _write_payload(
        tmp_path,
        {
            "schema_version": 1,
            "actions": [
                {"action": "defer", "ids": list(queue), "note": "later"}
            ],
        },
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_apply(_apply_args(payload_file, state_file, dry_run=True))

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert plan_file.read_bytes() == before
    assert capsys.readouterr().out == ""


def test_apply_defer_flips_persisted_state_and_unskip_reopens(
    tmp_path: Path, set_project_root, capsys
) -> None:
    """Apply defer is a temporary skip in state as well as in plan.

    The persisted work item reads ``deferred`` (stamped at the current
    scan), and the interactive ``plan unskip`` door reopens it — the
    exact sequence an interactive ``plan skip`` produces.
    """
    state_file, plan_file = _seed(tmp_path)
    state_doc = json.loads(state_file.read_text(encoding="utf-8"))
    state_doc["scan_metadata"]["python"] = {
        "scan_count": 7,
        "scan_path": ".",
        "last_scan": "2026-01-01T00:00:00Z",
    }
    state_file.write_text(json.dumps(state_doc), encoding="utf-8")
    payload_file = _write_payload(
        tmp_path,
        {
            "schema_version": 1,
            "actions": [
                {"action": "defer", "ids": [QUEUE[0]], "note": "parked"}
            ],
        },
    )

    cmd_plan_apply(_apply_args(payload_file, state_file))
    capsys.readouterr()

    plan = load_plan(plan_file)
    assert plan["skipped"][QUEUE[0]]["kind"] == "temporary"
    assert plan["skipped"][QUEUE[0]]["skipped_at_scan"] == 7
    state = state_mod.load_state(state_file)
    assert state["work_items"][QUEUE[0]]["status"] == "deferred"

    from amussis.app.commands.helpers.command_runtime import CommandRuntime
    from amussis.app.commands.plan.override.skip import cmd_plan_unskip

    fresh_state = state_mod.load_state(state_file)
    cmd_plan_unskip(
        argparse.Namespace(
            runtime=CommandRuntime(
                config={}, state=fresh_state, state_path=state_file
            ),
            patterns=[QUEUE[0]],
            force=False,
        )
    )
    capsys.readouterr()

    reopened = state_mod.load_state(state_file)
    assert reopened["work_items"][QUEUE[0]]["status"] == "open"
    plan = load_plan(plan_file)
    assert QUEUE[0] in plan["queue_order"]
    assert QUEUE[0] not in plan["skipped"]
