"""Plain ``--import`` + ``--scan-after-import`` must trigger the follow-up scan.

The skill document (``docs/SKILL.md``) documents
``amussis review --import merged.json ... --scan-after-import`` as the
closing step of the review loop. Previously the plain-import branch in
``_run_review_mode`` dropped the flag silently: the import ran, no scan
re-entered, and the command exited 0 as if the promised rescan had happened.
Imports always pin the follow-up scan to the state file they imported into —
they call the shared ``run_followup_scan`` — so these tests pin the repaired
parity contract on the plain-import branch.

Mutation-kill map (each test names the wrong implementation it rejects):
- M1 ``scan-after-import`` call removed from the plain-import branch
  (the original bug) → ``test_scan_after_import_runs_followup_scan``
- M2 unconditional scan (the flag ignored, always rescan)
  → ``test_plain_import_without_flag_never_scans``
- M3 scan after a dry-run preview (nothing was written, so nothing to rescan)
  → ``test_dry_run_does_not_scan``
- M4 adopt the child's exit code as ours / swallow the child failure
  (the defect class the follow-up contract rejects: a child's status never
  becomes ours) → ``test_failed_followup_scan_maps_to_exit_1_with_child_code``
- M5 raise the deferred badge error before the scan (skipping it)
  → ``test_pending_badge_error_scans_before_being_raised``
- M6 parser drops ``--scan-after-import`` again
  → ``test_parser_accepts_scan_after_import_with_plain_import``

Level: contract — ``cmd_review()`` driven through the real CLI parser, so the
flag→mode dispatch and the plain-import branch are the real code. Doubles sit
at module seams the production code already owns: ``do_import`` (the
file-mutating import), ``run_followup_scan`` (the child-process scan), and the
state/language loaders (``command_runtime``, ``resolve_lang``) — the same
seams ``test_review_external.py`` and
``test_review_batch_execution_helpers_direct.py`` use for the sibling paths.
The scan seam is asserted on its arguments, not merely its call count: the
rescan must be pinned to the same state file the import wrote, scoped to the
same path, inside the runtime project root, using the shared
``FollowupScanDeps`` machinery.

Flake controls: no subprocess, no network, no repo-root state reads (every
state-touching collaborator is a monkeypatch-scoped stub; ``--path`` stays
absent so ``refuse_target_outside_state_root`` never fires); ``tmp_path``
only; a clean ``cmd_review()`` return is CLI exit 0 (no exception to map).
"""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.review import cmd as cmd_mod
from amussis.app.commands.review.followup_scan import (
    FOLLOWUP_SCAN_TIMEOUT_SECONDS,
)
from amussis.app.commands.review.followup_scan import FollowupScanDeps
from amussis.base.config import ConfigView
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.base.process_runner import run_bounded
from amussis.cli import create_parser


def _review_args(tmp_path: Path, *extra: str) -> argparse.Namespace:
    """Parse the documented invocation through the real CLI parser."""
    parser = create_parser()
    return parser.parse_args(
        ["review", "--import", str(tmp_path / "merged.json"), *extra]
    )


def _fake_runtime(tmp_path: Path) -> SimpleNamespace:
    """Runtime shape cmd_review consumes: config, state, state_path."""
    return SimpleNamespace(
        config={},
        settings=ConfigView.from_mapping({}),
        state={},
        state_path=tmp_path / "state.json",
    )


def _install_stubs(monkeypatch, tmp_path: Path, runtime: SimpleNamespace):
    """Stub the import and scan seams; return their call recorders.

    ``raising=False`` lets the pre-fix module (which imports neither seam
    name) still be patched, so the primary test fails on its behavioural
    assertion — "the scan did not run" — instead of on patching machinery.
    """
    import_calls: list[tuple[tuple, dict]] = []
    scan_calls: list[dict] = []

    monkeypatch.setattr(cmd_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        cmd_mod, "resolve_lang", lambda _args: SimpleNamespace(name="python")
    )
    monkeypatch.setattr(
        cmd_mod,
        "do_import",
        lambda *args, **kwargs: (import_calls.append((args, kwargs)), None)[1],
    )
    monkeypatch.setattr(
        cmd_mod,
        "run_followup_scan_or_raise",
        lambda **kwargs: scan_calls.append(kwargs) or None,
        raising=False,
    )
    monkeypatch.setattr(
        cmd_mod, "_runtime_project_root", lambda: tmp_path, raising=False
    )
    return import_calls, scan_calls


