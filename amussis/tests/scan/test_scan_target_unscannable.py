"""A marker names a language; it does not prove the target holds that language.

Measured before this suite existed: a directory holding only ``pyproject.toml``
resolved to ``python``, the finder returned zero files, and the scan reported
``overall 100.0/100 ... strict 100.0/100`` with "target 85.0 reached!" -- a
perfect score for code nobody read.  ``--by-language`` refused the same
directory with ``EXIT_BLOCKED``, so the two entry points disagreed about one
target.  These tests pin the agreement.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import cli as cli_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.scan.workflow import (
    ScanStateContractError,
    ScanTargetUnscannableError,
    _refuse_when_target_has_no_source_files,
    prepare_scan_runtime,
)
from amussis.app.commands.helpers.score_update import print_score_update
from amussis.app.commands.scan.reporting.summary import show_score_delta
from amussis.base.exception_sets import EXIT_BLOCKED
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.state_scoring import ScoreSnapshot


def _scan_args(path: Path, *, lang: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        path=str(path),
        runtime=CommandRuntime(config={}, state={}, state_path=path / "state.json"),
        lang=lang,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )


def test_marker_only_target_is_refused_and_blames_neither_language_nor_score(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\n', encoding="utf-8")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanTargetUnscannableError) as excinfo:
            prepare_scan_runtime(_scan_args(tmp_path))

    message = str(excinfo.value)
    assert "No python source files under" in message
    assert str(tmp_path) in message
    assert "marker files" in message
    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert isinstance(excinfo.value, ScanStateContractError)


def test_marker_with_a_source_file_still_scans(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\n', encoding="utf-8")
    (tmp_path / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        scan_runtime = prepare_scan_runtime(_scan_args(tmp_path))

    assert scan_runtime.path == tmp_path


def test_no_language_detected_also_uses_blocked_exit(tmp_path):
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanTargetUnscannableError) as excinfo:
            prepare_scan_runtime(_scan_args(tmp_path))

    assert "Could not detect a language" in str(excinfo.value)
    assert excinfo.value.exit_code == EXIT_BLOCKED


def test_bad_path_stays_a_usage_error(tmp_path):
    target = tmp_path / "src.rs"
    target.write_text("fn main() {}\n", encoding="utf-8")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanStateContractError) as excinfo:
            prepare_scan_runtime(_scan_args(target))

    assert not isinstance(excinfo.value, ScanTargetUnscannableError)
    assert getattr(excinfo.value, "exit_code", 2) == 2


def test_language_without_a_file_finder_is_not_refused(tmp_path):
    assert (
        _refuse_when_target_has_no_source_files(
            SimpleNamespace(name="python"), tmp_path
        )
        is None
    )


def test_finder_failure_is_not_treated_as_emptiness(tmp_path):
    def exploding_finder(path):
        raise OSError("permission denied")

    assert (
        _refuse_when_target_has_no_source_files(
            SimpleNamespace(name="python", file_finder=exploding_finder), tmp_path
        )
        is None
    )


def test_cli_refuses_marker_only_target_without_writing_state(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["amussis", "scan"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    printed = capsys.readouterr().out
    assert "100.0" not in printed
    assert "target 85.0 reached" not in printed
    assert not (tmp_path / ".amussis").exists()


def test_default_path_probes_root_when_no_language_is_detected(tmp_path, monkeypatch):
    """Never blame a ``<root>/src`` the user did not name."""
    monkeypatch.setattr(cli_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(cli_mod, "resolve_lang", lambda args, **_kwargs: None)
    args = SimpleNamespace(path=None, command="scan")

    cli_mod._resolve_default_path(args)

    assert Path(args.path) == tmp_path


def _target_state(
    *,
    strict: float = 90.0,
    score_confidence: dict | None = None,
) -> dict:
    """Build a post-scan state whose strict score clears the 85.0 target."""
    state: dict = {
        "issues": {},
        "stats": {},
        "last_scan": "2026-11-21T12:00:00+00:00",
        "scan_metadata": {"source": "scan"},
        "overall_score": strict,
        "objective_score": strict,
        "strict_score": strict,
        "verified_strict_score": strict,
    }
    if score_confidence is not None:
        state["score_confidence"] = score_confidence
    return state


def test_reduced_confidence_suppresses_target_reached_banner(capsys):
    """Reduced-confidence coverage must not celebrate a target as reached."""
    state = _target_state(
        score_confidence={
            "status": "reduced",
            "confidence": 0.5,
            "detectors": [],
            "dimensions": [],
        }
    )
    prev = ScoreSnapshot(overall=90.0, objective=90.0, strict=90.0, verified=90.0)

    print_score_update(state, prev)

    out = capsys.readouterr().out
    assert "Strict 90.0 (target: 85.0)" in out
    assert "target 85.0 reached!" not in out
    assert "reached!" not in out


def test_full_confidence_keeps_target_reached_banner(capsys):
    """Full-confidence coverage keeps the celebratory target line."""
    state = _target_state(
        score_confidence={
            "status": "full",
            "confidence": 1.0,
            "detectors": [],
            "dimensions": [],
        }
    )
    prev = ScoreSnapshot(overall=90.0, objective=90.0, strict=90.0, verified=90.0)

    print_score_update(state, prev)

    out = capsys.readouterr().out
    assert "Strict 90.0 — target 85.0 reached!" in out


def test_show_score_delta_reveal_suppresses_reached_under_reduced_confidence(
    capsys,
):
    """The reveal banner must not celebrate reached! under reduced confidence."""
    state = _target_state(
        score_confidence={
            "status": "reduced",
            "confidence": 0.5,
            "detectors": [],
            "dimensions": [],
        }
    )
    state["_plan_start_scores_for_reveal"] = {"strict": 80.0}

    show_score_delta(
        state, 80.0, 80.0, 80.0, 80.0, target_strict=85.0
    )

    out = capsys.readouterr().out
    assert "SCORE UPDATE" in out
    assert "Target:     85.0 — reached!" not in out
    assert "reached!" not in out
    # The strict score stays visible in the reveal and the nudge line.
    assert "Updated:    strict 90.0/100" in out
    assert "Strict 90.0 (target: 85.0)" in out


def test_show_score_delta_reveal_keeps_reached_under_full_confidence(capsys):
    """Full confidence keeps the reveal's reached! line."""
    state = _target_state(
        score_confidence={
            "status": "full",
            "confidence": 1.0,
            "detectors": [],
            "dimensions": [],
        }
    )
    state["_plan_start_scores_for_reveal"] = {"strict": 80.0}

    show_score_delta(
        state, 80.0, 80.0, 80.0, 80.0, target_strict=85.0
    )

    out = capsys.readouterr().out
    assert "Target:     85.0 — reached!" in out


