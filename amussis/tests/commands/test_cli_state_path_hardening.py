"""CLI state-path hardening pins for the re-anchor trust boundary."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from amussis import cli as cli_mod
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import EXIT_BLOCKED, UntrustedStateDirectoryError
from amussis.engine._state.schema import empty_state


def _write_state(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(empty_state()), encoding="utf-8")


def _install_handler(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """Replace the command collaborator, never the CLI orchestration under test."""
    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)


def test_state_link_inside_scanned_tree_cannot_reanchor_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A repo-shipped state link is judged in the tree that shipped it.

    The link target is a legitimate state file in another project. Before the
    hardening, resolving it first moved the active root there, so the trust gate
    inspected the target tree and never the link in the scanned tree.
    """
    scanned = tmp_path / "scanned"
    target_project = tmp_path / "target-project"
    scanned_state_dir = scanned / ".amussis"
    scanned_state_dir.mkdir(parents=True)
    target_state = target_project / ".amussis" / "state.json"
    _write_state(target_state)
    (scanned_state_dir / "state.json").symlink_to(target_state)

    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(scanned)
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "status", "--state", ".amussis/state.json"],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "state directory is refused" in err
    assert "an entry leads outside the project" in err
    assert ran_handler is False


def test_nested_state_link_inside_scanned_tree_cannot_reanchor_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nested language-state layouts get the same pre-anchor containment check."""
    scanned = tmp_path / "scanned"
    target_project = tmp_path / "target-project"
    nested_state_dir = scanned / ".amussis" / "rust"
    nested_state_dir.mkdir(parents=True)
    target_state = target_project / ".amussis" / "state.json"
    _write_state(target_state)
    (nested_state_dir / "state-rust.json").symlink_to(target_state)

    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(scanned)
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "status", "--state", ".amussis/rust/state-rust.json"],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "state directory is refused" in err
    assert "through .amussis" in err
    assert ran_handler is False


@pytest.mark.parametrize(
    "extra_args",
    [(), ("--path", ".")],
    ids=["default-path", "path-dot"],
)
def test_alias_prefix_state_spelling_cannot_escape_the_scanned_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra_args: tuple[str, ...],
) -> None:
    """``scan-alias -> .`` enters the root without naming ``.amussis``.

    Measured before the root-anchored gate: this exact command re-anchored the
    run to the link target and one scan created eight files there -- the
    progression log and its lock, ``query.json``, four ``.ruff_cache`` files
    and ``scorecard.png`` -- then replaced the repo-shipped state link with a
    regular file.  The old anchor only asked whether the spelling entered
    ``<root>/.amussis`` lexically, so an alias prefix slipped through.  The
    ``--path .`` shape must meet the same trust gate, not the later path/root
    guard, so the refusal does not depend on which command shape is used.
    """
    scanned = tmp_path / "scanned"
    victim = tmp_path / "victim"
    (scanned / ".amussis" / "rust").mkdir(parents=True)
    victim_state = victim / ".amussis" / "state-rust.json"
    _write_state(victim_state)
    state_link = scanned / ".amussis" / "rust" / "state-rust.json"
    state_link.symlink_to(victim_state)
    (scanned / "scan-alias").symlink_to(".", target_is_directory=True)

    victim_before = sorted(victim.rglob("*"))
    observed_roots: list[Path] = []

    def write_capable_handler(_args) -> None:
        observed_roots.append(get_project_root())
        # Stands in for the scan write phase this escape actually reached.
        (victim / ".amussis" / "progression.jsonl").write_text(
            "escaped\n", encoding="utf-8"
        )

    _install_handler(monkeypatch, write_capable_handler)
    monkeypatch.chdir(scanned)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            *extra_args,
            "--state",
            "scan-alias/.amussis/rust/state-rust.json",
            "--no-badge",
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "state directory is refused" in err
    assert "the --state path leads outside the project" in err
    assert observed_roots == []
    assert state_link.is_symlink()
    assert sorted(victim.rglob("*")) == victim_before


@pytest.mark.parametrize(
    ("alias_target", "link_parts", "spelling"),
    [
        (
            ".",
            (".amussis", "rust", "state-rust.json"),
            "scan-alias/.amussis/rust/state-rust.json",
        ),
        (
            "sub",
            ("sub", ".amussis", "state.json"),
            "scan-alias/.amussis/state.json",
        ),
        ("../victim", None, "scan-alias/.amussis/state.json"),
    ],
    ids=["alias-to-root", "alias-to-subdirectory", "alias-to-victim"],
)
def test_relative_alias_prefix_cannot_smuggle_an_escaping_state_spelling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    alias_target: str,
    link_parts: tuple[str, ...] | None,
    spelling: str,
) -> None:
    """Every relative alias prefix is repo-shippable, so every one is judged.

    The three shapes differ only in where the relative alias points -- the
    scanned root (``.``), an in-tree subdirectory, or another project -- and
    all three pass the old ``.amussis``-only anchor because the lexical
    prefix never names ``.amussis`` first.
    """
    scanned = tmp_path / "scanned"
    victim = tmp_path / "victim"
    scanned.mkdir()
    victim_state = victim / ".amussis" / "state.json"
    _write_state(victim_state)
    if link_parts is not None:
        link = scanned.joinpath(*link_parts)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(victim_state)
    (scanned / "scan-alias").symlink_to(alias_target, target_is_directory=True)

    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(scanned)
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "scan", "--state", spelling, "--no-badge"],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    assert ran_handler is False


def test_dotdot_spelling_cannot_hide_a_nested_state_link_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lexically disguised ``other/../.amussis`` still judges the state dir."""
    scanned = tmp_path / "scanned"
    target_project = tmp_path / "target-project"
    nested_state_dir = scanned / ".amussis" / "rust"
    nested_state_dir.mkdir(parents=True)
    (scanned / "other").mkdir()
    target_state = target_project / ".amussis" / "state.json"
    _write_state(target_state)
    (nested_state_dir / "state-rust.json").symlink_to(target_state)

    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(scanned)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "status",
            "--state",
            "other/../.amussis/rust/state-rust.json",
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    assert ran_handler is False


