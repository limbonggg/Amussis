"""Regression tests for the per-test state-directory sandbox.

Without the autouse ``isolated_state_directory`` fixture these paths resolve to
the developer's own ``.amussis/`` and command-level tests write real user
state.  Each assertion here is one of the resolutions that used to leak.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.base.search.query_paths import query_file_path
from amussis.engine._state.progression import append_progression_event, progression_path
from amussis.intelligence.review.context_holistic.budget.patterns_core import (
    _annotation_name,
)
from amussis.state_io import get_state_dir, get_state_file
from amussis.tests import _hermetic_state
from amussis.tests._hermetic_state import (
    REPO_ROOT,
    REPO_STATE_DIR,
    StateWriteViolation,
)

_ALLOWED_LITERAL_SITES: dict[str, set[str]] = {
    "amussis/app/commands/plugins.py": {"_default_plugins_dir", "_plugins_list"},
    "amussis/app/runners/triage/orchestrator_codex_pipeline.py": {
        "run_codex_pipeline"
    },
    "amussis/app/commands/helpers/state_tree_containment.py": {
        "refuse_nested_state_entries",
        "refuse_untrusted_state_top_level",
    },
    "amussis/cli.py": {
        "_explicit_state_escapes_pre_anchor",
    },
}

_PATH_CONSTRUCTORS = frozenset(
    {
        "Path",
        "PurePath",
        "PosixPath",
        "WindowsPath",
        "join",
        "joinpath",
        "abspath",
        "realpath",
    }
)


def _names_state_directory(node: ast.AST) -> bool:
    """True when *node* is a constant spelling the state directory itself."""
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and (
            node.value == ".amussis"
            or node.value.startswith((".amussis/", ".amussis\\"))
        )
    )


def _string_assignment_targets(node: ast.stmt) -> list[ast.Name]:
    if isinstance(node, ast.Assign):
        return [target for target in node.targets if isinstance(target, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target]
    return []


def _string_constant_table(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "literal"`` bindings (constant propagation).

    H6: the tree already carries the seed spelling --
    ``engine/_state/persistence_paths.py`` binds ``_STATE_DIR_NAME =
    ".amussis"``.  A construction ``root / _STATE_DIR_NAME`` built from that
    variable escaped the literal-site ratchet completely.  Only simple
    module-level string assignments are propagated (no control flow, no
    mutation analysis): enough to close the variable spelling without
    pretending to be a dataflow engine.
    """
    table: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            for target in _string_assignment_targets(node):
                table[target.id] = value.value
    return table


def _constant_string_value(node: ast.AST, table: dict[str, str]) -> str | None:
    """Fold *node* to a string via literals, ``+`` concat and *table*."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return table.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _constant_string_value(node.left, table)
        right = _constant_string_value(node.right, table)
        if left is not None and right is not None:
            return left + right
    return None


def _names_state_directory_resolved(
    node: ast.AST, table: dict[str, str]
) -> bool:
    """True when *node* folds (via *table*) to the state directory name."""
    value = _constant_string_value(node, table)
    return value is not None and (
        value == ".amussis" or value.startswith((".amussis/", ".amussis\\"))
    )


def _fstring_names_state_directory(node: ast.JoinedStr) -> bool:
    """True when a literal part of *node* is ``/.amussis`` or below.

    ``f"{root}/.amussis/plan.json"`` is an ``ast.JoinedStr``, so neither the
    ``BinOp`` nor the ``Call`` branch sees it -- the same blind spot that hid
    ``viz._cmd_viz``.  Only a leading ``/`` is stripped: a message that merely
    *mentions* the directory does not become a construction.
    """
    for value in node.values:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            text = value.value.lstrip("/")
            if text == ".amussis" or text.startswith((".amussis/", ".amussis\\")):
                return True
    return False


def _side_names_state_directory(
    side: ast.AST, table: dict[str, str]
) -> bool:
    return _names_state_directory(side) or _names_state_directory_resolved(
        side, table
    )


def _argument_mentions_state(argument: ast.AST, table: dict[str, str]) -> bool:
    return any(
        _names_state_directory(inner)
        or _names_state_directory_resolved(inner, table)
        for inner in ast.walk(argument)
    )


def _builds_state_path(node: ast.AST, table: dict[str, str] | None = None) -> bool:
    """True for ``x / ".amussis"`` and ``Path(".amussis/...")`` forms.

    Matching only the ``/`` join left a real construction invisible:
    ``app/commands/viz.py`` does ``Path(getattr(args, "output", None) or
    ".amussis/treemap.html")``.  The write guard catches the write, so it
    cannot corrupt state, but a test driving ``viz`` without ``--output``
    fails instead of being isolated -- that is a gap, not a safety net.
    """
    if isinstance(node, ast.JoinedStr):
        return _fstring_names_state_directory(node)
    resolved_table = table or {}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return any(
            _side_names_state_directory(side, resolved_table)
            for side in (node.left, node.right)
        )
    if not isinstance(node, ast.Call):
        return False
    if _annotation_name(node.func) not in _PATH_CONSTRUCTORS:
        return False
    return any(
        _argument_mentions_state(argument, resolved_table)
        for argument in node.args
    )


def _first_expression(source: str) -> ast.AST:
    """Parse *source* and return its single expression statement's value."""
    statement = ast.parse(source).body[0]
    assert isinstance(statement, ast.Expr), f"expected an expression: {source}"
    return statement.value

def test_builds_state_path_sees_fstring_constructions() -> None:
    """An f-string path is a construction, a sentence mentioning one is not.

    ``f"{root}/.amussis/plan.json"`` parses as ``ast.JoinedStr``, which the
    ``BinOp`` and ``Call`` branches both miss -- the blind spot that already hid
    ``viz._cmd_viz``.  The predicate must catch it without flagging help text
    that merely names the directory, or the ratchet's allowlist fills with
    docstrings.
    """
    assert _builds_state_path(_first_expression('f"{root}/.amussis/plan.json"'))
    assert not _builds_state_path(_first_expression('f"wrote nothing to .amussis yet"'))


def test_builds_state_path_sees_joinpath_constructions() -> None:
    """``Path(root).joinpath(".amussis/...")`` is the same construction.

    ``joinpath`` was missing from ``_PATH_CONSTRUCTORS``: the audit saw
    ``Path(".amussis/...")`` and ``x / ".amussis"`` but wrote through
    ``Path(root).joinpath(".amussis/plan.json")`` without a finding, so a new
    production site could escape the sandbox ratchet through the method form.
    """
    assert _builds_state_path(
        _first_expression('Path("root").joinpath(".amussis/plan.json")')
    )
    assert not _builds_state_path(
        _first_expression('Path("root").joinpath("plan.json")')
    )


def _production_literal_sites() -> set[tuple[str, str]]:
    """``(file, enclosing scope)`` for every production state-directory path.

    Matching only the *path construction* is what makes this a usable ratchet: a
    bare substring search over string constants returns 45 sites, of which 35
    are docstrings and CLI help text.  ``x / ".amussis"`` and
    ``Path(".amussis/...")`` are the constructions that actually name the
    directory.
    """
    sites: set[tuple[str, str]] = set()
    package = REPO_ROOT / "amussis"
    for path in sorted(package.rglob("*.py")):
        relative = path.relative_to(package.parent).as_posix()
        if "/tests/" in f"/{relative}" or path.name == "conftest.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        table = _string_constant_table(tree)
        for node in ast.walk(tree):
            if _builds_state_path(node, table):
                sites.add((relative, _enclosing_scope(tree, node)))
    return sites