def test_scan_after_import_runs_followup_scan(tmp_path, monkeypatch):
    """The documented flag must re-enter scan after the import.

    A clean ``cmd_review()`` return is CLI exit 0, so the command still exits
    0 once the promised rescan has been triggered.
    """
    runtime = _fake_runtime(tmp_path)
    import_calls, scan_calls = _install_stubs(monkeypatch, tmp_path, runtime)
    args = _review_args(tmp_path, "--scan-after-import")

    cmd_mod.cmd_review(args)

    assert len(import_calls) == 1
    assert len(scan_calls) == 1
    scan_kwargs = scan_calls[0]
    assert scan_kwargs["lang_name"] == "python"
    assert scan_kwargs["scan_path"] == "."
    assert scan_kwargs["state_file"] == tmp_path / "state.json"
    assert scan_kwargs["state_file"] == import_calls[0][0][3]
    deps = scan_kwargs["deps"]
    assert isinstance(deps, FollowupScanDeps)
    assert deps.project_root == tmp_path
    assert deps.timeout_seconds == FOLLOWUP_SCAN_TIMEOUT_SECONDS
    assert deps.subprocess_run is run_bounded


def test_plain_import_without_flag_never_scans(tmp_path, monkeypatch):
    """Without ``--scan-after-import`` the import must not rescan."""
    runtime = _fake_runtime(tmp_path)
    _, scan_calls = _install_stubs(monkeypatch, tmp_path, runtime)
    args = _review_args(tmp_path)

    cmd_mod.cmd_review(args)

    assert scan_calls == []


def test_dry_run_does_not_scan(tmp_path, monkeypatch):
    """A dry-run import writes nothing, so there is no rescan.

    Same contract as ``do_import_run`` (``scan_after_import and not dry_run``).
    """
    runtime = _fake_runtime(tmp_path)
    _, scan_calls = _install_stubs(monkeypatch, tmp_path, runtime)
    args = _review_args(tmp_path, "--scan-after-import", "--dry-run")

    cmd_mod.cmd_review(args)

    assert scan_calls == []


def test_failed_followup_scan_maps_to_exit_1_with_child_code(tmp_path, monkeypatch):
    """A failing child scan surfaces as our exit 1, carrying the code.

    The child's status must never become ours (the follow-up contract maps exit 1
    with ``details.child_exit_code``), and the failure must not be swallowed.
    """
    runtime = _fake_runtime(tmp_path)
    _install_stubs(monkeypatch, tmp_path, runtime)
    def _raise_child_failure(**_kwargs):
        raise CommandError(
            "Error: follow-up scan failed with exit code 7.",
            exit_code=EXIT_FAILURE,
            details={"child_exit_code": 7},
        )

    monkeypatch.setattr(
        cmd_mod, "run_followup_scan_or_raise", _raise_child_failure, raising=False
    )
    args = _review_args(tmp_path, "--scan-after-import")

    with pytest.raises(CommandError) as excinfo:
        cmd_mod.cmd_review(args)

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert excinfo.value.details == {"child_exit_code": 7}
    assert "follow-up scan failed with exit code 7" in excinfo.value.message


def test_pending_badge_error_scans_before_being_raised(tmp_path, monkeypatch):
    """A deferred badge failure must not skip the follow-up scan.

    ``do_import`` returns the badge-refresh failure instead of raising it; the
    sibling paths run the scan first ("the import's own side effects are done
    (follow-up scan run); only now can a failed badge refresh fail the
    command") and re-raise afterwards.
    """
    runtime = _fake_runtime(tmp_path)
    import_calls, scan_calls = _install_stubs(monkeypatch, tmp_path, runtime)
    pending_error = CommandError("Badge refresh failed", exit_code=EXIT_FAILURE)
    monkeypatch.setattr(
        cmd_mod,
        "do_import",
        lambda *args, **kwargs: (import_calls.append((args, kwargs)), pending_error)[
            1
        ],
    )
    args = _review_args(tmp_path, "--scan-after-import")

    with pytest.raises(CommandError) as excinfo:
        cmd_mod.cmd_review(args)

    assert excinfo.value is pending_error
    assert len(scan_calls) == 1
    assert scan_calls[0]["state_file"] == tmp_path / "state.json"


def test_parser_accepts_scan_after_import_with_plain_import(tmp_path):
    """The documented flag combination must keep parsing.

    Guards the CLI surface the docs promise (``--import`` + the batch-group
    ``--scan-after-import``) and the default (False) the code relies on.
    """
    parser = create_parser()
    args = parser.parse_args(
        ["review", "--import", str(tmp_path / "merged.json")]
    )
    assert args.import_file == str(tmp_path / "merged.json")
    assert args.scan_after_import is False

    args = parser.parse_args(
        ["review", "--import", str(tmp_path / "merged.json"), "--scan-after-import"]
    )
    assert args.import_file == str(tmp_path / "merged.json")
    assert args.scan_after_import is True