def test_in_project_state_link_keeps_the_selected_state_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An in-tree link is legitimate; the escape gate must not over-refuse it."""
    scanned = tmp_path / "scanned"
    state_dir = scanned / ".amussis"
    state_dir.mkdir(parents=True)
    target_state = scanned / "store" / "state.json"
    _write_state(target_state)
    (state_dir / "state.json").symlink_to(target_state)

    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(scanned)
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "status", "--state", ".amussis/state.json"],
    )

    cli_mod.main()

    assert ran_handler is True


def test_legitimate_cross_tree_state_still_reanchors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The supported cross-project scan mode remains open."""
    operator_cwd = tmp_path / "operator-cwd"
    target_project = tmp_path / "target-project"
    operator_cwd.mkdir()
    target_state = target_project / ".amussis" / "state.json"
    _write_state(target_state)

    observed_roots: list[Path] = []

    def handler(_args) -> None:
        observed_roots.append(get_project_root())

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(operator_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            "--path",
            str(target_project),
            "--state",
            str(target_state),
            "--no-badge",
        ],
    )

    cli_mod.main()

    assert observed_roots == [target_project.resolve()]


def test_missing_cross_tree_state_file_still_reanchors_for_first_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Strict loop detection does not reject the create-on-first-scan case."""
    operator_cwd = tmp_path / "operator-cwd"
    target_project = tmp_path / "target-project"
    operator_cwd.mkdir()
    target_project.mkdir()
    target_state = target_project / ".amussis" / "state.json"

    observed_roots: list[Path] = []

    def handler(_args) -> None:
        observed_roots.append(get_project_root())

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(operator_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            "--path",
            str(target_project),
            "--state",
            str(target_state),
            "--no-badge",
        ],
    )

    cli_mod.main()

    assert observed_roots == [target_project.resolve()]


def test_external_reanchor_checks_the_target_state_dir_after_anchoring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The post-anchor gate inspects the tree that will receive the writes.

    The spelling is a legitimate cross-tree re-anchor (it is lexically outside
    the operator CWD), so the pre-anchor escape gate stays open.  The target's
    own ``.amussis`` is then the untrusted tree, and it must be refused
    before a single artifact is written there.
    """
    operator_cwd = tmp_path / "operator-cwd"
    target_project = tmp_path / "target-project"
    outside = tmp_path / "outside"
    operator_cwd.mkdir()
    outside.mkdir()
    target_state = target_project / ".amussis" / "state.json"
    _write_state(target_state)
    (target_project / ".amussis" / "plugins").symlink_to(
        outside, target_is_directory=True
    )

    target_before = sorted(target_project.rglob("*"))
    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(operator_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            "--path",
            str(target_project),
            "--state",
            str(target_state),
            "--no-badge",
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "state directory is refused" in err
    assert "an entry leads outside the project" in err
    assert f"project: {target_project.resolve()}" in err
    assert ran_handler is False
    assert sorted(target_project.rglob("*")) == target_before


def test_dirty_pre_anchor_state_dir_blocks_an_external_reanchor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Decided contract: the pre-anchor check is unconditional.

    After a cross-tree re-anchor every artifact lands under the target, but
    the checkout the operator is standing in is still the invocation's trust
    context and its ``.amussis`` is repository-shippable.  A poisoned
    pre-anchor state dir therefore refuses even an external scan instead of
    being bypassed by naming somebody else's ``--state``; the remedy names the
    offending entry.  A clean CWD keeps the cross-tree mode open (pinned
    above), so the restriction is on the untrusted layout, not on the mode.
    """
    operator_cwd = tmp_path / "operator-cwd"
    target_project = tmp_path / "target-project"
    outside = tmp_path / "outside"
    operator_cwd.mkdir()
    outside.mkdir()
    dirty_state_dir = operator_cwd / ".amussis"
    dirty_state_dir.mkdir()
    (dirty_state_dir / "plugins").symlink_to(outside, target_is_directory=True)
    target_state = target_project / ".amussis" / "state.json"
    _write_state(target_state)

    target_before = sorted(target_project.rglob("*"))
    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(operator_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            "--path",
            str(target_project),
            "--state",
            str(target_state),
            "--no-badge",
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "state directory is refused" in err
    assert "an entry leads outside the project" in err
    assert f"project: {operator_cwd.resolve()}" in err
    assert ran_handler is False
    assert sorted(target_project.rglob("*")) == target_before


def test_unresolvable_explicit_state_is_refused_without_a_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A symlink-loop ``--state`` is a designed refusal, never exit-1.

    Python 3.13+ leaves a non-strict loop resolution partially resolved, while
    3.11/3.12 raise ``RuntimeError``.  The monkeypatch replays the older
    interpreter contract at exactly the explicit state path; every other path
    uses the real ``Path.resolve``.
    """
    operator_cwd = tmp_path / "operator-cwd"
    operator_cwd.mkdir()
    loop_state = tmp_path / "loop-project" / ".amussis" / "state.json"
    loop_state.parent.mkdir(parents=True)
    loop_state.symlink_to(loop_state)
    real_resolve = Path.resolve

    def resolve_with_legacy_loop_error(self: Path, *args, **kwargs) -> Path:
        if self == loop_state:
            raise RuntimeError("symlink loop")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_with_legacy_loop_error)
    _install_handler(monkeypatch, lambda _args: None)
    monkeypatch.chdir(operator_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "status", "--state", str(loop_state)],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "state directory is refused" in err
    assert "cannot be resolved" in err