def _scope_span_if_contains(scope: ast.AST, target: ast.AST) -> int | None:
    span = 0
    found = False
    for child in ast.walk(scope):
        span += 1
        if child is target:
            found = True
    return span if found else None


def _enclosing_scope(tree: ast.AST, target: ast.AST) -> str:
    """Return the dotted name of the innermost def/class holding *target*."""
    best: tuple[int, str] = (-1, "<module>")
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        span = _scope_span_if_contains(node, target)
        if span is None:
            continue
        if best[0] == -1 or span < best[0]:
            best = (span, node.name)
    return best[1]

def _module_source_path(module_name: str) -> str:
    """Repo-relative source path of *module_name* (packages map to ``__init__``)."""
    module = importlib.import_module(module_name)
    source_file = module.__file__
    if source_file is None:
        raise AssertionError(f"{module_name} is not a file-backed module")
    source = Path(source_file).resolve()
    return source.relative_to(REPO_ROOT).as_posix()

def _sandboxed_sites() -> set[tuple[str, str]]:
    """Every ``(module_path, scope)`` the sandbox actually covers.

    Derived from the registries, never restated: a hardcoded second copy drifts
    out of lockstep the moment a resolver is added (that is how
    ``discovery.load_all`` was missed once already).
    """
    sites = {
        (_module_source_path(module), attribute)
        for module, attribute in _hermetic_state.STATE_PATH_RESOLVERS
    }
    root_paths = {
        _module_source_path(module) for module in _hermetic_state.STATE_ROOT_MODULES
    }
    sites |= {
        (site_module, scope)
        for site_module, scope in _production_literal_sites()
        if site_module in root_paths
    }
    return sites

def test_every_state_directory_literal_is_sandboxed_or_explicitly_allowed() -> None:
    """A new ``.amussis`` path construction must be classified here.

    The sandbox moves the resolvers in
    ``amussis/tests/_hermetic_state.py:STATE_PATH_RESOLVERS``; anything that
    builds the path inline escapes it.  This ratchet forces the author of a new
    site to either route it through a resolver or record the decision, instead
    of silently reintroducing the leak this suite was fixed for.
    """
    allowed = {
        (module, scope)
        for module, scopes in _ALLOWED_LITERAL_SITES.items()
        for scope in scopes
    }
    unexpected = sorted(_production_literal_sites() - allowed - _sandboxed_sites())
    assert unexpected == [], (
        "new .amussis path construction(s) not covered by the test sandbox:\n"
        + "\n".join(f"  {module} :: {scope}" for module, scope in unexpected)
        + "\nRoute the path through a resolver in "
        "amussis/tests/_hermetic_state.py:STATE_PATH_RESOLVERS (or add the "
        "module to STATE_ROOT_MODULES), or record the decision in "
        "_ALLOWED_LITERAL_SITES."
    )

def _aliased_project_root_imports(module_name: str) -> list[str]:
    source_file = importlib.import_module(module_name).__file__
    assert source_file is not None, f"{module_name} is not file-backed"
    source = Path(source_file).read_text(encoding="utf-8")
    aliased: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ImportFrom):
            continue
        aliased.extend(
            f"{module_name} :: {alias.asname}"
            for alias in node.names
            if alias.name == "get_project_root" and alias.asname
        )
    return aliased


def test_root_modules_import_get_project_root_unaliased() -> None:
    """Root sandboxing is name-keyed, so an ``as`` alias would escape it.

    ``install_state_sandbox`` rebinds ``module.get_project_root``.  A root
    module that imported it as ``get_project_root as _root`` would keep calling
    the real function while ``_sandboxed_sites()`` still marked every site in
    that module covered -- the same aliasing hole closed for the resolvers earlier,
    left open on the root side.  Pinning the import shape keeps it closed
    without a general identity rebind, which would need every root module's
    private call sites enumerated.
    """
    aliased = [
        site
        for module_name in _hermetic_state.STATE_ROOT_MODULES
        for site in _aliased_project_root_imports(module_name)
    ]
    assert aliased == [], (
        "root modules must import get_project_root unaliased so the sandbox can "
        "rebind it:\n" + "\n".join(f"  {site}" for site in aliased)
    )

def test_ratchet_anchors_on_the_repo_root_not_the_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ratchet must still find the tree when ``.amussis`` is a symlink.

    ``REPO_STATE_DIR`` is the *resolved* state directory, so its ``.parent`` is
    the link target's parent -- not the checkout -- on exactly the layout the
    fix supports.  Anchoring the scan there made ``rglob`` return nothing
    (a vacuous pass) and ``_module_source_path`` raise ``ValueError``.
    """
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(
        sys.modules[__name__],
        "REPO_STATE_DIR",
        (elsewhere / ".amussis").resolve(),
    )

    sites = _production_literal_sites()
    assert sites, "the ratchet scanned the wrong tree and found nothing"
    assert _module_source_path("amussis.app.commands.viz") == (
        "amussis/app/commands/viz.py"
    )

def test_state_dir_resolves_inside_the_sandbox(tmp_path: Path) -> None:
    state_dir = get_state_dir()
    assert state_dir == tmp_path / ".amussis"
    assert not state_dir.resolve().is_relative_to(REPO_STATE_DIR)

def test_plan_progression_and_query_defaults_follow_the_sandbox(tmp_path: Path) -> None:
    from amussis.engine.plan_state import get_plan_file

    sandbox = tmp_path / ".amussis"
    assert get_state_file() == sandbox / "state.json"
    assert progression_path() == sandbox / "progression.jsonl"
    assert query_file_path() == sandbox / "query.json"
    assert get_plan_file() == sandbox / "state.json"

def test_progression_append_lands_in_the_sandbox(tmp_path: Path) -> None:
    """The *write* target follows the sandbox, not just the path getter.

    Asserting only that the sandbox file exists would stay green if
    ``append_progression_event`` kept its own target while ``progression_path``
    was redirected.  The real log's size and mtime pin the actual write.
    """
    real_log = REPO_STATE_DIR / "progression.jsonl"
    before = real_log.stat() if real_log.exists() else None

    append_progression_event(
        {"event_type": "sandbox_probe", "timestamp": "2026-01-01T00:00:00+00:00"}
    )

    assert (tmp_path / ".amussis" / "progression.jsonl").exists()
    after = real_log.stat() if real_log.exists() else None
    if before is None:
        assert after is None, "append created the developer's real progression log"
    else:
        assert after is not None, "append removed the developer's real progression log"
        assert (after.st_size, after.st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        ), "append wrote into the developer's real progression log"

def test_config_file_resolves_inside_the_sandbox(tmp_path: Path) -> None:
    """``load_config`` also *migrates* legacy state files, so this is a write path."""
    from amussis.base.config import _default_config_file

    assert _default_config_file() == tmp_path / ".amussis" / "config.json"

def test_config_migration_writes_into_the_sandbox(tmp_path: Path) -> None:
    """Pin the migration *write*, not just the path getter.

    ``load_config`` with no ``config.json`` calls ``_migrate_from_state_files``,
    which globs ``state-*.json`` and saves the merged config back.  Asserting
    only ``_default_config_file()`` stays green even if that save targets the
    real directory, because an empty sandbox finds no state file to migrate.
    Seeding one makes the write actually happen.
    """
    from amussis.base.config import load_config

    sandbox = tmp_path / ".amussis"
    sandbox.mkdir()
    (sandbox / "state-python.json").write_text(
        json.dumps({"config": {"review_max_age_days": 7}}), encoding="utf-8"
    )

    load_config()

    migrated = sandbox / "config.json"
    assert migrated.exists(), "migration did not write into the sandbox"
    assert json.loads(migrated.read_text(encoding="utf-8"))["review_max_age_days"] == 7

_ALIASED_RESOLVER_PROBE = """
import sys
from pathlib import Path

