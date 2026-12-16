"""Check command handler, parser, registry and config validation tests."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from amussis.app.cli_support.parser import create_parser
from amussis.app.commands.check import cmd as check_cmd_mod
from amussis.app.commands.registry import get_command_handlers
from amussis.base.config import (
    ConfigView,
    OPERATOR_SCOPE_KEYS,
    resolve_certification_policy,
    set_config_value,
)
from amussis.base.exception_sets import (
    CheckGateUnmetError,
    StateConsolidationRequiredError,
    StateUnreadableError,
    UsageError,
)
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.state_io import empty_state


def _state() -> dict[str, Any]:
    state = empty_state()
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            scan_path=".",
            potentials={"unused": 10},
            declared_detectors=frozenset({"unused"}),
        ),
    )
    return state


def _args(**overrides: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "state": None,
        "format": "terminal",
        "json": False,
        "policy": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _install_runtime(
    monkeypatch: pytest.MonkeyPatch,
    state: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> None:
    runtime = SimpleNamespace(
        state=state,
        settings=ConfigView.from_mapping(config or {}),
        config=config or {},
    )
    monkeypatch.setattr(
        check_cmd_mod, "command_runtime", lambda _args, **_kwargs: runtime
    )


def test_check_terminal_failure_raises_gate_unmet_with_remedies(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _state()
    before = copy.deepcopy(state)
    _install_runtime(monkeypatch, state)
    with pytest.raises(CheckGateUnmetError) as exc_info:
        check_cmd_mod.cmd_check(_args())
    assert exc_info.value.exit_code == 3
    out = capsys.readouterr().out
    assert "Check failed" in out
    assert "subjective_review_missing" in out
    assert "amussis review" in out
    assert state == before


def test_check_mechanical_only_passes_without_mutating_state(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _state()
    before = copy.deepcopy(state)
    _install_runtime(monkeypatch, state)
    check_cmd_mod.cmd_check(_args(policy="mechanical-only"))
    out = capsys.readouterr().out
    assert "Check passed" in out
    assert "mechanical-only" in out
    assert state == before


def test_check_json_failure_is_exactly_one_document(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_runtime(monkeypatch, _state())
    with pytest.raises(CheckGateUnmetError) as exc_info:
        check_cmd_mod.cmd_check(_args(json=True, format="json"))
    assert exc_info.value.document_emitted is True
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["command"] == "check"
    assert payload["ok"] is False
    assert payload["exit_code"] == 3
    assert payload["policy"] == "certified"
    assert payload["scores"]["strict"] == 100.0
    assert payload["target"] == 85.0
    assert payload["strict_target"]["met"] is False
    assert "subjective_review_missing" in {
        blocker["code"] for blocker in payload["blockers"]
    }
    assert payload["warnings"] == []


def test_check_invalid_policy_is_usage_error_with_one_json_document(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_runtime(monkeypatch, _state())
    with pytest.raises(UsageError) as exc_info:
        check_cmd_mod.cmd_check(_args(json=True, format="json", policy="bogus"))
    assert exc_info.value.exit_code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "usage"
    assert payload["error"]["exit_code"] == 2


def test_check_parser_registry_and_config_validation() -> None:
    parser = create_parser(langs=["python"], detector_names=[])
    parsed = parser.parse_args(
        ["check", "--state", "custom.json", "--format", "json", "--policy", "mechanical-only"]
    )
    assert parsed.command == "check"
    assert parsed.state == "custom.json"
    assert parsed.format == "json"
    assert parsed.policy == "mechanical-only"
    assert "check" in get_command_handlers()

    assert "certification_policy" in OPERATOR_SCOPE_KEYS
    assert ConfigView.from_mapping(
        {"certification_policy": "mechanical-only"}
    ).certification_policy == "mechanical-only"
    policy, warning = resolve_certification_policy(
        {"certification_policy": "bogus"}
    )
    assert policy == "certified"
    assert warning and "Invalid config" in warning

    config: dict[str, Any] = {}
    set_config_value(config, "certification_policy", "mechanical-only")
    assert config["certification_policy"] == "mechanical-only"
    with pytest.raises(ValueError):
        set_config_value(config, "certification_policy", "bogus")


def _state_dir_snapshot(state_dir: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(state_dir.iterdir())}


def test_check_terminal_renders_config_warnings_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_runtime(monkeypatch, _state(), {"target_strict_score": "bogus"})

    assert check_cmd_mod.cmd_check(_args(policy="mechanical-only")) is None

    captured = capsys.readouterr()
    assert "Invalid config `target_strict_score='bogus'`" in captured.err
    assert "Check passed" in captured.out


def test_check_refuses_pending_sibling_consolidation_without_writing(
    set_project_root: Path,
) -> None:
    state_dir = set_project_root / ".amussis"
    state_dir.mkdir()
    (state_dir / "state-python.json").write_text(
        json.dumps(_state()), encoding="utf-8"
    )
    before = _state_dir_snapshot(state_dir)

    with pytest.raises(StateConsolidationRequiredError) as exc_info:
        check_cmd_mod.cmd_check(_args(policy="mechanical-only"))

    assert exc_info.value.exit_code == 3
    assert exc_info.value.code == "state-consolidation-required"
    assert _state_dir_snapshot(state_dir) == before


def test_check_refuses_corrupt_state_without_writing(
    set_project_root: Path,
) -> None:
    state_dir = set_project_root / ".amussis"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("{ not json", encoding="utf-8")
    before = _state_dir_snapshot(state_dir)

    with pytest.raises(StateUnreadableError) as exc_info:
        check_cmd_mod.cmd_check(_args(policy="mechanical-only"))

    assert exc_info.value.exit_code == 3
    assert exc_info.value.code == "state-unreadable"
    assert _state_dir_snapshot(state_dir) == before


def test_check_leaves_embedded_state_config_in_place(
    set_project_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = set_project_root / ".amussis"
    state_dir.mkdir()
    state = _state()
    state["config"] = {"target_strict_score": 90}
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (state_dir / "config.json").write_text("{}", encoding="utf-8")
    before = _state_dir_snapshot(state_dir)

    assert check_cmd_mod.cmd_check(_args(policy="mechanical-only")) is None

    assert _state_dir_snapshot(state_dir) == before


def test_check_does_not_archive_a_corrupt_config_file(
    set_project_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = set_project_root / ".amussis"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(json.dumps(_state()), encoding="utf-8")
    (state_dir / "config.json").write_text("{ not json", encoding="utf-8")
    before = _state_dir_snapshot(state_dir)

    assert check_cmd_mod.cmd_check(_args(policy="mechanical-only")) is None

    assert _state_dir_snapshot(state_dir) == before
