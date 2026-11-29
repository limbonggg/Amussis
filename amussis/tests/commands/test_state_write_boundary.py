"""One boundary for every command that stores an external target's findings.

``--path`` changes what is read, never where state is written: ``state_path``
names a file under ``get_project_root()``, which is the environment/CWD.  Three
write-capable commands accept ``--path`` -- ``scan``, ``autofix``, ``review`` --
and all three now share one refusal.  ``--state`` is the sanctioned override,
because there the caller names the destination instead of letting one be
inferred -- and the override is itself bounded: naming a file is only
legitimate when the tool could have written it, which is the name conjunct
(``state.json`` / ``state-<lang>.json``) AND the directory conjunct (a
``.amussis`` ancestor), or the project's own file.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import cli as cli_mod
from amussis.app.commands.autofix.cmd import cmd_autofix
from amussis.app.commands.helpers.state import (
    refuse_state_path_outside_project,
    refuse_target_outside_state_root,
)
from amussis.app.commands.review.cmd import cmd_review
from amussis.base.exception_sets import (
    EXIT_USAGE,
    TargetOutsideProjectError,
)
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._state.persistence import (
    is_addressable_state_path,
    save_state,
)
from amussis.engine._state.schema import empty_state


def _args(**overrides) -> SimpleNamespace:
    values = {"state": None, "path": "."}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_sibling_target_is_refused_with_usage_exit(tmp_path):
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    root.mkdir()
    sibling.mkdir()

    with runtime_scope(RuntimeContext(project_root=root)):
        with pytest.raises(TargetOutsideProjectError) as excinfo:
            refuse_target_outside_state_root(_args(), sibling, command="scan")

    message = str(excinfo.value)
    assert str(sibling.resolve()) in message
    assert str(root.resolve()) in message
    assert "cd " in message
    assert "--state" in message
    assert excinfo.value.exit_code == EXIT_USAGE


def test_subdirectory_of_the_root_is_allowed(tmp_path):
    root = tmp_path / "root"
    nested = root / "src" / "pkg"
    nested.mkdir(parents=True)

    with runtime_scope(RuntimeContext(project_root=root)):
        refuse_target_outside_state_root(_args(), nested, command="scan")


def test_root_itself_is_allowed(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    with runtime_scope(RuntimeContext(project_root=root)):
        refuse_target_outside_state_root(_args(), root, command="scan")


def test_an_external_state_file_is_the_escape_hatch(tmp_path):
    """Naming a destination outside this project defers the target check.

    The caller took responsibility for where the findings land, so there is
    nothing left for this gate to protect.  The file it names is still bounded
    by :func:`state_path` -- see
    :func:`test_the_two_gates_compose_into_one_door`.
    """
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    root.mkdir()
    sibling.mkdir()

    with runtime_scope(RuntimeContext(project_root=root)):
        refuse_target_outside_state_root(
            _args(state=str(tmp_path / "elsewhere.json")), sibling, command="scan"
        )


def test_a_local_state_file_does_not_disable_the_target_check(tmp_path):
    """The exemption is containment, not truthiness of ``--state``.

    ``scan --path <sibling> --state .amussis/state.json`` names THIS
    project's own state file.  Treating that as an override turned the guard off
    on the one invocation that needs it most: the sibling's findings merged into
    the root's scores, plan and history -- a clean tree scanned from a dirty
    project reports the dirty project as 100.0 -- and for ``autofix`` the same
    hole rewrites the sibling's files while reporting into the root.

    A local ``--state`` is the destination this check protects, not an escape
    from it.
    """
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    (root / ".amussis").mkdir(parents=True)
    sibling.mkdir()
    local_state = root / ".amussis" / "state.json"

    with runtime_scope(RuntimeContext(project_root=root)):
        with pytest.raises(TargetOutsideProjectError) as excinfo:
            refuse_target_outside_state_root(
                _args(state=str(local_state)), sibling, command="scan"
            )

    message = str(excinfo.value)
    assert str(sibling.resolve()) in message
    assert str(root.resolve()) in message
    # Exit 2: the invocation is malformed in intent, not blocked by a gate.
    assert excinfo.value.exit_code == EXIT_USAGE
    assert excinfo.value.code == "usage"
    # The remedy must not be "pass --state" -- that is what was just passed.
    assert f"AMUSSIS_ROOT={sibling.resolve()}" in message


def test_a_local_state_file_still_allows_a_subdirectory_target(tmp_path):
    """The tightened exemption must not break the ordinary case.

    A subdirectory of the root with a local ``--state`` is the everyday
    invocation -- same project on both sides -- so it still passes now that the
    truthiness shortcut is gone.
    """
    root = tmp_path / "root"
    nested = root / "src" / "pkg"
    nested.mkdir(parents=True)
    local_state = root / ".amussis" / "state-python.json"
    local_state.parent.mkdir()

    with runtime_scope(RuntimeContext(project_root=root)):
        refuse_target_outside_state_root(
            _args(state=str(local_state)), nested, command="scan"
        )


def test_the_target_tree_s_own_state_file_is_accepted(tmp_path):
    """The supported cross-project mode stays open: the state belongs to the target.

    ``scan --path <other> --state <other>/.amussis/state.json`` names a state
    outside the active project, so the check defers -- and through the CLI the
    same spelling re-anchors the root at all (``cli._project_root_from_state_path``),
    so the findings land beside the state that describes them.  Refusing this
    would turn a supported mode into a regression.
    """
    root = tmp_path / "root"
    other = tmp_path / "other"
    root.mkdir()
    (other / ".amussis").mkdir(parents=True)
    other_state = other / ".amussis" / "state.json"

    with runtime_scope(RuntimeContext(project_root=root)):
        refuse_target_outside_state_root(
            _args(state=str(other_state)), other, command="scan"
        )


def test_the_two_gates_compose_into_one_door(tmp_path, monkeypatch):
    """The two gates compose: one defers on an external destination, the other bounds it.

    :func:`refuse_target_outside_state_root` returns when ``args.state`` names a
    file outside the active project, because the caller named the destination
    rather than letting one be inferred -- so on its own it would accept *any*
    such path, including ``/tmp/elsewhere.json``.  The bound lives in
    :func:`state_path`, which every command reaches before it writes, and which
    requires the two conjuncts: a name this tool writes AND a ``.amussis``
    ancestor.  Together they leave exactly one door: another tree's own state
    file.

    Pinned as a pair because either gate alone reads as a contradiction of the
    other: dropping the deferral here would refuse the legitimate cross-project
    scan, and dropping the conjunct there would reopen the write door.
    """
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state.get_project_root", lambda: project
    )

    # Gate 1 defers on an external ``--state``, so it refuses nothing here.
    with runtime_scope(RuntimeContext(project_root=project)):
        refuse_target_outside_state_root(
            _args(state=str(tmp_path / "elsewhere.json")), other, command="scan"
        )

    # Gate 2 is what bounds it.  A non-state name outside the project:
    with pytest.raises(TargetOutsideProjectError) as non_state:
        refuse_state_path_outside_project(
            tmp_path / "elsewhere.json", command="scan"
        )
    assert non_state.value.exit_code == EXIT_USAGE

    # ...and a state-shaped name that is not in a state directory -- the shape
    # the name-only gate used to wave through.
    with pytest.raises(TargetOutsideProjectError) as wrong_home:
        refuse_state_path_outside_project(other / "state.json", command="scan")
    assert wrong_home.value.exit_code == EXIT_USAGE

    # The one path both gates accept: the target tree's own state file.
    target_state = other / ".amussis" / "state.json"
    target_state.parent.mkdir()
    save_state(empty_state(), target_state)
    with runtime_scope(RuntimeContext(project_root=project)):
        refuse_target_outside_state_root(
            _args(state=str(target_state)), other, command="scan"
        )
    refuse_state_path_outside_project(target_state, command="scan")


def test_the_two_conjuncts_are_judged_on_the_same_resolved_path(tmp_path):
    """A link that satisfies one conjunct while escaping the other is refused.

    The gate is ``is_state_artifact_name(resolved.name) and
    is_in_state_dir(resolved)`` on *one* resolved path. The shapes that break
    a ``name OR dir`` reading — the "simplification" a future cleanup would
    make green — are all links:

    * ``.amussis/state.json -> .amussis/config.json``: inside the state
      directory (dir conjunct holds) but resolving to a name this tool never
      writes as state (name conjunct fails). Renaming or truncating it would
      destroy the config through a state flag.
    * a link chain: the resolved name is whatever the last hop spells, so a
      chain through a state-shaped middle must not launder it.
    * ``.amussis/state.json -> ../outside/state.json``: the resolved name
      is state-shaped (name conjunct holds) but the resolved path has left
      the state directory (dir conjunct fails) — the cross-tree spelling the
      deferral gate exists for, not a write door.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)

    # dir conjunct holds, name conjunct fails.
    config = state_dir / "config.json"
    config.write_text("{}", encoding="utf-8")
    link_to_config = state_dir / "state.json"
    link_to_config.symlink_to(config)
    assert is_addressable_state_path(link_to_config) is False

    # a chain whose middle hop is state-shaped.
    middle = state_dir / "state-python.json"
    middle.symlink_to(config)
    chained = state_dir / "state-typescript.json"
    chained.symlink_to(middle)
    assert is_addressable_state_path(chained) is False

    # name conjunct holds, dir conjunct fails.
    elsewhere = tmp_path / "outside"
    elsewhere.mkdir()
    real_state = elsewhere / "state.json"
    real_state.write_text("{}", encoding="utf-8")
    escaping = state_dir / "state-en.json"
    escaping.symlink_to(real_state)
    assert is_addressable_state_path(escaping) is False

    # and the door both conjuncts open: a real state file in the state dir.
    honest = state_dir / "state-fr.json"
    honest.write_text("{}", encoding="utf-8")
    assert is_addressable_state_path(honest) is True