# Bind the aliases *before* the sandbox installs.  This is the ordering that
# broke: a module imported after the install picks up the definition site's
# wrapper, so it works either way and hides the bug.
from amussis.intelligence.review.runtime.paths import (
    blind_packet_path as _blind_packet_path,
    review_packet_dir as _review_packet_dir,
    subagent_runs_dir as _subagent_runs_dir,
)

import amussis.tests._hermetic_state as hermetic

hermetic.install_state_sandbox()
sandbox = Path(sys.argv[1])
hermetic.activate_state_sandbox(sandbox)
state = sandbox / ".amussis"

cases = {
    # ``blind_packet_path`` takes a required run stamp, so the probe supplies
    # one: what is under test is the alias *rebind* (does the call land inside
    # the sandbox), not the file name, and a stamp keeps the stamped branch live.
    "_blind_packet_path": _blind_packet_path(stamp="probe-run"),
    "_review_packet_dir": _review_packet_dir(),
    "_subagent_runs_dir": _subagent_runs_dir(),
}
bad = {name: str(value) for name, value in cases.items() if not value.is_relative_to(state)}
assert not bad, bad
print("OK")
"""

def test_aliased_resolver_imports_follow_the_sandbox(tmp_path: Path) -> None:
    """``from x import f as _f`` must be rebound too, not just ``import f``.

    The probe binds the review-path resolvers under private aliases before
    the sandbox installs.  Keying the rebind on the attribute *name* leaves an
    alias calling the real function, so its writes go to the developer's
    ``.amussis/``.

    Runs in a subprocess because the ordering is the whole point: modules
    imported *after* ``install_state_sandbox`` inherit the wrapper from the
    definition site and pass even with the name-keyed bug.  Only a process that
    imports them first reproduces it.
    """
    result = subprocess.run(
        [sys.executable, "-c", _ALIASED_RESOLVER_PROBE, str(tmp_path)],
        cwd=REPO_ROOT,
        env={**os.environ, **_hermetic_state.child_sandbox_env()},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK", result.stdout

@pytest.fixture
def fake_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Point the guard at a throwaway directory instead of the checkout's.

    ``.amussis/`` is gitignored, so it does not exist on a clean checkout and
    a guard test that assumed it would pass only in a developer's working tree.
    The guard reads these two module globals at call time, so rebinding them is
    the whole seam.
    """
    fake = tmp_path / "fake_state"
    fake.mkdir()
    monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR", fake.resolve())
    monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR_LINK", fake)
    return fake

def test_repo_state_dir_resolves_a_symlinked_amussis(tmp_path: Path) -> None:
    """The constant itself must be fully resolved, not just the comparisons.

    Loading a copy of the module from a fake checkout whose ``.amussis`` is a
    symlink is the only way to observe this: in a real checkout the directory is
    not a link, so every assertion on the live constant passes either way.  With
    the pre-fix definition (``... / ".amussis"``, unresolved) the first
    assertion below fails, which is exactly the state that disabled both layers.
    """
    checkout = tmp_path / "checkout"
    (checkout / "amussis" / "tests").mkdir(parents=True)
    real_state = tmp_path / "real_state"
    real_state.mkdir()
    (checkout / ".amussis").symlink_to(real_state, target_is_directory=True)

    module_path = checkout / "amussis" / "tests" / "_hermetic_state.py"
    module_path.write_text(
        Path(_hermetic_state.__file__).read_text(encoding="utf-8"), encoding="utf-8"
    )
    spec = importlib.util.spec_from_file_location("_hermetic_state_probe", module_path)
    assert spec is not None and spec.loader is not None
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)

    assert probe.REPO_ROOT == checkout.resolve()
    assert probe.REPO_STATE_DIR == real_state.resolve()
    assert probe.REPO_STATE_DIR != checkout / ".amussis"

def test_symlinked_state_directory_is_still_guarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``.amussis`` symlink must not disable both layers at once.

    ``REPO_STATE_DIR`` used to resolve ``__file__`` but not its final
    component.  With ``.amussis -> /elsewhere`` the constant named the link
    while every candidate resolved to the target, so ``is_relative_to`` was
    false: the resolver redirect passed paths through untouched *and* the guard
    returned ``None``.  Both layers were off, and the write landed for real.
    """
    checkout = tmp_path / "checkout"
    real_state = tmp_path / "real_state"
    checkout.mkdir()
    real_state.mkdir()
    (checkout / ".amussis").symlink_to(real_state, target_is_directory=True)

    resolved = (checkout / ".amussis").resolve()
    assert resolved == real_state

    monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR", resolved)
    monkeypatch.setattr(
        _hermetic_state, "REPO_STATE_DIR_LINK", checkout / ".amussis"
    )

    assert _hermetic_state._guard_target(checkout / ".amussis" / "plan.json")
    assert _hermetic_state._guard_target(real_state / "plan.json")

    assert not (checkout / ".amussis" / "plan.json").resolve().is_relative_to(
        checkout / ".amussis"
    )

def test_guard_refuses_a_chdir_relative_write(fake_state_dir: Path) -> None:
    """A relative name after ``chdir`` names no ``.amussis`` component.

    The guard's old substring pre-filter returned early for ``p-rel.txt``, so
    ``os.chdir`` into the state directory made every relative write invisible.
    """
    previous = Path.cwd()
    os.chdir(fake_state_dir)
    try:
        probe = Path("guard-probe-chdir.tmp")
        with pytest.raises(StateWriteViolation, match="writes real user state"):
            probe.write_text("{}", encoding="utf-8")
        assert not (fake_state_dir / probe).exists()
    finally:
        os.chdir(previous)

def test_guard_refuses_a_write_through_a_symlink_alias(
    tmp_path: Path, fake_state_dir: Path
) -> None:
    """An alias path carries no ``.amussis`` text but resolves into it."""
    alias = tmp_path / "alias-realstate"
    alias.symlink_to(fake_state_dir, target_is_directory=True)

    probe = alias / "guard-probe-alias.tmp"
    with pytest.raises(StateWriteViolation, match="writes real user state"):
        probe.write_text("{}", encoding="utf-8")
    assert not (fake_state_dir / probe.name).exists()

def test_guard_violation_is_not_swallowed_by_except_exception(
    fake_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard must not raise something production catches as routine.

    ``maybe_append_entered_planning`` and ``maybe_append_execution_drain`` wrap
    their append in ``except Exception`` and log "Failed to append ...".  With a
    ``RuntimeError`` guard those two returned *normally* on a blocked write --
    reporting a prevented violation as success.  A ``BaseException`` subclass
    passes through ``except Exception`` untouched.
    """
    assert issubclass(StateWriteViolation, BaseException)
    assert not issubclass(StateWriteViolation, Exception)

    def write_inside_except_exception() -> None:
        try:
            (fake_state_dir / "plan.json").write_text("{}", encoding="utf-8")
        except Exception:  # noqa: BLE001 - the point is that this does NOT catch it
            return

    with pytest.raises(StateWriteViolation):
        write_inside_except_exception()

    from amussis.engine._state import progression_io as progression_mod
    from amussis.engine._state.progression import maybe_append_entered_planning

    monkeypatch.setattr(
        progression_mod,
        "progression_path",
        lambda: fake_state_dir / "progression.jsonl",
    )
    with pytest.raises(StateWriteViolation):
        maybe_append_entered_planning(
            None,
            {"refresh_state": {"lifecycle_phase": "plan"}, "clusters": {}, "queue": []},
            source_command="probe",
            trigger_action="probe",
            issue_ids=None,
            phase_before="execute",
        )