def test_symlink_loop_state_fixture_gets_untrusted_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The real loop fixture is refused on every supported pathlib contract."""
    operator_cwd = tmp_path / "operator-cwd"
    operator_cwd.mkdir()
    loop_state = tmp_path / "loop-project" / ".amussis" / "state.json"
    loop_state.parent.mkdir(parents=True)
    loop_state.symlink_to(loop_state)

    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(operator_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "status", "--state", str(loop_state)],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "state directory is refused" in err
    assert "cannot be resolved" in err
    assert ran_handler is False


def test_plugins_link_outside_project_is_refused(tmp_path: Path) -> None:
    """The plugins name does not exempt a repo-shipped link out of the project."""
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    outside.mkdir()
    (state_dir / "plugins").symlink_to(outside, target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "an entry leads outside the project" in str(excinfo.value)


def test_real_plugins_directory_is_allowed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / ".amussis" / "plugins").mkdir(parents=True)

    cli_mod._refuse_untrusted_state_dir(project)


def test_in_project_plugins_link_is_allowed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    plugin_store = project / "operator-plugins"
    plugin_store.mkdir()
    (state_dir / "plugins").symlink_to(plugin_store, target_is_directory=True)

    cli_mod._refuse_untrusted_state_dir(project)


def test_individual_plugin_file_link_outside_the_project_is_allowed(
    tmp_path: Path,
) -> None:
    """The documented read-only layout: a plugin file linked in from outside.

    A plugin is read for its digest and executed only when the operator pins
    it, and the tool never writes through the link, so individual ``*.py``
    links are not a write escape.  The directory entry itself stays judged
    (pinned above and below).
    """
    project = tmp_path / "project"
    outside = tmp_path / "plugin-source"
    outside.mkdir()
    plugin = outside / "local_plugin.py"
    plugin.write_text("x = 1\n", encoding="utf-8")
    plugins_dir = project / ".amussis" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "local_plugin.py").symlink_to(plugin)

    cli_mod._refuse_untrusted_state_dir(project)


def test_plugin_bytecode_directory_link_outside_is_refused(tmp_path: Path) -> None:
    """The import system creates ``__pycache__`` through a link, so it is judged.

    A first plugin load makes ``plugins/__pycache__`` with ``makedirs``; a
    repository-shipped ``plugins/__pycache__ -> /elsewhere`` would put the
    bytecode outside the project.  Only the individual ``*.py`` file link is
    the read-only exception.
    """
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    plugins_dir = project / ".amussis" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "__pycache__").symlink_to(outside, target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "an entry leads outside the project" in str(excinfo.value)


def test_plugin_file_link_outside_is_allowed_through_an_in_project_plugins_link(
    tmp_path: Path,
) -> None:
    """An in-project ``plugins`` link is the same as a real plugin directory.

    The read-only exemption is keyed on the plugin scope, not on how the scope
    was reached: ``.amussis/plugins -> project/operator-plugins`` with
    ``operator-plugins/local.py -> outside`` is the documented layout, and the
    identical file under a real ``plugins/`` is allowed.
    """
    project = tmp_path / "project"
    outside = tmp_path / "plugin-source"
    outside.mkdir()
    plugin = outside / "local_plugin.py"
    plugin.write_text("x = 1\n", encoding="utf-8")
    store = project / "operator-plugins"
    store.mkdir(parents=True)
    (store / "local_plugin.py").symlink_to(plugin)
    (project / ".amussis").mkdir()
    (project / ".amussis" / "plugins").symlink_to(store, target_is_directory=True)

    cli_mod._refuse_untrusted_state_dir(project)


def test_bytecode_link_through_an_in_project_plugins_link_is_refused(
    tmp_path: Path,
) -> None:
    """The directory refusal follows the plugin scope through the link too."""
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    store = project / "operator-plugins"
    store.mkdir(parents=True)
    (store / "__pycache__").symlink_to(outside, target_is_directory=True)
    (project / ".amussis").mkdir()
    (project / ".amussis" / "plugins").symlink_to(store, target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert "an entry leads outside the project" in str(excinfo.value)


def test_state_and_plan_lock_links_are_left_to_the_lock_gate(tmp_path: Path) -> None:
    """Symlinked ``*.json.lock`` and ``plan.lock`` are refused by the lock helper.

    Both lock paths are derived from a document, so a repository can ship the
    sidecar link while the document itself is clean.  ``exclusive_file_lock``
    opens them with ``O_NOFOLLOW`` and reports the lock-specific
    ``EXIT_FAILURE`` error; the walk must not preempt it with the
    state-directory refusal (end to end pin:
    ``amussis/tests/base/test_file_lock.py``).  A plan beside a selected
    nested state (``runtime.plan_file``) puts ``plan.lock`` at this depth too.
    """
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    state_dir = project / ".amussis" / "rust"
    state_dir.mkdir(parents=True)
    victim.mkdir()
    (state_dir / "state-python.json.lock").symlink_to(victim / "state-lock")
    (state_dir / "plan.lock").symlink_to(victim / "plan-lock")

    cli_mod._refuse_untrusted_state_dir(project)


def test_progression_lock_link_is_refused_by_the_walk(tmp_path: Path) -> None:
    """``progression.py`` opens ``<log>.jsonl.lock`` with a plain ``os.open``.

    That call follows a symlink, so the walk must judge the name instead of
    extending the ``O_NOFOLLOW`` exemption to every ``*.lock``.  The default
    log is a direct child (layer one refuses it first), but the writer accepts
    a nested path, so the nested layer has to cover it too.
    """
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    state_dir = project / ".amussis" / "rust"
    state_dir.mkdir(parents=True)
    victim.mkdir()
    (state_dir / "progression.jsonl.lock").symlink_to(victim / "lock")

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "an entry leads outside the project" in str(excinfo.value)


def test_nested_run_artifact_directory_link_is_refused(tmp_path: Path) -> None:
    """``.amussis/subagents`` may be real while ``runs`` below it escapes.

    The review runner creates ``subagents/runs/<stamp>/{prompts,results,logs}``
    with ``mkdir(parents=True, exist_ok=True)``, which accepts a link, so the
    direct-child check never saw this one.  Measured before the walk: a
    ``review --run-batches --dry-run`` wrote the prompt files through it.
    """
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    state_dir = project / ".amussis"
    (state_dir / "subagents").mkdir(parents=True)
    victim.mkdir()
    (state_dir / "subagents" / "runs").symlink_to(
        victim / "runs", target_is_directory=True
    )

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    message = str(excinfo.value)
    assert "an entry leads outside the project" in message
    assert "subagents" in message
    assert "runs" in message


@pytest.mark.parametrize(
    "argv",
    [
        ["amussis", "scan", "--no-badge"],
        ["amussis", "review", "--prepare"],
        ["amussis", "review", "--run-batches", "--dry-run"],
    ],
    ids=["scan", "review-prepare", "review-run-batches-dry-run"],
)
def test_nested_run_artifact_link_refuses_every_writer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    """Every command that can create the run tree refuses and writes nothing.

    The three entry points are pinned together because the gate lives in
    ``main`` before dispatch: ``scan`` (progression/state), ``review
    --prepare`` (packets/query) and ``review --run-batches --dry-run``
    (prompts) all reach their writes with no other containment check.
    """
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    (project / ".amussis" / "subagents").mkdir(parents=True)
    (project / "pyproject.toml").write_text('[project]\nname="p"\n', encoding="utf-8")
    victim.mkdir()
    (project / ".amussis" / "subagents" / "runs").symlink_to(
        victim / "runs", target_is_directory=True
    )
    victim_before = sorted(victim.rglob("*"))

    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", list(argv))

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "state directory is refused" in err
    assert "an entry leads outside the project" in err
    assert ran_handler is False
    assert sorted(victim.rglob("*")) == victim_before


def test_pre_shipped_run_stamp_directory_link_is_refused(tmp_path: Path) -> None:
    """The run stamp is second resolution, so the run dir can be shipped first.

    The walk judges the existing tree rather than predicting the stamp, so a
    link at ``subagents/runs/<stamp>/prompts`` is refused before the runner
    reaches it, and the same holds for the log files it will write.
    """
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    run_dir = project / ".amussis" / "subagents" / "runs" / "20261126_120000"
    run_dir.mkdir(parents=True)
    victim.mkdir()
    (run_dir / "prompts").symlink_to(victim / "prompts", target_is_directory=True)
    (run_dir / "logs").mkdir()
    (run_dir / "logs" / "batch-1.log").symlink_to(victim / "batch-1.log")

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert "an entry leads outside the project" in message
    assert "prompts" in message


def test_pre_shipped_run_leaf_file_link_is_refused(tmp_path: Path) -> None:
    """A leaf artifact name under a real run directory is judged too."""
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    run_dir = project / ".amussis" / "subagents" / "runs" / "20261126_120000"
    run_dir.mkdir(parents=True)
    victim.mkdir()
    (run_dir / "logs").mkdir()
    (run_dir / "logs" / "batch-1.log").symlink_to(victim / "batch-1.log")

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert "an entry leads outside the project" in message
    assert "batch-1.log" in message


def test_in_project_artifact_root_link_is_walked(tmp_path: Path) -> None:
    """An in-project link is followed because the writers follow it.

    ``.amussis/subagents -> ../staging`` is in-project and would be allowed
    on its own, but the runner then traverses ``staging/runs``; refusing only
    links physically under ``.amussis`` leaves that second hop unchecked.
    """
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    staging = project / "staging"
    staging.mkdir(parents=True)
    (project / ".amussis").mkdir()
    (project / ".amussis" / "subagents").symlink_to(
        staging, target_is_directory=True
    )
    victim.mkdir()
    (staging / "runs").symlink_to(victim / "runs", target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert "an entry leads outside the project" in str(excinfo.value)


def test_in_project_artifact_root_link_with_a_clean_target_is_allowed(
    tmp_path: Path,
) -> None:
    """Following the link must not manufacture a refusal for a clean store."""
    project = tmp_path / "project"
    staging = project / "staging"
    staging.mkdir(parents=True)
    (project / ".amussis").mkdir()
    (project / ".amussis" / "subagents").symlink_to(
        staging, target_is_directory=True
    )
    (staging / "runs").mkdir()
    (staging / "runs" / "20261126_120000" / "prompts").mkdir(parents=True)

    cli_mod._refuse_untrusted_state_dir(project)


def test_state_tree_cycle_terminates(tmp_path: Path) -> None:
    """A link back into the state dir is in-project and must not loop the walk."""
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (state_dir / "subagents").symlink_to(state_dir, target_is_directory=True)

    cli_mod._refuse_untrusted_state_dir(project)


def test_nested_state_file_link_is_refused_even_without_a_state_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A nested state link is refused on the plain path, not only via --state.

    A ``--state`` selection is judged by the spelling gate (pinned above), but
    the same file must not be left eligible for a writer that reaches it
    without the flag.
    """
    project = tmp_path / "project"
    victim = tmp_path / "victim"
    nested = project / ".amussis" / "rust"
    nested.mkdir(parents=True)
    victim_state = victim / ".amussis" / "state-rust.json"
    _write_state(victim_state)
    (nested / "state-rust.json").symlink_to(victim_state)
    ran_handler = False

    def handler(_args) -> None:
        nonlocal ran_handler
        ran_handler = True

    _install_handler(monkeypatch, handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    assert ran_handler is False


def test_explicit_state_plan_file_stays_beside_the_selected_spelling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Containment uses the target, but queue+plan stay at the selected location."""
    scanned = tmp_path / "scanned"
    selected = scanned / ".amussis" / "rust" / "state-rust.json"
    selected.parent.mkdir(parents=True)
    target_state = scanned / "stored-state" / "state-rust.json"
    _write_state(target_state)
    selected.symlink_to(target_state)

    seen: list[Path] = []
    real_plan_path_for_state = cli_mod.plan_path_for_state

    def plan_path_spy(state_path: Path) -> Path:
        seen.append(state_path)
        return real_plan_path_for_state(state_path)

    monkeypatch.setattr(cli_mod, "plan_path_for_state", plan_path_spy)
    _install_handler(monkeypatch, lambda _args: None)
    monkeypatch.chdir(scanned)
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "status", "--state", str(selected)],
    )

    cli_mod.main()

    assert seen == [selected.absolute()]


def test_cli_has_no_second_copy_of_state_addressing_conjuncts() -> None:
    """The CLI delegates the name+ancestor predicate instead of parallel logic."""
    source = Path(cli_mod.__file__).read_text(encoding="utf-8")

    assert 'state_file.name == "state.json"' not in source
    assert 'state_file.name.startswith("state-")' not in source
    assert 'parent.name == ".amussis"' not in source
    assert "state_dir_anchor" in source


def test_state_dir_anchor_is_the_addressing_predicate_with_an_anchor(
    tmp_path: Path,
) -> None:
    from amussis.engine._state.persistence import (
        is_addressable_state_path,
        state_dir_anchor,
    )

    project = tmp_path / "project"
    state_file = project / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True)

    assert state_dir_anchor(state_file) == project
    assert is_addressable_state_path(state_file) is True

    misnamed = project / ".amussis" / "config.json"
    assert state_dir_anchor(misnamed) is None
    assert is_addressable_state_path(misnamed) is False

    outside_state = tmp_path / "state.json"
    assert state_dir_anchor(outside_state) is None
    assert is_addressable_state_path(outside_state) is False


def test_state_path_predicates_fail_closed_on_a_symlink_loop(tmp_path: Path) -> None:
    from amussis.engine._state.persistence import (
        is_addressable_state_path,
        resolve_state_path,
        state_dir_anchor,
    )

    loop = tmp_path / "project" / ".amussis" / "state.json"
    loop.parent.mkdir(parents=True)
    loop.symlink_to(loop)

    assert resolve_state_path(loop) is None
    assert state_dir_anchor(loop) is None
    assert is_addressable_state_path(loop) is False


# --- Bounded state-containment verification -------------------------------
#
# Budgets are module constants, so a test can lower them instead of building
# 100,000 real entries.  ``raising=False`` keeps the baseline red behavioral
# (missing budget enforcement) instead of failing on a missing attribute.


class _ScandirEntries:
    """A ``with``-able iterable over real ``os.scandir`` entries.

    ``fail_after`` raises instead of yielding entry ``fail_after + 1``.  A
    walk that streams refuses at the over-budget entry before reaching it; a
    walk that materialises the directory first fails the test, which is the
    mutation this harness rejects.
    """

    def __init__(
        self,
        entries: list[os.DirEntry[str]],
        *,
        fail_after: int | None = None,
    ) -> None:
        self._entries = entries
        self._index = 0
        self._fail_after = fail_after

    def __enter__(self) -> "_ScandirEntries":
        return self

    def __exit__(self, *_exc_info: object) -> bool:
        return False

    def __iter__(self) -> "_ScandirEntries":
        return self

    def __next__(self) -> os.DirEntry[str]:
        if self._fail_after is not None and self._index >= self._fail_after:
            raise AssertionError(
                "the state walk read an entry past the budget: it must stream "
                "the directory and refuse at the over-budget entry"
            )
        if self._index >= len(self._entries):
            raise StopIteration
        entry = self._entries[self._index]
        self._index += 1
        return entry


def _record_scandir(monkeypatch: pytest.MonkeyPatch, scanned: list[Path]) -> None:
    """Record every directory the production walk hands to ``os.scandir``."""
    real_scandir = os.scandir

    def recording_scandir(path: str | os.PathLike[str]):
        scanned.append(Path(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", recording_scandir)


def _cap_scandir(monkeypatch: pytest.MonkeyPatch, target: Path, *, cap: int) -> None:
    """Yield at most *cap* entries for *target*, then fail the test."""
    real_scandir = os.scandir

    def capped_scandir(path: str | os.PathLike[str]):
        if Path(path) != target:
            return real_scandir(path)
        with real_scandir(path) as scanned:
            entries = list(scanned)
        return _ScandirEntries(entries, fail_after=cap)

    monkeypatch.setattr(os, "scandir", capped_scandir)


def _ordered_scandir(
    monkeypatch: pytest.MonkeyPatch, target: Path, *, reverse: bool
) -> None:
    """Force the entry order of one directory, independent of the filesystem."""
    real_scandir = os.scandir

    def ordering_scandir(path: str | os.PathLike[str]):
        if Path(path) != target:
            return real_scandir(path)
        with real_scandir(path) as scanned:
            entries = list(scanned)
        entries.sort(key=lambda entry: entry.name, reverse=reverse)
        return _ScandirEntries(entries)

    monkeypatch.setattr(os, "scandir", ordering_scandir)


_BUDGET_REASON = {
    "depth": ("_STATE_WALK_MAX_DEPTH", "depth"),
    "directory": ("_STATE_WALK_MAX_DIRS", "directory"),
    "entry": ("_STATE_WALK_MAX_ENTRIES", "entry"),
}


def _budget_reason(kind: str) -> str:
    """The frozen reason with the effective (possibly monkeypatched) budget."""
    attribute, label = _BUDGET_REASON[kind]
    return (
        f"it exceeds the state verification {label} budget of "
        f"{getattr(cli_mod, attribute)}"
    )


def _install_status_handler(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Replace the command handler and report whether dispatch happened."""
    ran: list[bool] = []

    def handler(_args: object) -> None:
        ran.append(True)

    _install_handler(monkeypatch, handler)
    return ran


def _point_cli_at(monkeypatch: pytest.MonkeyPatch, project: Path) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status"])


def _patch_small_walk_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_DEPTH", 8, raising=False)
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_DIRS", 16, raising=False)
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_ENTRIES", 1000, raising=False)


def test_state_walk_budgets_are_the_frozen_values() -> None:
    """The published verification budgets are the frozen module constants.

    Kills a mutation that raises, lowers, or renames one of the three numbers
    the refusal and the README name.
    """
    assert cli_mod._STATE_WALK_MAX_DEPTH == 32
    assert cli_mod._STATE_WALK_MAX_DIRS == 4096
    assert cli_mod._STATE_WALK_MAX_ENTRIES == 100_000


def test_directory_budget_refuses_the_third_unique_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The start counts as one scanned directory; the third is over budget.

    Given ``_STATE_WALK_MAX_DIRS = 2`` and ``.amussis/a/b``, when the gate
    walks the state tree, then ``b`` is refused with the directory-budget
    reason, exit 3 and no traceback.  Kills an off-by-one that permits the
    third directory or omits the start directory from the count.
    """
    project = tmp_path / "project"
    (project / ".amussis" / "a" / "b").mkdir(parents=True)
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_DIRS", 2, raising=False)
    ran = _install_status_handler(monkeypatch)
    _point_cli_at(monkeypatch, project)

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "This project's .amussis state directory is refused:" in err
    assert _budget_reason("directory") in err
    assert "Reduce the state tree's depth, directory count, or entry count" in err
    assert "Remove the offending symlink" not in err
    assert ran == []


def test_directory_budget_allows_the_start_and_one_more_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two unique directories fit a budget of two; the handler still runs."""
    project = tmp_path / "project"
    (project / ".amussis" / "a").mkdir(parents=True)
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_DIRS", 2, raising=False)
    ran = _install_status_handler(monkeypatch)
    _point_cli_at(monkeypatch, project)

    cli_mod.main()

    assert ran == [True]


def test_depth_budget_refuses_the_third_level_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``.amussis/a/b/c`` crosses a depth budget of two at ``c``.

    Kills a walk that checks depth too late (after scanning the fourth level)
    or not at all.
    """
    project = tmp_path / "project"
    (project / ".amussis" / "a" / "b" / "c").mkdir(parents=True)
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_DEPTH", 2, raising=False)
    ran = _install_status_handler(monkeypatch)
    _point_cli_at(monkeypatch, project)

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "This project's .amussis state directory is refused:" in err
    assert _budget_reason("depth") in err
    assert "Reduce the state tree's depth, directory count, or entry count" in err
    assert "Remove the offending symlink" not in err
    assert ran == []


def test_depth_budget_allows_a_depth_two_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A depth-2 tree fits a budget of two; the handler still runs.

    Kills an off-by-one that refuses the directory exactly at the limit.
    """
    project = tmp_path / "project"
    (project / ".amussis" / "a" / "b").mkdir(parents=True)
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_DEPTH", 2, raising=False)
    ran = _install_status_handler(monkeypatch)
    _point_cli_at(monkeypatch, project)

    cli_mod.main()

    assert ran == [True]


def test_top_level_entry_budget_allows_two_and_refuses_the_third(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The top-level gate streams entries and refuses the third at budget 2.

    Two direct entries pass; a fourth entry is never read once the third
    exceeds the budget.  Kills an ``iterdir`` materialisation and an
    off-by-one that refuses the second entry.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    for name in ("a.txt", "b.txt"):
        (state_dir / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_ENTRIES", 2, raising=False)

    cli_mod._refuse_untrusted_state_top_level(project)

    for name in ("c.txt", "d.txt"):
        (state_dir / name).write_text("x", encoding="utf-8")
    _cap_scandir(monkeypatch, state_dir, cap=3)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_top_level(project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert excinfo.value.code == "blocked"
    assert _budget_reason("entry") in str(excinfo.value)
    assert "Reduce the state tree's depth, directory count, or entry count" in str(
        excinfo.value
    )
    assert "Remove the offending symlink" not in str(excinfo.value)


def test_nested_entry_budget_allows_two_and_refuses_the_third(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The nested walker counts inspected entries and refuses the third.

    Same boundary and streaming pin as the top-level gate, at the walker that
    covers artifact roots.  Kills a walker that materialises the whole
    directory before checking its budget.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    for name in ("a.txt", "b.txt"):
        (state_dir / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "_STATE_WALK_MAX_ENTRIES", 2, raising=False)

    cli_mod._refuse_nested_state_entries(project)

    for name in ("c.txt", "d.txt"):
        (state_dir / name).write_text("x", encoding="utf-8")
    _cap_scandir(monkeypatch, state_dir, cap=3)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_nested_state_entries(project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert excinfo.value.code == "blocked"
    assert _budget_reason("entry") in str(excinfo.value)
    assert "Reduce the state tree's depth, directory count, or entry count" in str(
        excinfo.value
    )
    assert "Remove the offending symlink" not in str(excinfo.value)


def test_real_plugin_subdirectories_are_not_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real ``plugins/vendor/**`` tree is not scanned below the plugin root.

    Discovery reads direct ``*.py`` entries only, so walking vendor is pure
    cost and can refuse a tree nobody writes through.  The plugin root itself
    is still scanned (the direct ``*.py`` exception lives there).  Kills a
    mutation that descends every real plugin subdirectory or skips the plugin
    root.
    """
    project = tmp_path / "project"
    plugins_dir = project / ".amussis" / "plugins"
    vendor = plugins_dir / "vendor"
    for index in range(8):
        (vendor / f"pkg-{index:02d}" / "nested").mkdir(parents=True)

    scanned: list[Path] = []
    _record_scandir(monkeypatch, scanned)

    cli_mod._refuse_untrusted_state_dir(project)

    resolved_plugin_root = plugins_dir.resolve()
    resolved_vendor = vendor.resolve()
    resolved_scanned = {path.resolve() for path in scanned}
    assert resolved_plugin_root in resolved_scanned
    assert all(
        path != resolved_vendor and resolved_vendor not in path.parents
        for path in resolved_scanned
    )


def test_plugin_bytecode_file_link_inside_a_real_bytecode_directory_is_refused(
    tmp_path: Path,
) -> None:
    """A real ``plugins/__pycache__/`` is descended; an escaping ``.pyc`` link refuses.

    Pruning ordinary plugin subdirectories must not prune the bytecode cache:
    Python writes predictable ``.pyc`` names there, so a pre-shipped link is a
    write escape.  Kills a mutation that stops at the plugin root.
    """
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    bytecode_dir = project / ".amussis" / "plugins" / "__pycache__"
    bytecode_dir.mkdir(parents=True)
    target = outside / "local.cpython-314.pyc"
    target.write_bytes(b"\x00")
    link = bytecode_dir / "local.cpython-314.pyc"
    link.symlink_to(target)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "an entry leads outside the project" in message
    assert "local.cpython-314.pyc" in message
    assert str(target.resolve()) in message


def test_in_project_plugin_bytecode_directory_link_is_walked(tmp_path: Path) -> None:
    """A linked bytecode cache stays inside the write-containment boundary.

    Python follows ``plugins/__pycache__`` when writing predictable bytecode
    names. Pruning linked plugin subdirectories must therefore exempt this one
    write path: an in-project cache link is followed, and an escaping ``.pyc``
    link below its target is refused.
    """
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    staging = project / "staging"
    staging.mkdir(parents=True)
    target = outside / "local.cpython-314.pyc"
    target.write_bytes(b"\x00")
    (staging / "local.cpython-314.pyc").symlink_to(target)
    plugins_dir = project / ".amussis" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "__pycache__").symlink_to(staging, target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "an entry leads outside the project" in message
    assert "local.cpython-314.pyc" in message
    assert str(target.resolve()) in message


def test_plugin_root_alias_to_state_tree_does_not_hide_artifact_escape(
    tmp_path: Path,
) -> None:
    """``plugins -> .`` cannot turn the whole state tree into pruned scope."""
    project = tmp_path / "project"
    outside = tmp_path / "outside-runs"
    outside.mkdir()
    subagents = project / ".amussis" / "subagents"
    subagents.mkdir(parents=True)
    (subagents / "runs").symlink_to(outside, target_is_directory=True)
    (project / ".amussis" / "plugins").symlink_to(".", target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert "an entry leads outside the project" in message
    assert "runs" in message
    assert str(outside.resolve()) in message


def test_plugin_alias_forces_artifact_scope_rescan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-plugin arrival rechecks a plugin tree instead of pruning it."""
    project = tmp_path / "project"
    outside = tmp_path / "outside-runs"
    outside.mkdir()
    plugins_dir = project / ".amussis" / "plugins"
    vendor = plugins_dir / "vendor"
    vendor.mkdir(parents=True)
    (vendor / "runs").symlink_to(outside, target_is_directory=True)
    plugin_file = outside / "local_plugin.py"
    plugin_file.write_text("x = 1\n", encoding="utf-8")
    (plugins_dir / "local_plugin.py").symlink_to(plugin_file)
    (project / ".amussis" / "alias").symlink_to(plugins_dir, target_is_directory=True)
    _ordered_scandir(monkeypatch, project / ".amussis", reverse=False)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert "an entry leads outside the project" in message
    assert "runs" in message
    assert str(outside.resolve()) in message


def test_plugin_bytecode_directory_name_is_case_insensitive(tmp_path: Path) -> None:
    """Case-insensitive filesystems still judge the bytecode write directory."""
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    cache = project / ".amussis" / "plugins" / "__PYCACHE__"
    cache.mkdir(parents=True)
    target = outside / "local.cpython-314.pyc"
    target.write_bytes(b"\x00")
    (cache / "local.cpython-314.pyc").symlink_to(target)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert "an entry leads outside the project" in message
    assert "local.cpython-314.pyc" in message
    assert str(target.resolve()) in message


@pytest.mark.parametrize(
    "reverse",
    [False, True],
    ids=["scandir-ascending", "scandir-descending"],
)
def test_plugin_scope_is_identity_based_for_either_scandir_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reverse: bool,
) -> None:
    """``.amussis/alias -> plugins`` keeps the read-only plugin scope.

    The same canonical plugin directory is reached first as ``plugins`` or
    first through ``alias``; both orders allow the documented escaping
    ``plugins/local_plugin.py`` link.  Kills arrival-order scope: the
    descending order used to scan the alias target without plugin scope and
    refuse the file.
    """
    project = tmp_path / "project"
    outside = tmp_path / "plugin-source"
    outside.mkdir()
    plugin = outside / "local_plugin.py"
    plugin.write_text("x = 1\n", encoding="utf-8")
    state_dir = project / ".amussis"
    plugins_dir = state_dir / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "local_plugin.py").symlink_to(plugin)
    (state_dir / "alias").symlink_to("plugins", target_is_directory=True)

    _ordered_scandir(monkeypatch, state_dir, reverse=reverse)

    cli_mod._refuse_untrusted_state_dir(project)


def test_refusal_names_the_followed_link_that_reached_the_escaping_entry(
    tmp_path: Path,
) -> None:
    """An escape reached through ``.amussis/logs -> ..`` prints its provenance.

    The offending link is ``staging/vendor`` (a real descendant of the
    followed directory), so the refusal must carry the followed link through
    real descendants: ``link:`` names the offender, ``target:`` the outside
    tree, and ``via:`` the ``.amussis/logs`` link before ``project:``.  Kills
    a walk that drops provenance at the first real child or prints the
    resolved target in place of the followed link.
    """
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (state_dir / "logs").symlink_to("..", target_is_directory=True)
    escaping = project / "staging" / "vendor"
    escaping.parent.mkdir()
    escaping.symlink_to(outside, target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert excinfo.value.code == "blocked"
    assert "an entry leads outside the project" in message
    lines = message.splitlines()
    via_lines = [line for line in lines if line.strip().startswith("via:")]
    assert len(via_lines) == 1
    via = via_lines[0].split("via:", 1)[1].strip().replace("\\", "/")
    assert ".amussis/logs" in via
    link_line = next(line for line in lines if line.strip().startswith("link:"))
    assert str(escaping) in link_line
    target_line = next(line for line in lines if line.strip().startswith("target:"))
    assert str(outside.resolve()) in target_line
    project_line = next(line for line in lines if line.strip().startswith("project:"))
    assert lines.index(via_lines[0]) < lines.index(project_line)


def test_state_tree_self_cycle_terminates_under_the_budgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``.amussis/self -> .`` is visited once, not re-scanned forever.

    The visited set is observable through ``os.scandir``: two calls (one per
    gate layer) and no scan of the cycle target again.  Kills a walk that
    pushes the same directory repeatedly until the directory budget fires.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (state_dir / "self").symlink_to(".", target_is_directory=True)
    _patch_small_walk_budgets(monkeypatch)
    scanned: list[Path] = []
    _record_scandir(monkeypatch, scanned)

    cli_mod._refuse_untrusted_state_dir(project)

    assert len(scanned) == 2
    assert {path.resolve() for path in scanned} == {state_dir.resolve()}


def test_state_tree_parent_cycle_terminates_under_the_budgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``.amussis/up -> ..`` scans the project root once and stops.

    Three scans: top-level ``.amussis``, nested ``.amussis`` and the project
    root; the root's ``.amussis`` is already visited.  Kills a walk that
    re-enters the state dir through the parent link.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (state_dir / "up").symlink_to("..", target_is_directory=True)
    _patch_small_walk_budgets(monkeypatch)
    scanned: list[Path] = []
    _record_scandir(monkeypatch, scanned)

    cli_mod._refuse_untrusted_state_dir(project)

    assert len(scanned) == 3
    assert {path.resolve() for path in scanned} == {
        state_dir.resolve(),
        project.resolve(),
    }


def test_two_link_directory_cycle_is_refused_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``a -> b`` plus ``b -> a`` is unresolvable, so it fails closed.

    A non-strict ``resolve`` leaves this partially resolved on Python 3.13+;
    the strict second pass must turn it into the existing loop refusal rather
    than return a usable path.  Kills a resolver that only catches a raise
    from the first pass.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (state_dir / "a").symlink_to("b", target_is_directory=True)
    (state_dir / "b").symlink_to("a", target_is_directory=True)
    _patch_small_walk_budgets(monkeypatch)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert excinfo.value.code == "blocked"
    assert "symlink loop or cannot be resolved" in str(excinfo.value)


def test_clean_two_thousand_directory_project_keeps_the_pinned_scan_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clean 2,000-directory project is verified with exactly 2,004 scans.

    Fixture shape: ``.amussis/logs -> ..`` plus 2,000 directories under
    ``src/``.  The count is the measured acceptance pin -- top-level
    ``.amussis``, nested ``.amussis``, project root, ``src`` and the 2,000
    leaves -- so a widening or duplicated walk changes it.  The unique set
    also pins that no directory is visited twice within a layer.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (state_dir / "logs").symlink_to("..", target_is_directory=True)
    source = project / "src"
    source.mkdir()
    for index in range(2000):
        (source / f"dir-{index:04d}").mkdir()

    scanned: list[Path] = []
    _record_scandir(monkeypatch, scanned)

    cli_mod._refuse_untrusted_state_dir(project)

    assert len(scanned) == 2004
    expected = {
        state_dir.resolve(),
        project.resolve(),
        source.resolve(),
        *((source / f"dir-{index:04d}").resolve() for index in range(2000)),
    }
    assert {path.resolve() for path in scanned} == expected


def test_partially_resolved_symlink_loop_is_refused_by_the_link_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A partial ``Path.resolve`` result is refused by ``_resolve_state_link``.

    Python 3.13+ returns a partially resolved path for a loop instead of
    raising; the resolver must run the same strict second pass as
    ``resolve_state_path``.  Kills the 3.11/3.12-only resolver that returns
    the partial path as usable.
    """
    project = tmp_path / "project"
    state_file = project / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True)
    state_file.symlink_to(state_file.name)
    real_resolve = Path.resolve

    def resolve_with_partial_loop(self: Path, *args, **kwargs) -> Path:
        strict = kwargs.get("strict", args[0] if args else False)
        if self == state_file:
            if strict:
                raise OSError("Too many levels of symbolic links")
            return state_file
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_with_partial_loop)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._resolve_state_link(state_file, root=project)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "symlink loop or cannot be resolved" in str(excinfo.value)