def test_symlink_inside_the_root_pointing_out_is_refused(tmp_path):
    # A link is not a subdirectory: resolve() follows it before the comparison,
    # so this cannot be used to reach a tree outside the project.
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    link = root / "link"
    link.symlink_to(outside, target_is_directory=True)

    with runtime_scope(RuntimeContext(project_root=root)):
        with pytest.raises(TargetOutsideProjectError):
            refuse_target_outside_state_root(_args(), link, command="scan")


def test_symlink_inside_the_root_pointing_inside_is_allowed(tmp_path):
    root = tmp_path / "root"
    target = root / "real"
    target.mkdir(parents=True)
    link = root / "link"
    link.symlink_to(target, target_is_directory=True)

    with runtime_scope(RuntimeContext(project_root=root)):
        refuse_target_outside_state_root(_args(), link, command="scan")


def test_autofix_refuses_before_detecting_or_editing(tmp_path):
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    root.mkdir()
    sibling.mkdir()
    source = sibling / "mod.py"
    source.write_text("import os\n", encoding="utf-8")

    args = SimpleNamespace(
        fixer="python-unused-imports",
        path=str(sibling),
        dry_run=False,
        list_fixers=False,
        state=None,
    )
    with runtime_scope(RuntimeContext(project_root=root)):
        with pytest.raises(TargetOutsideProjectError):
            cmd_autofix(args)

    # The refusal must precede detection, so the external file is untouched.
    assert source.read_text(encoding="utf-8") == "import os\n"
    assert not (root / ".amussis").exists()