@pytest.mark.skipif(
    os.name != "posix", reason="dir_fd and /proc/self/fd are POSIX-only"
)
def test_guard_refuses_a_dir_fd_relative_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``dir_fd`` moves the real target out of the path argument.

    ``os.remove("plan.json", dir_fd=<real dir fd>)`` names nothing recognisable
    in ``args[0]``; ignoring the fd let a caller delete the real plan through
    the guard.  The victim is created before the guard is pointed at the
    directory, so the setup write itself is not the thing under test.
    """
    fake = tmp_path / "fake_state"
    fake.mkdir()
    victim = fake / "plan.json"
    victim.write_text('{"real": true}', encoding="utf-8")

    monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR", fake.resolve())
    monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR_LINK", fake)

    fd = os.open(fake, os.O_RDONLY)
    try:
        with pytest.raises(StateWriteViolation, match="writes real user state"):
            os.remove("plan.json", dir_fd=fd)
        with pytest.raises(StateWriteViolation, match="writes real user state"):
            os.mkdir("sub", dir_fd=fd)
    finally:
        os.close(fd)

    assert victim.exists(), "the guard let a dir_fd-relative delete through"

def test_guard_reports_the_test_line_not_the_hook(
    fake_state_dir: Path, tmp_path: Path
) -> None:
    """The reported writer must be the caller, not ``_hermetic_state.py``.

    ``extract_stack()[:-2]`` left the audit hook as the innermost frame, so
    every write issued directly from test code was reported as
    ``_hermetic_state.py:NNN:_audit_hook`` -- a location nobody can act on.
    """
    with pytest.raises(StateWriteViolation) as excinfo:
        (fake_state_dir / "probe.tmp").write_text("{}", encoding="utf-8")

    message = str(excinfo.value)
    writer = message.split("Writer:", 1)[1]
    assert "test_hermetic_state.py" in writer
    assert "_audit_hook" not in writer

def test_state_resolution_follows_a_subdirectory_cwd(tmp_path: Path) -> None:
    """``cd amussis && pytest tests`` must still be sandboxed.

    ``get_project_root()`` is CWD-derived, so from a subdirectory production
    resolves state to ``<checkout>/amussis/.amussis`` -- a *different*
    directory from the checkout's own, which a static anchor alone leaves
    unrelocated and unguarded.
    """
    subdirectory = REPO_ROOT / "amussis"
    previous = Path.cwd()
    os.chdir(subdirectory)
    try:
        state_dir = get_state_dir()
        assert state_dir == tmp_path / ".amussis", (
            "state was not relocated for a subdirectory CWD"
        )
        assert (
            _hermetic_state._guard_target(
                REPO_ROOT / "amussis" / ".amussis" / "plan.json"
            )
            is not None
        )
    finally:
        os.chdir(previous)

    explicit = tmp_path / "explicit"
    with runtime_scope(RuntimeContext(project_root=explicit)):
        assert get_state_dir() == explicit / ".amussis"

_COLLECTION_PLUGIN_PROBE = """
import os
import sys
from pathlib import Path

marker = Path(sys.argv[1])
managed = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
    "TREE_SITTER_LANGUAGE_PACK_CACHE_DIR",
    "RUSTUP_HOME",
    "AMUSSIS_TRUST_PLUGINS",
)

# The exact environment the CLI tells operators to set.
os.environ["AMUSSIS_TRUST_PLUGINS"] = "1"
before = {name: os.environ.get(name) for name in managed}

import amussis.conftest as conf

conf.pytest_configure(None)

sandbox_home = Path(os.environ["HOME"])
assert Path.home() == sandbox_home, "Path.home() still reads the real profile"
assert before["HOME"] != str(sandbox_home)
for name in managed[:10]:
    value = os.environ.get(name)
    assert value is not None, name
    assert Path(value).is_relative_to(sandbox_home), (name, value)
rustup_home = Path(os.environ["RUSTUP_HOME"])
assert rustup_home.is_relative_to(sandbox_home), rustup_home
assert (
    rustup_home / "toolchains" / "sentinel-toolchain"
).exists(), "real toolchain was not linked into the sandbox"
assert (
    rustup_home / "settings.toml"
).read_text(encoding="utf-8") == 'default_toolchain = "sentinel-toolchain"\\n'

import amussis.tests._hermetic_state as hermetic

session = hermetic._SESSION_STATE_DIR
assert session is not None, "pytest_configure did not arm a session sandbox"
assert os.environ.get("AMUSSIS_TRUST_PLUGINS") is None, (
    "collection ran with the operator's trust opt-in still exported"
)

# Plant a plugin exactly where discovery will look, so this exercises the
# execute-or-not decision rather than a missing directory.
plugin_dir = session / "plugins"
plugin_dir.mkdir(parents=True, exist_ok=True)
(plugin_dir / "zz_probe.py").write_text(
    f"open({str(marker)!r}, 'w').write('executed')\\n", encoding="utf-8"
)

from amussis.languages._framework.registry.discovery import (
    load_all,
    reset_runtime_state,
)

# ``load_all`` is a no-op once discovery has run in this interpreter, and the
# imports above almost certainly triggered it. Resetting the runtime state is
# the supported way to force a real load -- there is deliberately no
# ``force_reload`` parameter, because a destructive reload drops every
# spec-only language (their registration is an import-time side effect).
reset_runtime_state()
load_all()

