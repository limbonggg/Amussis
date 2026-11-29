"""CLI state-path hardening pins for the re-anchor trust boundary."""

from __future__ import annotations

import json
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