def test_autofix_refuses_a_local_state_with_an_external_target(tmp_path):
    """The arm that rewrites files: a local ``--state`` is not an override.

    This is the worst case of the truthiness exemption.  ``autofix`` edits the
    target's source on disk *and* records the outcome in the cwd-rooted state,
    so ``autofix --path /projB --state .amussis/state.json`` rewrote projB's
    files while reporting fixes into projA -- the edits were real, only the
    project they were credited to was wrong.  Naming projA's own state file
    cannot be what authorises that.

    Pinned end to end through ``cmd_autofix`` so the ordering is part of the
    claim: the refusal fires before ``_detect``, so nothing is edited and
    nothing is recorded.
    """
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    (root / ".amussis").mkdir(parents=True)
    sibling.mkdir()
    source = sibling / "mod.py"
    source.write_text("import os\n", encoding="utf-8")
    local_state = root / ".amussis" / "state.json"

    args = SimpleNamespace(
        fixer="python-unused-imports",
        path=str(sibling),
        dry_run=False,
        list_fixers=False,
        state=str(local_state),
    )
    with runtime_scope(RuntimeContext(project_root=root)):
        with pytest.raises(TargetOutsideProjectError) as excinfo:
            cmd_autofix(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert source.read_text(encoding="utf-8") == "import os\n"
    # No findings were recorded into the root's state either.
    assert not local_state.exists()


def test_scan_refuses_a_local_state_with_an_external_target(tmp_path):
    """Same tightening on the scan arm, before the pipeline starts.

    ``prepare_scan_runtime`` merges a target's results into the runtime's state,
    so an external target plus a local state is the "clean sibling scanned from
    a dirty project reports 100.0" defect the gate exists to stop.  The queue
    preflight can append a progression event under this project, so it must not
    be reached first.
    """
    from unittest.mock import MagicMock, patch

    from amussis.app.commands.scan.cmd import cmd_scan

    root, sibling = tmp_path / "root", tmp_path / "sibling"
    (root / ".amussis").mkdir(parents=True)
    sibling.mkdir()
    local_state = root / ".amussis" / "state.json"
    preflight = MagicMock()

    with runtime_scope(RuntimeContext(project_root=root)):
        with patch(
            "amussis.app.commands.scan.cmd.scan_preflight_mod.scan_queue_preflight",
            preflight,
        ):
            with pytest.raises(TargetOutsideProjectError) as excinfo:
                cmd_scan(
                    _args(
                        path=str(sibling), by_language=False, state=str(local_state)
                    )
                )

    assert excinfo.value.exit_code == EXIT_USAGE
    preflight.assert_not_called()
    assert not local_state.exists()


def test_review_refuses_before_loading_state(tmp_path):
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    root.mkdir()
    sibling.mkdir()

    # Only `path` is supplied: reaching anything past the guard would fail with
    # AttributeError, so this shape proves the refusal comes first.
    with runtime_scope(RuntimeContext(project_root=root)):
        with pytest.raises(TargetOutsideProjectError):
            cmd_review(SimpleNamespace(path=str(sibling), state=None))

    assert not (root / ".amussis").exists()


def test_cli_reports_the_usage_exit_code(tmp_path, monkeypatch):
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    root.mkdir()
    sibling.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(
        sys, "argv", ["amussis", "review", "--prepare", "--path", str(sibling)]
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert not (root / ".amussis").exists()


@pytest.mark.parametrize("flag", ["--path", "--state"])
def test_cli_refuses_empty_path_or_state(tmp_path, monkeypatch, capsys, flag):
    """An empty ``--path``/``--state`` is bad input, not "the whole project".

    ``Path("")`` is ``Path(".")``, so without the refusal an unset shell
    expansion would scan the whole root / write the inferred state file.
    """
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["amussis", "scan", flag, ""])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert capsys.readouterr().out == ""
    assert not (root / ".amussis").exists()


def test_by_language_message_does_not_offer_an_unusable_flag(tmp_path):
    # ``--by-language`` rejects ``--state`` outright, so advertising it as a
    # remedy would send the user into a second usage error.
    root, sibling = tmp_path / "root", tmp_path / "sibling"
    root.mkdir()
    sibling.mkdir()

    with runtime_scope(RuntimeContext(project_root=root)):
        with pytest.raises(TargetOutsideProjectError) as excinfo:
            refuse_target_outside_state_root(
                _args(by_language=True), sibling, command="scan"
            )

    message = str(excinfo.value)
    assert "--state\ndoes not apply" in message
    assert "Or pass --state" not in message


def test_scan_refuses_before_the_queue_preflight(tmp_path):
    # The preflight can raise a gate or append a progression event under this
    # project; either would happen before the real reason for the refusal.
    from unittest.mock import MagicMock, patch

    from amussis.app.commands.scan.cmd import cmd_scan

    root, sibling = tmp_path / "root", tmp_path / "sibling"
    root.mkdir()
    sibling.mkdir()
    preflight = MagicMock()

    with runtime_scope(RuntimeContext(project_root=root)):
        with patch(
            "amussis.app.commands.scan.cmd.scan_preflight_mod.scan_queue_preflight",
            preflight,
        ):
            with pytest.raises(TargetOutsideProjectError):
                cmd_scan(_args(path=str(sibling), by_language=False))

    preflight.assert_not_called()