assert not marker.exists(), "a plugin executed during the collection phase"
conf.pytest_unconfigure(None)
after = {name: os.environ.get(name) for name in managed}
assert after == before, (before, after)
print("OK")
"""

def _fake_real_home_env(root: Path) -> dict[str, str]:
    """Create a fake real profile with ``.rustup`` and return its environment."""
    real_home = root / "real-home"
    real_rustup = real_home / ".rustup"
    (real_rustup / "toolchains" / "sentinel-toolchain").mkdir(parents=True)
    (real_rustup / "settings.toml").write_text(
        'default_toolchain = "sentinel-toolchain"\n', encoding="utf-8"
    )
    env = {
        "HOME": str(real_home),
        "USERPROFILE": str(real_home),
        "APPDATA": str(real_home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(real_home / "AppData" / "Local"),
        "XDG_CONFIG_HOME": str(real_home / ".config"),
        "XDG_CACHE_HOME": str(real_home / ".cache"),
        "XDG_DATA_HOME": str(real_home / ".local" / "share"),
        "XDG_STATE_HOME": str(real_home / ".local" / "state"),
        "XDG_RUNTIME_DIR": str(real_home / "run"),
        "TREE_SITTER_LANGUAGE_PACK_CACHE_DIR": str(real_home / ".cache" / "ts"),
    }
    return env


def test_collection_phase_cannot_execute_a_user_plugin(tmp_path: Path) -> None:
    """Plugin discovery runs at *module scope*, i.e. during collection.

    Four test modules call ``load_all()`` at import time.  With
    ``AMUSSIS_TRUST_PLUGINS=1`` exported, discovery executed
    ``<project root>/.amussis/plugins/*.py`` -- arbitrary code out of the
    developer's real plugin directory, under ``--collect-only``.  Fixture bodies
    run too late to stop it, so ``pytest_configure`` arms first.  The probe also
    proves the collection-time home/RUSTUP_HOME override and its restoration
    on ``pytest_unconfigure``.
    """
    marker = tmp_path / "plugin-executed.marker"
    fake_home_env = _fake_real_home_env(tmp_path)
    env = {
        **os.environ,
        **_hermetic_state.child_sandbox_env(),
        **fake_home_env,
        "AMUSSIS_TRUST_PLUGINS": "1",
    }
    env.pop("RUSTUP_HOME", None)
    result = subprocess.run(
        [sys.executable, "-c", _COLLECTION_PLUGIN_PROBE, str(marker)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("OK"), result.stdout
    assert not marker.exists()


def test_collection_phase_sandboxes_home_before_module_imports(
    tmp_path: Path,
) -> None:
    """Module-scope home reads happen after the collection sandbox is armed.

    ``isolated_user_environment`` is function-scoped, so before this the first
    import-time read of ``Path.home()``/``XDG_*`` still saw the developer's
    real profile.  Run a real pytest collection and assert the imported module
    observed the sandbox, while the driver sees its original environment
    restored once pytest unconfigures.
    """
    fake_home_env = _fake_real_home_env(tmp_path)
    real_home = Path(fake_home_env["HOME"])
    probe_root = tmp_path / "probe"
    probe_root.mkdir()
    observed = tmp_path / "observed.json"
    names = (*fake_home_env, "RUSTUP_HOME")
    probe = probe_root / "test_import_time_home.py"
    probe.write_text(
        "import json\n"
        "import os\n"
        "from pathlib import Path\n"
        f"names = {names!r}\n"
        f"Path({str(observed)!r}).write_text(\n"
        "    json.dumps({name: os.environ.get(name) for name in names}),\n"
        "    encoding='utf-8',\n"
        ")\n"
        f"real_home = Path({str(real_home)!r})\n"
        "assert Path.home() != real_home, 'import saw the real HOME'\n"
        "for name in names[1:-1]:\n"
        "    value = os.environ.get(name)\n"
        "    assert value is not None, name\n"
        "    assert not Path(value).is_relative_to(real_home), (name, value)\n"
        "assert not Path(os.environ['RUSTUP_HOME']).is_relative_to(real_home)\n"
        "def test_placeholder() -> None:\n"
        "    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    managed = (*names, "AMUSSIS_TRUST_PLUGINS")
    driver = (
        "import os\n"
        "import pytest\n"
        f"names = {managed!r}\n"
        "before = {name: os.environ.get(name) for name in names}\n"
        "code = pytest.main([\n"
        "    '-q', '-p', 'no:cacheprovider', '-p', 'amussis.conftest',\n"
        f"    '--rootdir', {str(probe_root)!r}, {str(probe)!r},\n"
        "])\n"
        "assert code == 0, code\n"
        "after = {name: os.environ.get(name) for name in names}\n"
        "assert after == before, (before, after)\n"
        "print('COLLECTION_OK')\n"
    )
    env = {
        **os.environ,
        **_hermetic_state.child_sandbox_env(),
        **fake_home_env,
        "AMUSSIS_TRUST_PLUGINS": "1",
    }
    env.pop("RUSTUP_HOME", None)
    result = subprocess.run(
        [sys.executable, "-c", driver],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "COLLECTION_OK" in result.stdout
    snapshot = json.loads(observed.read_text(encoding="utf-8"))
    sandbox_home = Path(snapshot["HOME"])
    assert sandbox_home != real_home
    assert not sandbox_home.is_relative_to(real_home)
    for name in names:
        value = snapshot[name]
        assert value is not None, name
        assert Path(value).is_relative_to(sandbox_home), name

def test_dynamic_state_anchor_resolves_a_symlink_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cwd-derived anchor needs the same ``.resolve()`` as the static one.

    ``_state_dirs()`` adds ``<get_project_root()>/.amussis`` when the root is
    inside the checkout.  Appending the final component *unresolved* re-opens
    the round-one symlink hole at the new anchor: the constant names the link
    while every candidate resolves to the target.
    """
    checkout = tmp_path / "checkout"
    subdirectory = checkout / "subrepo"
    real_state = tmp_path / "elsewhere"
    for directory in (checkout, subdirectory, real_state):
        directory.mkdir()
    (checkout / ".amussis").mkdir()
    (subdirectory / ".amussis").symlink_to(real_state, target_is_directory=True)

    monkeypatch.setattr(_hermetic_state, "REPO_ROOT", checkout)
    monkeypatch.setattr(
        _hermetic_state, "REPO_STATE_DIR", (checkout / ".amussis").resolve()
    )
    monkeypatch.setattr(
        _hermetic_state, "REPO_STATE_DIR_LINK", checkout / ".amussis"
    )
    monkeypatch.setattr(
        _hermetic_state.paths, "get_project_root", lambda **_: subdirectory
    )

    state_dirs = _hermetic_state._state_dirs()
    assert real_state.resolve() in state_dirs, (
        "the dynamic anchor named the symlink instead of its target"
    )
    assert _hermetic_state._guard_target(real_state / "plan.json") is not None

def test_guard_stays_armed_between_tests(tmp_path: Path) -> None:
    """The guard must survive a test's teardown, not just its body.

    ``set_guard_active(False)`` in the fixture's ``finally`` disarmed the guard
    for the whole window between one test's teardown and the next test's setup.
    Nothing legitimate writes there, so a write in that window is exactly the
    silent corruption this guard exists to catch -- and it was unguarded.
    """
    from types import SimpleNamespace

    from amussis import conftest

    request = SimpleNamespace(node=SimpleNamespace(nodeid="probe::between"))
    generator = conftest.isolated_state_directory.__wrapped__(tmp_path, request)
    next(generator)
    generator.close()

    assert _hermetic_state._GUARD_ACTIVE is True, (
        "the guard was disarmed between tests"
    )
    with pytest.raises(StateWriteViolation):
        _hermetic_state._check("write", REPO_STATE_DIR / "plan.json")

def test_explicit_project_root_is_still_honoured(tmp_path: Path) -> None:
    """An explicit root must pass through, even one that is not the sandbox.

    ``set_project_root`` yields the same ``tmp_path`` the sandbox uses, so it
    cannot distinguish "honoured" from "redirected" -- use a distinct subtree.
    """
    explicit = tmp_path / "explicit"
    with runtime_scope(RuntimeContext(project_root=explicit)):
        assert get_state_dir() == explicit / ".amussis"

def test_selecting_the_real_project_root_still_cannot_write_real_state(
    tmp_path: Path,
) -> None:
    with runtime_scope(RuntimeContext(project_root=REPO_ROOT)):
        assert get_state_dir() == tmp_path / ".amussis"
        assert query_file_path() == tmp_path / ".amussis" / "query.json"

def test_plugin_discovery_cannot_see_the_real_plugin_directory(
    tmp_path: Path,
) -> None:
    """``load_all`` executes plugins from ``<root>/.amussis/plugins``.

    A test run must never import code out of the developer's real plugin
    directory, so ``discovery``'s ``get_project_root`` is sandboxed too.
    """
    from amussis.languages._framework.registry import discovery

    assert discovery.get_project_root() == tmp_path
    assert discovery.get_project_root() != REPO_ROOT

def test_write_guard_rejects_a_real_state_write() -> None:
    """The guard is the safety net behind the path seam; prove it fires.

    The autouse fixture already armed the guard for this test, so this does not
    toggle it: switching it off in ``finally`` would leave the rest of the test
    body unguarded.

    The probe name cannot collide with a real artifact: if the guard ever has a
    gap, the worst case is a stray file, not a truncated developer state file.
    """
    probe = REPO_STATE_DIR / "guard-probe-do-not-create.tmp"
    assert not probe.exists()
    with pytest.raises(StateWriteViolation, match="writes real user state"):
        probe.write_text("{}", encoding="utf-8")
    assert not probe.exists()

_ENV_LITERAL = re.compile(r"\bAMUSSIS_[A-Z0-9_]+\b")

def _production_environment_variables() -> set[str]:
    """Every ``AMUSSIS_*`` variable named by production code.

    Derived from the source instead of restated, so adding a new operator
    control without sandboxing it fails here rather than leaking silently.
    """
    names: set[str] = set()
    package = REPO_ROOT / "amussis"
    for path in sorted(package.rglob("*.py")):
        relative = path.relative_to(package)
        if "tests" in relative.parts or path.name == "conftest.py":
            continue
        names.update(_ENV_LITERAL.findall(path.read_text(encoding="utf-8")))
    return names

def test_hostile_env_covers_every_production_environment_variable() -> None:
    """Every production ``AMUSSIS_*`` control must be neutralized by the suite."""
    from amussis import conftest

    missing = sorted(
        _production_environment_variables() - set(conftest._HOSTILE_ENV)
    )
    assert missing == [], (
        "production environment variables not neutralized by conftest:\n"
        + "\n".join(f"  {name}" for name in missing)
        + "\nAdd them to conftest._HOSTILE_ENV."
    )

def test_isolated_operator_config_clears_every_production_environment_variable(
    tmp_path: Path,
) -> None:
    """The per-test fixture must erase operator exports, not only four of them.

    ``AMUSSIS_NO_BADGE`` was the observed leak: an operator export reached the
    test process because the neutralization list only named four variables.
    """
    from amussis import conftest

    names = _production_environment_variables()
    monkeypatch = pytest.MonkeyPatch()
    try:
        for name in names:
            monkeypatch.setenv(name, "operator-poison")
        fixture = conftest.isolated_operator_config.__wrapped__(
            tmp_path, monkeypatch
        )
        next(fixture)
        try:
            leftovers = sorted(
                name
                for name in names - {"AMUSSIS_OPERATOR_CONFIG"}
                if name in os.environ
            )
            assert leftovers == [], (
                "operator environment leaked into the test process:\n"
                + "\n".join(f"  {name}" for name in leftovers)
            )
            assert os.environ["AMUSSIS_OPERATOR_CONFIG"] == str(
                tmp_path / "operator-config.json"
            )
        finally:
            fixture.close()
    finally:
        monkeypatch.undo()


def test_home_and_xdg_directories_are_sandboxed(
    isolated_user_environment: Path,
) -> None:
    """A test that reads Path.home()/XDG_* sees the throwaway tree.

    Font lookup walks ``~/.local/share/fonts`` and tool caches resolve through
    the XDG base directories; observing the developer's real ones is how a
    machine-specific outcome sneaks into the suite.  The sandbox path is the
    fixture's return value, so the fixture and the probe cannot drift.
    """
    home = isolated_user_environment
    assert Path.home() == home
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "TREE_SITTER_LANGUAGE_PACK_CACHE_DIR",
    ):
        value = os.environ.get(name)
        assert value is not None, name
        assert Path(value).is_relative_to(home), name


def test_rustup_home_sandbox_links_installed_toolchains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``RUSTUP_HOME`` must stay in the sandbox, not point at the real tree.

    Installed toolchains are linked into the sandbox (symlinks, or directory
    junctions when symlinks are unavailable) and rustup's settings are copied,
    so toolchain discovery still works while new installs or toolchain
    switches stay in the sandbox.  The links are not a hard write barrier:
    tests must not mutate files inside an installed toolchain.
    """
    from amussis import conftest

    real_home = tmp_path / "real-home"
    real_rustup = real_home / ".rustup"
    real_toolchain = real_rustup / "toolchains" / "stable-probe"
    (real_toolchain / "bin").mkdir(parents=True)
    real_settings = real_rustup / "settings.toml"
    settings_text = 'version = "12"\ndefault_toolchain = "stable-probe"\n'
    real_settings.write_text(settings_text, encoding="utf-8")

    monkeypatch.setattr(conftest, "_REAL_RUSTUP_HOME", real_rustup)
    environment = pytest.MonkeyPatch()
    try:
        fixture = conftest.isolated_user_environment.__wrapped__(
            tmp_path / "fixture-case", environment
        )
        home = next(fixture)
        try:
            rustup_home = Path(os.environ["RUSTUP_HOME"])
            assert rustup_home.is_relative_to(home)
            assert not rustup_home.is_relative_to(real_home)
            assert Path.home() == home
            sandbox_toolchain = rustup_home / "toolchains" / "stable-probe"
            assert sandbox_toolchain.is_dir()
            assert sandbox_toolchain.resolve() == real_toolchain.resolve()
            sandbox_settings = rustup_home / "settings.toml"
            assert sandbox_settings.read_text(encoding="utf-8") == settings_text
            sandbox_settings.write_text("mutated in sandbox\n", encoding="utf-8")
            assert real_settings.read_text(encoding="utf-8") == settings_text
        finally:
            fixture.close()
        assert not home.exists()
        assert (real_toolchain / "bin").is_dir()
    finally:
        environment.undo()


def test_rustup_sandbox_skips_unreadable_toolchain_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One unreadable entry or settings copy must not abort collection.

    ``Path.resolve`` and ``shutil.copyfile`` can raise ``OSError`` on
    permission failures; those entries are skipped while healthy toolchains
    remain discoverable through the sandbox.
    """
    from amussis import conftest

    real_rustup = tmp_path / "real-home" / ".rustup"
    healthy = real_rustup / "toolchains" / "stable-healthy"
    (healthy / "bin").mkdir(parents=True)
    unreadable = real_rustup / "toolchains" / "unreadable"
    (unreadable / "bin").mkdir(parents=True)
    real_settings = real_rustup / "settings.toml"
    real_settings.write_text(
        'default_toolchain = "stable-healthy"\n', encoding="utf-8"
    )

    original_resolve = Path.resolve

    def resolve_or_fail(self: Path, *args, **kwargs):
        if self == unreadable:
            raise PermissionError("cannot resolve toolchain")
        return original_resolve(self, *args, **kwargs)

    def deny_copyfile(src, dst, *args, **kwargs):
        raise PermissionError("cannot read rustup settings")

    monkeypatch.setattr(Path, "resolve", resolve_or_fail)
    monkeypatch.setattr(conftest.shutil, "copyfile", deny_copyfile)

    rustup_home = conftest._sandbox_rustup_home(tmp_path / "home", real_rustup)

    sandbox_toolchains = rustup_home / "toolchains"
    sandbox_toolchain = sandbox_toolchains / "stable-healthy"
    assert sandbox_toolchain.is_dir()
    assert sandbox_toolchain.resolve() == healthy.resolve()
    assert not (sandbox_toolchains / "unreadable").exists()
    assert not (rustup_home / "settings.toml").exists()


def test_rustup_sandbox_skips_unreadable_home_and_toolchains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unreadable rustup directories must not abort collection.

    Python 3.11 propagates ``PermissionError`` from ``Path.is_dir()`` when a
    parent directory is unreadable, so both the rustup home and its
    ``toolchains`` directory probe degrade to an empty sandbox.
    """
    from amussis import conftest

    real_rustup = tmp_path / "real-home" / ".rustup"
    (real_rustup / "toolchains" / "stable-probe" / "bin").mkdir(parents=True)
    real_settings = real_rustup / "settings.toml"
    settings_text = 'default_toolchain = "stable-probe"\n'
    real_settings.write_text(settings_text, encoding="utf-8")

    original_is_dir = Path.is_dir

    def unreadable_home(self: Path) -> bool:
        if self == real_rustup:
            raise PermissionError("cannot stat rustup home")
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", unreadable_home)
    rustup_home = conftest._sandbox_rustup_home(tmp_path / "home-1", real_rustup)
    assert rustup_home.is_dir()
    assert not (rustup_home / "toolchains").exists()
    assert not (rustup_home / "settings.toml").exists()

    def unreadable_toolchains(self: Path) -> bool:
        if self == real_rustup / "toolchains":
            raise PermissionError("cannot stat rustup toolchains")
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", unreadable_toolchains)
    rustup_home = conftest._sandbox_rustup_home(tmp_path / "home-2", real_rustup)
    assert not (rustup_home / "toolchains").exists()
    assert (rustup_home / "settings.toml").read_text(
        encoding="utf-8"
    ) == settings_text


def test_rustup_sandbox_survives_unavailable_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host that forbids directory links must still collect tests.

    Windows without Developer Mode raises ``OSError`` for ``symlink_to``.
    When the directory-junction fallback is unavailable too, the sandbox keeps
    an empty ``toolchains`` directory and copied settings instead of aborting
    ``pytest_configure``; Rust tool tests simply skip on that host.
    """
    from amussis import conftest

    real_home = tmp_path / "real-home"
    real_rustup = real_home / ".rustup"
    real_toolchain = real_rustup / "toolchains" / "stable-probe"
    (real_toolchain / "bin").mkdir(parents=True)
    real_settings = real_rustup / "settings.toml"
    settings_text = 'default_toolchain = "stable-probe"\n'
    real_settings.write_text(settings_text, encoding="utf-8")

    def deny_symlink(
        self: Path, target: Path, *, target_is_directory: bool = False
    ) -> None:
        raise OSError("symlink privilege unavailable")

    monkeypatch.setattr(conftest, "_REAL_RUSTUP_HOME", real_rustup)
    monkeypatch.setattr(Path, "symlink_to", deny_symlink)
    monkeypatch.setattr(
        conftest,
        "_windows_directory_junction",
        lambda target, link: False,
    )
    environment = pytest.MonkeyPatch()
    try:
        fixture = conftest.isolated_user_environment.__wrapped__(
            tmp_path / "fixture-case", environment
        )
        home = next(fixture)
        try:
            rustup_home = Path(os.environ["RUSTUP_HOME"])
            assert rustup_home.is_relative_to(home)
            assert not rustup_home.is_relative_to(real_home)
            sandbox_toolchains = rustup_home / "toolchains"
            assert sandbox_toolchains.is_dir()
            assert not (sandbox_toolchains / "stable-probe").exists()
            assert (rustup_home / "settings.toml").read_text(
                encoding="utf-8"
            ) == settings_text
            assert real_settings.read_text(encoding="utf-8") == settings_text
        finally:
            fixture.close()
        assert not home.exists()
        assert real_settings.read_text(encoding="utf-8") == settings_text
    finally:
        environment.undo()


def test_sandbox_tree_removal_preserves_link_targets(tmp_path: Path) -> None:
    """Tearing down a sandbox must unlink links, never delete their targets.

    ``shutil.rmtree`` recurses through a Windows directory junction and would
    wipe the developer's real toolchain; sandbox cleanup removes link-like
    entries as entries while the target tree survives intact.
    """
    from amussis import conftest

    target = tmp_path / "real-toolchain"
    (target / "bin").mkdir(parents=True)
    sentinel = target / "bin" / "rustc"
    sentinel.write_text("real toolchain\n", encoding="utf-8")
    root = tmp_path / "sandbox-home"
    (root / "toolchains").mkdir(parents=True)
    link = root / "toolchains" / "stable"
    conftest._link_toolchain_entry(link, target)
    assert link.resolve() == target.resolve()

    conftest.remove_sandbox_tree(root)

    assert not root.exists()
    assert sentinel.read_text(encoding="utf-8") == "real toolchain\n"


def test_sandbox_tree_removal_does_not_descend_into_reparse_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Windows junction is a reparse point; cleanup must not traverse it.

    The POSIX host simulates the Windows reparse attribute on a directory
    containing a sentinel: cleanup treats it as a link entry and leaves the
    contents alone, while descending would have deleted the sentinel the way
    a real junction would wipe the developer's toolchain.
    """
    import stat
    from types import SimpleNamespace

    from amussis import conftest

    root = tmp_path / "sandbox-home"
    junction_like = root / "toolchains" / "stable"
    junction_like.mkdir(parents=True)
    sentinel = junction_like / "rustc"
    sentinel.write_text("keep\n", encoding="utf-8")

    original_lstat = os.lstat
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

    def lstat_with_reparse(path, *args, **kwargs):
        result = original_lstat(path, *args, **kwargs)
        if Path(path) == junction_like:
            return SimpleNamespace(
                st_mode=result.st_mode,
                st_file_attributes=reparse_flag,
                st_reparse_tag=getattr(result, "st_reparse_tag", 0),
            )
        return result

    monkeypatch.setattr(conftest.os, "lstat", lstat_with_reparse)

    conftest.remove_sandbox_tree(root)

    assert sentinel.read_text(encoding="utf-8") == "keep\n"


def test_user_environment_fixture_restores_os_name_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fixture teardown restores a test-patched ``os.name`` before Path cleanup."""
    from amussis import conftest

    monkeypatch.setattr(conftest, "_REAL_RUSTUP_HOME", None)
    generator = conftest.isolated_user_environment.__wrapped__(tmp_path, monkeypatch)
    home = next(generator)
    probe = home / "cleanup-probe.txt"
    probe.write_text("cleanup\n", encoding="utf-8")
    original_os_name = os.name
    monkeypatch.setattr(os, "name", "nt" if original_os_name != "nt" else "posix")

    generator.close()

    assert os.name == original_os_name
    assert not home.exists()


@pytest.mark.skipif(
    os.name != "posix", reason="dir_fd and /proc/self/fd are POSIX-only"
)
def test_guard_refuses_os_open_through_a_dir_fd(
    tmp_path: Path, fake_state_dir: Path
) -> None:
    """``os.open`` drops ``dir_fd`` from the audit event, so the sandbox wraps it.

    The probe uses a fake state directory: even on regression the write lands in
    ``tmp_path``, never in the checkout's real ``.amussis/``.
    """
    fd = os.open(fake_state_dir, os.O_RDONLY)
    try:
        with pytest.raises(StateWriteViolation, match="writes real user state"):
            os.open(
                "guard-probe-dirfd.tmp",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=fd,
            )
    finally:
        os.close(fd)
    assert not (fake_state_dir / "guard-probe-dirfd.tmp").exists()

    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    ordinary_fd = os.open(ordinary, os.O_RDONLY)
    try:
        probe_fd = os.open(
            "allowed.tmp",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=ordinary_fd,
        )
        os.close(probe_fd)
    finally:
        os.close(ordinary_fd)
    assert (ordinary / "allowed.tmp").exists()


def test_builds_state_path_sees_constant_variable_and_concat_spellings() -> None:
    """``root / _STATE_DIR_NAME``, concat folds and joinpath variables.

    The module-level constant exists in the tree
    (``persistence_paths._STATE_DIR_NAME``); a construction through the
    variable, a ``".amu" + "ssis"`` concatenation, or a ``joinpath`` variable
    must be classified like the literal -- ``_string_constant_table`` is the
    simple constant-propagation pass that resolves them.
    """
    table = {"_STATE_DIR_NAME": ".amussis", "STATE_DIR": ".amussis/plan.json"}
    assert _builds_state_path(_first_expression("root / _STATE_DIR_NAME"), table)
    assert _builds_state_path(_first_expression('root / (".amu" + "ssis")'), table)
    assert _builds_state_path(
        _first_expression("Path(root).joinpath(STATE_DIR)"), table
    )
    assert not _builds_state_path(
        _first_expression("root / _STATE_DIR_NAME"), {}
    )
    assert not _builds_state_path(_first_expression("root / other_name"), table)


@pytest.mark.skipif(os.name != "posix", reason="hardlink semantics are POSIX")
def test_guard_refuses_a_hardlink_out_of_real_state(tmp_path: Path) -> None:
    """``os.link`` must check the source end, like ``os.rename`` does.

    Checking only the destination let a hardlink exfiltrate the real inode
    to a tmp path, after which writes through the alias mutated real state
    through a path outside every state dir -- unaudited by construction.
    """
    fake = tmp_path / "fake_state"
    fake.mkdir()
    victim = fake / "plan.json"
    victim.write_text('{"real": 1}', encoding="utf-8")
    outside = tmp_path / "outside.json"

    # The victim is created above, before the guard is pointed at the dir,
    # so the setup write itself is not the thing under test -- mirror the
    # dir_fd pin's monkeypatch shape.
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR", fake.resolve())
        monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR_LINK", fake)
        with pytest.raises(StateWriteViolation, match="writes real user state"):
            os.link(victim, outside)
    finally:
        monkeypatch.undo()
    assert not outside.exists()
    assert victim.read_text(encoding="utf-8") == '{"real": 1}'


@pytest.mark.skipif(os.name != "posix", reason="/proc/self/fd is POSIX-only")
def test_guard_refuses_ftruncate_through_an_int_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cheap half: ``os.ftruncate(fd)`` resolves via ``/proc/self/fd``.

    The audit event for ``os.ftruncate`` carries only the integer fd; waving
    int paths through left any descriptor opened before the guard armed
    truncatable for the whole session.  The residual (``os.write``/``mmap``/
    C-level channels, descriptors opened while inactive) is documented in
    ``_hermetic_state``'s module docstring.
    """
    fake = tmp_path / "fake_state"
    fake.mkdir()
    victim = fake / "plan.json"
    # Created before the guard is pointed at this directory (the dir_fd
    # pin's shape): the setup write is not the thing under test.
    victim.write_text('{"real": true}', encoding="utf-8")

    # Open the descriptor *before* pointing the guard at this directory:
    # ``os.open`` itself is a guarded write, and the channel under test is
    # the pre-opened fd.
    fd = os.open(victim, os.O_RDWR)
    monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR", fake.resolve())
    monkeypatch.setattr(_hermetic_state, "REPO_STATE_DIR_LINK", fake)
    try:
        with pytest.raises(StateWriteViolation, match="writes real user state"):
            os.ftruncate(fd, 0)
    finally:
        os.close(fd)
    assert victim.read_text(encoding="utf-8") == '{"real": true}'


def test_spawn_guard_blocks_an_unmarked_in_tree_child(tmp_path: Path) -> None:
    """An in-tree Python child without explicit sandbox env fails."""
    marker = _hermetic_state.SANDBOX_ENV_MARKER
    clean_env = {k: v for k, v in os.environ.items() if k != marker}
    with pytest.raises(StateWriteViolation, match="spawned Python child"):
        subprocess.run(
            [sys.executable, "-c", "print('should not run')"],
            cwd=REPO_ROOT,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
    # env=None inheritance never attests safety either.
    with pytest.raises(StateWriteViolation, match="spawned Python child"):
        subprocess.run(
            [sys.executable, "-c", "print('should not run')"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )


def test_spawn_guard_allows_a_tmp_rooted_child(tmp_path: Path) -> None:
    """Control: the ``followup_scan`` shape (cwd=tmp) stays legal."""
    marker = _hermetic_state.SANDBOX_ENV_MARKER
    clean_env = {k: v for k, v in os.environ.items() if k != marker}
    result = subprocess.run(
        [sys.executable, "-c", "print('tmp child ok')"],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "tmp child ok"


def test_spawn_guard_allows_a_marked_in_tree_child(tmp_path: Path) -> None:
    """Control: explicit ``child_sandbox_env()`` attests an in-tree child."""
    result = subprocess.run(
        [sys.executable, "-c", "print('marked ok')"],
        cwd=REPO_ROOT,
        env={**os.environ, **_hermetic_state.child_sandbox_env()},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "marked ok"


def test_sandbox_pointer_follows_the_submitting_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker inheriting the submitter's context reads its sandbox."""
    import contextvars
    import threading

    sandbox_a = tmp_path / "a"
    sandbox_b = tmp_path / "b"
    _hermetic_state.activate_state_sandbox(sandbox_a)
    seen: list[Path | None] = []

    def probe() -> None:
        seen.append(_hermetic_state._current_sandbox())

    ctx = contextvars.copy_context()
    home = threading.Thread(target=lambda: ctx.run(probe))
    home.start()
    home.join(timeout=10)
    assert not home.is_alive()
    assert seen == [sandbox_a / ".amussis"]

    # Switch the ambient sandbox; a fresh thread without a copied context
    # must not read sandbox_a through the module global alone.
    _hermetic_state.activate_state_sandbox(sandbox_b)
    seen.clear()
    worker = threading.Thread(target=probe)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive()
    # No copied context: the thread's ContextVar is unset, so the module
    # fallback (last written = session/b) governs -- never test A's value
    # through a stale sibling-test global.  Either b or the session dir is
    # acceptable here; a's value is the failure.
    assert seen != [sandbox_a / ".amussis"]


def test_missing_hermetic_helper_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No helper + no opt-out must raise, not silently degrade."""
    from amussis import conftest as suite_conftest

    real_helper = suite_conftest._hermetic_state
    monkeypatch.setattr(suite_conftest, "_hermetic_state", None)
    monkeypatch.setattr(suite_conftest, "_SESSION_SANDBOX", None)
    monkeypatch.setattr(suite_conftest, "_USER_ENV_SNAPSHOT", None)
    monkeypatch.delenv("AMUSSIS_ALLOW_UNGUARDED_TESTS", raising=False)
    watched = (
        *suite_conftest._HOSTILE_ENV,
        "AMUSSIS_OPERATOR_CONFIG",
        *suite_conftest._USER_ENVIRONMENT_KEYS,
    )
    before = {name: os.environ.get(name) for name in watched}
    try:
        with pytest.raises(RuntimeError, match="unavailable"):
            suite_conftest.pytest_configure(None)  # type: ignore[arg-type]
    finally:
        # Restore before the autouse fixture teardown reads the helper.
        suite_conftest._hermetic_state = real_helper
    after = {name: os.environ.get(name) for name in watched}
    assert after == before
    assert suite_conftest._SESSION_SANDBOX is None
    assert suite_conftest._USER_ENV_SNAPSHOT is None


def test_pytest_configure_rejects_reentrant_session() -> None:
    """A second configure must fail before touching the active session."""
    from amussis import conftest as suite_conftest

    assert suite_conftest._SESSION_SANDBOX is not None
    session_sandbox = suite_conftest._SESSION_SANDBOX
    snapshot = suite_conftest._USER_ENV_SNAPSHOT
    watched = (
        *suite_conftest._HOSTILE_ENV,
        "AMUSSIS_OPERATOR_CONFIG",
        *suite_conftest._USER_ENVIRONMENT_KEYS,
    )
    before = {name: os.environ.get(name) for name in watched}

    with pytest.raises(RuntimeError, match="not reentrant"):
        suite_conftest.pytest_configure(None)  # type: ignore[arg-type]

    after = {name: os.environ.get(name) for name in watched}
    assert after == before
    assert suite_conftest._SESSION_SANDBOX is session_sandbox
    assert suite_conftest._USER_ENV_SNAPSHOT is snapshot