def _blocking_work_item() -> dict:
    return {
        "id": "security::a.py::sqli",
        "status": "open",
        "detector": "security",
        "tier": 2,
        "file": "a.py",
    }


def test_show_score_delta_reveal_suppresses_reached_with_open_blocker(capsys):
    state = _target_state(
        score_confidence={
            "status": "full",
            "confidence": 1.0,
            "detectors": [],
            "dimensions": [],
        }
    )
    state["_plan_start_scores_for_reveal"] = {"strict": 80.0}
    state["work_items"] = {_blocking_work_item()["id"]: _blocking_work_item()}

    show_score_delta(
        state, 80.0, 80.0, 80.0, 80.0, target_strict=85.0
    )

    out = capsys.readouterr().out
    assert "Target:     85.0 — reached!" not in out
    assert "reached!" not in out
    assert "Target:     85.0" in out


def test_show_score_delta_blocker_branch_keeps_reduced_confidence_dim(capsys):
    state = _target_state(
        score_confidence={
            "status": "reduced",
            "confidence": 0.5,
            "detectors": [],
            "dimensions": [],
        }
    )
    state["work_items"] = {_blocking_work_item()["id"]: _blocking_work_item()}

    show_score_delta(
        state, 80.0, 80.0, 80.0, 80.0, target_strict=85.0
    )

    out = capsys.readouterr().out
    assert "1 blocker still open" in out
    assert "Strict 90.0 (target: 85.0)" in out
    assert "above target" not in out
    assert "reached!" not in out


def test_default_path_keeps_the_language_convention_when_it_exists(tmp_path, monkeypatch):
    lang_src = tmp_path / "src"
    lang_src.mkdir()
    monkeypatch.setattr(cli_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(
        cli_mod, "resolve_lang", lambda args, **_kwargs: SimpleNamespace(default_src="src")
    )
    args = SimpleNamespace(path=None, command="scan")

    cli_mod._resolve_default_path(args)

    assert Path(args.path) == lang_src
