"""Child-process environment must never carry the review anchor key.

``AMUSSIS_REVIEW_ANCHOR_KEY`` is the operator-held HMAC anchor for review
artifacts. Production spawns external tools (ruff, bandit, jscpd, cargo,
git, npx, ...) with the working directory inside the scanned repository,
so a hostile repository's tool configuration could read the child
environment and exfiltrate the anchor, enabling forged review artifacts.

Every production spawn therefore builds its child env through
:func:`amussis.base.exec_resolution.build_child_env`, enforced here by an
AST guard over every production module. The scrub is exact-name, not
prefix: ``AMUSSIS_TEST_SANDBOX_DIR`` (hermetic sandbox marker) and
``AMUSSIS_OPERATOR_CONFIG`` (operator-scope resolution) must survive into
children.

Guard scope, stated plainly: it inspects ``subprocess`` spawn functions
(direct, aliased, runner-injected, ``getattr(subprocess, ...)`` reads,
collection-subscript callables such as ``[subprocess.run][0](...)``, and
the ``getoutput``/``getstatusoutput`` family). A second guard fails any
*direct* spawn outside the bounded runner, including ``os.system``/
``os.popen``/``os.spawn*``/``os.posix_spawn*``/``os.exec*``. Both guards
fail closed: a ``from subprocess/os/asyncio import *`` star import is
itself a violation (bound names cannot be attributed), and a production
file that fails to parse (or cannot be read/decoded) is reported
unparseable instead of yielding no findings. What neither guard proves:
a spawn callable returned by an opaque factory/call (``f = make()``), or
one reached through a container the guard cannot see into. A file using
post-3.11-only syntax fails closed under an older interpreter's parser;
production code must parse on every supported version regardless.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.exec_resolution import CHILD_ENV_SCRUB_KEYS, build_child_env
from amussis.tests._hermetic_state import child_sandbox_env

ANCHOR_KEY = "AMUSSIS_REVIEW_ANCHOR_KEY"

REPO_ROOT = Path(__file__).resolve().parents[3]
PROD_ROOT = REPO_ROOT / "amussis"

_SPAWN_FUNCS = frozenset(
    {
        "Popen",
        "run",
        "check_output",
        "check_call",
        "call",
        "getoutput",
        "getstatusoutput",
    }
)

#: Lexical loop-body spans ``((start), (end))`` enclosing a spawn site,
#: as ``(lineno, col_offset)`` positions. A conditional env write after
#: the spawn but inside one of these spans runs before the NEXT
#: iteration's spawn, so it is judged like a write before the spawn.
_LoopSpans = tuple[tuple[tuple[int, int], tuple[int, int]], ...]


def _node_span(
    node: ast.AST,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Whole-node span, header (test/iter) through ``else`` body.

    A loop header write (``while (spawn(...), kwargs.update(...),
    True)[2]:``) runs between iterations exactly like a body
    write, so loop spans must cover the whole loop node, not only
    the body statements.
    """
    return (
        (getattr(node, "lineno", 0), getattr(node, "col_offset", 0)),
        (
            getattr(node, "end_lineno", getattr(node, "lineno", 0)),
            getattr(node, "end_col_offset", getattr(node, "col_offset", 0)),
        ),
    )

# Explicit per-site exemptions: (repo-relative path, qualified function name)
# -> reason. Must stay empty unless a spawn genuinely cannot thread the
# scrubbed env (e.g. a test-double seam). Zero tolerance by construction:
# any uncovered site fails this guard.
ALLOWLIST: dict[tuple[str, str], str] = {}


def _is_excluded(path: Path) -> bool:
    rel = path.relative_to(REPO_ROOT).as_posix()
    if rel.startswith("amussis/tests/"):
        return True
    if rel.startswith("amussis/data/"):
        return True
    parts = path.relative_to(PROD_ROOT).parts
    # amussis/languages/<name>/tests/** (colocated language tests)
    if len(parts) >= 3 and parts[0] == "languages" and "tests" in parts:
        return True
    return False


def _production_modules() -> list[Path]:
    return sorted(
        p
        for p in PROD_ROOT.rglob("*.py")
        if p.is_file() and not _is_excluded(p) and "__pycache__" not in p.parts
    )


#: Parameter / attribute names that hold an injected subprocess runner
#: (``subprocess_run=``, ``deps.subprocess_run``). Calls through them are
#: spawn sites exactly like ``subprocess.run``.
_RUNNER_NAMES = frozenset({"run_subprocess", "subprocess_run"})
_RUNNER_ATTRS = frozenset({"run_subprocess", "subprocess_run", "runner"})


def _is_module_alias(expr: ast.AST, module_aliases: set[str]) -> bool:
    return isinstance(expr, ast.Name) and expr.id in module_aliases


def _is_getattr_on_module(expr: ast.AST, module_aliases: set[str]) -> bool:
    """True for ``getattr(<module alias>, ...)`` shape, whatever the name."""
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == "getattr"
        and len(expr.args) >= 2
        and _is_module_alias(expr.args[0], module_aliases)
    )


def _getattr_attr_name(expr: ast.AST, module_aliases: set[str]) -> str | None:
    """Literal attribute name read by a ``getattr`` on a module alias, else None."""
    if not _is_getattr_on_module(expr, module_aliases):
        return None
    assert isinstance(expr, ast.Call)
    attr = expr.args[1]
    if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
        return attr.value
    return None


def _is_maybe_spawn_getattr(expr: ast.AST, module_aliases: set[str]) -> bool:
    """``getattr(<subprocess alias>, ...)`` denoting a spawn function.

    A literal non-spawn attribute (``PIPE``, ``CompletedProcess``) is not
    a spawn; a non-literal attribute name cannot be ruled out statically,
    so it fails closed and is inspected like a spawn.
    """
    if not _is_getattr_on_module(expr, module_aliases):
        return False
    name = _getattr_attr_name(expr, module_aliases)
    return name is None or name in _SPAWN_FUNCS


def _is_spawn_func_expr(expr: ast.AST, module_aliases: set[str]) -> bool:
    """True when *expr* denotes ``subprocess.<spawn>`` (possibly via alias)."""
    if isinstance(expr, ast.Starred):
        return _is_spawn_func_expr(expr.value, module_aliases)
    if isinstance(expr, ast.BoolOp):
        return any(
            _is_spawn_func_expr(item, module_aliases)
            for item in expr.values
        )
    if isinstance(expr, ast.IfExp):
        return _is_spawn_func_expr(
            expr.body, module_aliases
        ) or _is_spawn_func_expr(expr.orelse, module_aliases)
    if isinstance(expr, (ast.List, ast.Tuple)):
        return any(
            _is_spawn_func_expr(elt, module_aliases)
            for elt in expr.elts
        )
    if isinstance(expr, ast.Dict):
        return any(
            _is_spawn_func_expr(value, module_aliases)
            for value in expr.values
        )
    if isinstance(expr, ast.Subscript):
        return _is_spawn_func_expr(expr.value, module_aliases)
    if isinstance(expr, ast.Attribute) and expr.attr in _SPAWN_FUNCS:
        return _is_module_alias(expr.value, module_aliases)
    if _is_maybe_spawn_getattr(expr, module_aliases):
        return True
    if isinstance(expr, ast.Name) and expr.id in _RUNNER_NAMES:
        return True
    return False


def _binds_spawn_expr(value: ast.AST, module_aliases: set[str]) -> bool:
    """Any-descend BoolOp/IfExp/composite operands (conservative-any).

    ``r = subprocess.run if c else subprocess.Popen`` and
    ``r, s = subprocess.run, subprocess.Popen`` bind a spawn function
    on some path, so the target names count as spawn aliases.
    """
    if isinstance(value, ast.BoolOp):
        return any(
            _binds_spawn_expr(item, module_aliases) for item in value.values
        )
    if isinstance(value, ast.IfExp):
        return _binds_spawn_expr(
            value.body, module_aliases
        ) or _binds_spawn_expr(value.orelse, module_aliases)
    if isinstance(value, (ast.Tuple, ast.List)):
        return any(
            _binds_spawn_expr(elt, module_aliases) for elt in value.elts
        )
    return _is_spawn_func_expr(value, module_aliases)


def _record_import_aliases(node: ast.AST, module_aliases: set[str]) -> None:
    if not isinstance(node, ast.Import):
        return
    for alias in node.names:
        if alias.name == "subprocess":
            module_aliases.add(alias.asname or alias.name)


def _record_importfrom_aliases(node: ast.AST, func_aliases: set[str]) -> None:
    if not isinstance(node, ast.ImportFrom) or node.module != "subprocess":
        return
    for alias in node.names:
        if alias.name in _SPAWN_FUNCS:
            func_aliases.add(alias.asname or alias.name)


def _add_target_aliases(targets: list[ast.expr], func_aliases: set[str]) -> None:
    for target in targets:
        if isinstance(target, ast.Name):
            func_aliases.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            func_aliases.update(
                elt.id
                for elt in target.elts
                if isinstance(elt, ast.Name)
            )


def _record_assign_aliases(
    node: ast.Assign,
    module_aliases: set[str],
    func_aliases: set[str],
) -> None:
    if _is_module_alias(node.value, module_aliases):
        for target in node.targets:
            if isinstance(target, ast.Name):
                module_aliases.add(target.id)
        return
    # x = subprocess.run / runner = injected or subprocess.run
    if _binds_spawn_expr(node.value, module_aliases):
        _add_target_aliases(node.targets, func_aliases)


def _record_annassign_aliases(
    node: ast.AnnAssign,
    module_aliases: set[str],
    func_aliases: set[str],
) -> None:
    if node.value is None or not isinstance(node.target, ast.Name):
        return
    if _is_module_alias(node.value, module_aliases):
        module_aliases.add(node.target.id)
        return
    if _binds_spawn_expr(node.value, module_aliases):
        func_aliases.add(node.target.id)


def _collect_subprocess_alias_pass(
    tree: ast.AST,
    module_aliases: set[str],
    func_aliases: set[str],
) -> None:
    for node in ast.walk(tree):
        _record_import_aliases(node, module_aliases)
        _record_importfrom_aliases(node, func_aliases)
        if isinstance(node, ast.Assign):
            _record_assign_aliases(node, module_aliases, func_aliases)
        elif isinstance(node, ast.AnnAssign):
            _record_annassign_aliases(node, module_aliases, func_aliases)


def _subprocess_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Return (module aliases, spawn-function aliases) for one module.

    Handles ``import subprocess``, ``import subprocess as sp``,
    ``from subprocess import run``, ``from subprocess import run as _run``,
    module-holding variables (``_proc_runtime = subprocess``), plain
    ``x = subprocess.run``, ``x = getattr(subprocess, "run")``, and BoolOp
    bindings such as ``runner = run_subprocess or subprocess.run`` where
    any operand is a spawn function.
    """
    module_aliases: set[str] = set()
    func_aliases: set[str] = set()
    # Two passes: module aliases must be known before alias-of-alias binds.
    for _ in range(2):
        _collect_subprocess_alias_pass(tree, module_aliases, func_aliases)
    return module_aliases, func_aliases


def _is_build_child_env_call(expr: ast.AST | None) -> bool:
    """True only when *expr* IS a ``build_child_env(...)`` call.

    Top-level identity matters: ``{**build_child_env(), **os.environ}`` and
    ``build_child_env() if c else os.environ`` contain the constructor but
    do not produce a scrubbed env, so a whole-expression search would
    false-negative both. Only the call itself counts here.
    """
    if not isinstance(expr, ast.Call):
        return False
    func = expr.func
    if isinstance(func, ast.Name):
        return func.id == "build_child_env"
    if isinstance(func, ast.Attribute):
        return func.attr == "build_child_env"
    return False


def _build_child_env_guard(
    expr: ast.Call,
    frame: "_Frame | None",
    *,
    loops: _LoopSpans,
    depth: int,
) -> bool:
    base_kw = next((k for k in expr.keywords if k.arg == "base"), None)
    if base_kw is None:
        return True
    return _is_env_guard_expr(
        base_kw.value, frame, loops=loops, _depth=depth + 1
    )


def _pos_in_loops(pos: tuple[int, int], loops: _LoopSpans) -> bool:
    return any(start <= pos <= end for start, end in loops)


def _alias_kwargs_values(
    frame: "_Frame",
    table_name: str,
    name: str,
    lookup_pos: tuple[int, int],
    definite_pos: tuple[int, int],
    horizon: tuple[int, int],
) -> list[ast.AST]:
    return [
        value
        for pos, value in frame.alias_kwargs_entries(
            table_name, name, lookup_pos
        )
        if definite_pos < pos < horizon
    ]


def _loop_alias_kwargs_values(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    horizon: tuple[int, int],
    loops: _LoopSpans,
) -> list[ast.AST]:
    return [
        value
        for pos, value in frame.alias_kwargs_entries(
            "conditional_kwargs_env", name, lookup_pos
        )
        if pos > horizon and _pos_in_loops(pos, loops)
    ]


def _conditional_bindings_scrubbed(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    definite_pos: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
    horizon: tuple[int, int],
) -> bool:
    return all(
        _is_env_guard_expr(
            value,
            frame,
            loops=loops,
            _depth=depth + 1,
            _horizon=horizon,
        )
        for _, value in frame.conditional_bindings_after(
            name, lookup_pos, definite_pos
        )
    )


def _loop_conditional_bindings_scrubbed(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
    horizon: tuple[int, int],
) -> bool:
    return all(
        _is_env_guard_expr(
            value,
            frame,
            loops=loops,
            _depth=depth + 1,
            _horizon=horizon,
        )
        for _, value in frame.conditional_in_loops_after(
            "conditional_bindings", name, lookup_pos, loops
        )
    )


def _all_alias_env_writes_scrubbed(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    definite_pos: tuple[int, int],
    horizon: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
) -> bool:
    write_groups = (
        _alias_kwargs_values(
            frame, "kwargs_env", name, lookup_pos, definite_pos, horizon
        ),
        _alias_kwargs_values(
            frame,
            "conditional_kwargs_env",
            name,
            lookup_pos,
            definite_pos,
            horizon,
        ),
        _loop_alias_kwargs_values(frame, name, lookup_pos, horizon, loops),
    )
    for values in write_groups:
        if not all(
            _is_env_guard_expr(
                value,
                frame,
                loops=loops,
                _depth=depth + 1,
                _horizon=horizon,
            )
            for value in values
        ):
            return False
    return True


def _name_env_guard(
    expr: ast.Name,
    frame: "_Frame",
    *,
    loops: _LoopSpans,
    depth: int,
    horizon: tuple[int, int] | None,
) -> bool:
    # ``lookup_pos`` is where this name node was evaluated (the
    # spawn for a direct name, an alias assignment for a hop):
    # it decides which object the name denotes. ``horizon`` is
    # the spawn position threaded through alias/dict captures:
    # mutations of that same object up to the spawn count, while
    # a rebinding of the source name after the capture does not
    # change the captured object.
    lookup_pos = (expr.lineno, expr.col_offset)
    effective_horizon = horizon if horizon is not None else lookup_pos
    info = frame.latest_binding(expr.id, lookup_pos)
    if info is None:
        return False
    definite_pos, bound = info
    if not _is_env_guard_expr(
        bound,
        frame,
        loops=loops,
        _depth=depth + 1,
        _horizon=effective_horizon,
    ):
        return False
    # A conditional rebinding only runs on some paths: every such
    # write after the definite binding must itself be scrubbed, or
    # the fall-through/branch left in place may be unscrubbed.
    if not _conditional_bindings_scrubbed(
        frame,
        expr.id,
        lookup_pos,
        definite_pos,
        loops=loops,
        depth=depth,
        horizon=effective_horizon,
    ):
        return False
    # Loop-carried: a conditional rebinding after the spawn inside
    # an enclosing loop body runs before the next iteration's
    # spawn, so it must be scrubbed too.
    if not _loop_conditional_bindings_scrubbed(
        frame,
        expr.id,
        lookup_pos,
        loops=loops,
        depth=depth,
        horizon=effective_horizon,
    ):
        return False
    # Mutations of the env dict itself (``<name>["env"] = ...`` /
    # ``<name>.update(...)`` recorded as kwargs writes) accumulate
    # into the very mapping passed as ``env=``: every definite or
    # conditional such write after the binding must itself be a
    # scrubbed env value, or it may have smuggled the anchor key
    # into the dict (``child.update(evil)`` after
    # ``child = build_child_env()``). Loop-carried conditional
    # writes count like writes before the spawn.
    return _all_alias_env_writes_scrubbed(
        frame,
        expr.id,
        lookup_pos,
        definite_pos,
        effective_horizon,
        loops=loops,
        depth=depth,
    )


def _is_env_guard_expr(
    expr: ast.AST | None,
    frame: "_Frame | None" = None,
    *,
    loops: _LoopSpans = (),
    _depth: int = 0,
    _horizon: tuple[int, int] | None = None,
) -> bool:
    """True when *expr* provably evaluates to a scrubbed child env.

    Accepted forms, all top-level:

    * a ``build_child_env(...)`` call;
    * an ``IfExp`` whose body AND orelse both qualify (``build...() if c
      else build...()``) -- one unscrubbed branch fails the whole;
    * ``build_child_env(base=<env>)`` whose ``base`` itself qualifies via
      a frame-local binding (import-linter's ``env`` variable);
    * a name bound in the *enclosing frame* (before the spawn) to a
      qualifying expression.

    A dict merge over ``os.environ``, a bare ``os.environ``, or a
    constructor buried inside a larger expression does NOT count.
    """
    if expr is None or _depth > 6:
        return False
    if _is_build_child_env_call(expr):
        assert isinstance(expr, ast.Call)
        return _build_child_env_guard(expr, frame, loops=loops, depth=_depth)
    if isinstance(expr, ast.IfExp):
        return _is_env_guard_expr(
            expr.body,
            frame,
            loops=loops,
            _depth=_depth + 1,
            _horizon=_horizon,
        ) and _is_env_guard_expr(
            expr.orelse,
            frame,
            loops=loops,
            _depth=_depth + 1,
            _horizon=_horizon,
        )
    if isinstance(expr, ast.Name) and frame is not None:
        return _name_env_guard(
            expr, frame, loops=loops, depth=_depth, horizon=_horizon
        )
    return False


def _is_scrub_key_node(expr: ast.AST) -> bool:
    """True when *expr* is a literal scrubbed-key name, any casing
    (``'AMUSSIS_REVIEW_ANCHOR_KEY'``, ``'amussis_review_anchor_key'``)."""
    return (
        isinstance(expr, ast.Constant)
        and isinstance(expr.value, str)
        and expr.value.upper() in CHILD_ENV_SCRUB_KEYS
    )


def _dict_has_scrub_key(expr: ast.AST, *, _depth: int = 0) -> bool:
    """True when a dict literal sets a scrubbed key at any nesting
    level reachable through literal ``**`` unpacks."""
    if _depth > 6 or not isinstance(expr, ast.Dict):
        return False
    for key, entry in zip(expr.keys, expr.values, strict=True):
        if key is None:
            if _dict_has_scrub_key(entry, _depth=_depth + 1):
                return True
        elif _is_scrub_key_node(key):
            return True
    return False


def _dict_effective_env(
    expr: ast.AST, *, _depth: int = 0
) -> tuple[str, ast.AST | None]:
    """Effective ``"env"`` determination of a dict literal, frame-free.

    Returns ``("none", None)`` when the literal provably never sets
    ``env``, ``("env", value)`` when the last env-setting entry is the
    literal ``value``, and ``("unknown", None)`` when a dynamic ``**``
    unpack sits after the last literal ``"env"`` -- at runtime the
    unpacked mapping's ``env`` wins over the literal
    (``{'env': build_child_env(), **evil}``) -- or when no literal
    ``"env"`` exists but a dynamic unpack may carry one. Entries apply
    in source order: ``**evil`` before a literal ``"env"`` is
    overridden by it, and a nested dict literal without ``env`` (e.g.
    ``**{'timeout': 5}``) overrides nothing.
    """
    if _depth > 6 or not isinstance(expr, ast.Dict):
        return "unknown", None
    kind: str = "none"
    value: ast.AST | None = None
    for key, entry in zip(expr.keys, expr.values, strict=True):
        if key is None:  # ``**`` unpacking
            if isinstance(entry, ast.Dict):
                sub_kind, sub_value = _dict_effective_env(
                    entry, _depth=_depth + 1
                )
                if sub_kind != "none":
                    kind, value = sub_kind, sub_value
            else:
                kind, value = "unknown", None
        elif isinstance(key, ast.Constant) and key.value == "env":
            kind, value = "env", entry
        elif isinstance(key, ast.Constant):
            continue  # a literal that is not ``"env"`` sets no env
        else:
            # A non-literal key (``'en' + 'v'``, a variable, an
            # f-string) cannot be proven not to be ``"env"`` here:
            # it decides like a dynamic unpack.
            kind, value = "unknown", None
    return kind, value


def _dict_env_state(
    expr: ast.AST,
    frame: "_Frame | None",
    *,
    loops: _LoopSpans = (),
    _depth: int = 0,
    _horizon: tuple[int, int] | None = None,
) -> str:
    """``"none"`` / ``"scrubbed"`` / ``"unscrubbed"`` for a dict literal.

    Like :func:`_dict_effective_env` but frame-aware: a ``**<name>``
    unpack counts as scrubbed when the name provably expands to a
    scrubbed env in *frame*, and a literal ``"env"`` value counts only
    when it qualifies via :func:`_is_env_guard_expr`. The LAST
    env-setting entry decides -- an unpack after a literal ``"env"``
    overrides it exactly as at runtime, so a constructor under another
    key (``{'env': os.environ, 'other': build_child_env()}``) or before
    a trailing ``**evil`` never blesses the dict.
    """
    if _depth > 6 or not isinstance(expr, ast.Dict):
        return "unscrubbed"
    if _dict_has_scrub_key(expr):
        # A literal anchor entry (any casing) re-poisons the dict even
        # beside a scrubbed ``env`` -- the scrub is exact by key name.
        return "unscrubbed"
    state = "none"
    dict_pos = (expr.lineno, expr.col_offset)
    for key, entry in zip(expr.keys, expr.values, strict=True):
        if key is None:  # ``**`` unpacking
            if isinstance(entry, ast.Dict):
                sub = _dict_env_state(
                    entry, frame, loops=loops, _depth=_depth + 1, _horizon=_horizon
                )
                if sub != "none":
                    state = sub
            elif _star_has_scrubbed_env(
                entry, frame, loops=loops, _depth=_depth + 1, _horizon=_horizon
            ):
                state = "scrubbed"
            else:
                state = "unscrubbed"
        elif isinstance(key, ast.Constant) and key.value == "env":
            state = (
                "scrubbed"
                if _is_env_guard_expr(
                    entry, frame, loops=loops, _depth=_depth + 1, _horizon=_horizon
                )
                else "unscrubbed"
            )
        elif isinstance(key, ast.Constant):
            continue  # a literal that is not ``"env"`` sets no env
        else:
            # A non-literal key decides unless the frame proves it is
            # a specific literal: ``'en' + 'v'`` at runtime IS
            # ``"env"``, and a variable may hold it -- both must fail
            # closed unless resolution proves a harmless literal.
            resolved: str | None = None
            if frame is not None and isinstance(key, ast.Name):
                resolved = _literal_pop_key(key, frame, dict_pos)
                if (
                    resolved is not None
                    and loops
                    and frame.conditional_in_loops_after(
                        "conditional_bindings", key.id, dict_pos, loops
                    )
                ):
                    resolved = None
            if resolved == "env":
                state = (
                    "scrubbed"
                    if _is_env_guard_expr(
                        entry,
                        frame,
                        loops=loops,
                        _depth=_depth + 1,
                        _horizon=_horizon,
                    )
                    else "unscrubbed"
                )
            elif resolved is not None and resolved.upper() in CHILD_ENV_SCRUB_KEYS:
                return "unscrubbed"
            elif resolved is None:
                state = "unscrubbed"
            # else: provably a harmless literal -- records nothing.
    return state


def _dict_literal_has_scrubbed_env(
    expr: ast.AST,
    frame: "_Frame | None",
    *,
    loops: _LoopSpans = (),
    _depth: int = 0,
    _horizon: tuple[int, int] | None = None,
) -> bool:
    """True when *expr* is a dict literal whose effective (last)
    ``"env"`` entry provably qualifies."""
    return (
        _dict_env_state(expr, frame, loops=loops, _depth=_depth, _horizon=_horizon)
        == "scrubbed"
    )


def _star_kwargs_candidate(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    horizon: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
) -> tuple[tuple[int, int], bool] | None:
    pooled_kwargs = frame.alias_kwargs_entries("kwargs_env", name, lookup_pos)
    before_writes = [(p, v) for p, v in pooled_kwargs if p < horizon]
    if before_writes:
        write_pos, write_value = max(before_writes)
        scrubbed = _is_env_guard_expr(
            write_value,
            frame,
            loops=loops,
            _depth=depth + 1,
            _horizon=horizon,
        )
        return write_pos, scrubbed
    if pooled_kwargs:
        # Writes existing only after *horizon* carry no information
        # about the value at *horizon*: rank them below every real
        # candidate (a scrubbed dict binding still decides), while
        # leaving the spawn unproven when they stand alone.
        return ((-1, -1), False)
    return None


def _star_bound_candidate(
    expr: ast.Name,
    frame: "_Frame",
    lookup_pos: tuple[int, int],
    horizon: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
) -> tuple[tuple[int, int], bool] | None:
    bound_info = frame.latest_binding(expr.id, lookup_pos)
    if bound_info is None:
        return None
    bound_pos, bound = bound_info
    if isinstance(bound, ast.Name) and bound.id == expr.id:
        return None
    return (
        bound_pos,
        _star_has_scrubbed_env(
            bound,
            frame,
            loops=loops,
            _depth=depth + 1,
            _horizon=horizon,
        ),
    )


def _star_name_candidates(
    expr: ast.Name,
    frame: "_Frame",
    lookup_pos: tuple[int, int],
    horizon: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
) -> list[tuple[tuple[int, int], bool]]:
    candidates: list[tuple[tuple[int, int], bool]] = []
    kwargs_candidate = _star_kwargs_candidate(
        frame, expr.id, lookup_pos, horizon, loops=loops, depth=depth
    )
    if kwargs_candidate is not None:
        candidates.append(kwargs_candidate)
    bound_candidate = _star_bound_candidate(
        expr, frame, lookup_pos, horizon, loops=loops, depth=depth
    )
    if bound_candidate is not None:
        candidates.append(bound_candidate)
    return candidates


def _star_before_conditional_writes_scrubbed(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    definite_pos: tuple[int, int],
    horizon: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
) -> bool:
    for write_pos, value in frame.alias_kwargs_entries(
        "conditional_kwargs_env", name, lookup_pos
    ):
        if definite_pos < write_pos < horizon and not _is_env_guard_expr(
            value,
            frame,
            loops=loops,
            _depth=depth + 1,
            _horizon=horizon,
        ):
            return False
    return True


def _star_bindings_after_scrubbed(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    definite_pos: tuple[int, int],
    horizon: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
) -> bool:
    for _, value in frame.conditional_bindings_after(
        name, lookup_pos, definite_pos
    ):
        if not _star_has_scrubbed_env(
            value,
            frame,
            loops=loops,
            _depth=depth + 1,
            _horizon=horizon,
        ):
            return False
    return True


def _star_loop_kwargs_writes_scrubbed(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    horizon: tuple[int, int],
    *,
    loops: _LoopSpans,
    depth: int,
) -> bool:
    for write_pos, value in frame.alias_kwargs_entries(
        "conditional_kwargs_env", name, lookup_pos
    ):
        if (
            write_pos > horizon
            and _pos_in_loops(write_pos, loops)
            and not _is_env_guard_expr(
                value,
                frame,
                loops=loops,
                _depth=depth + 1,
                _horizon=horizon,
            )
        ):
            return False
    return True


def _star_loop_bindings_scrubbed(
    frame: "_Frame",
    name: str,
    lookup_pos: tuple[int, int],
    loops: _LoopSpans,
    *,
    depth: int,
    horizon: tuple[int, int],
) -> bool:
    for _, value in frame.conditional_in_loops_after(
        "conditional_bindings", name, lookup_pos, loops
    ):
        if not _star_has_scrubbed_env(
            value,
            frame,
            loops=loops,
            _depth=depth + 1,
            _horizon=horizon,
        ):
            return False
    return True


def _star_name_env(
    expr: ast.Name,
    frame: "_Frame",
    *,
    loops: _LoopSpans,
    depth: int,
    horizon: tuple[int, int] | None,
) -> bool:
    # Final effective value wins: whichever of the dict binding and
    # the latest ``<name>["env"]`` subscript write comes last before
    # the spawn decides -- an earlier scrubbed write overwritten by
    # an unscrubbed one (or a rebinding to an unscrubbed dict) fails.
    # Binding lookup uses this name node's own position (where it
    # was evaluated -- an alias assignment for a hop), while
    # subscript/kwargs writes are judged up to ``horizon`` (the
    # spawn position threaded through alias captures): mutating
    # the shared dict through the original name after
    # ``alias = options`` therefore taints ``**alias``, but
    # rebinding the original name does not.
    lookup_pos = (expr.lineno, expr.col_offset)
    effective_horizon = horizon if horizon is not None else lookup_pos
    candidates = _star_name_candidates(
        expr,
        frame,
        lookup_pos,
        effective_horizon,
        loops=loops,
        depth=depth,
    )
    if not candidates:
        return False
    definite_pos, definite_scrubbed = max(
        candidates, key=lambda candidate: candidate[0]
    )
    # Conditional writes after the definite write run only on some
    # paths: the spawn is scrubbed only if the definite value is
    # scrubbed AND every conditional write after it is scrubbed
    # (a conditional scrubbed write cannot rescue an unscrubbed
    # definite value on the fall-through path).
    if not _star_before_conditional_writes_scrubbed(
        frame,
        expr.id,
        lookup_pos,
        definite_pos,
        effective_horizon,
        loops=loops,
        depth=depth,
    ):
        return False
    if not _star_bindings_after_scrubbed(
        frame,
        expr.id,
        lookup_pos,
        definite_pos,
        effective_horizon,
        loops=loops,
        depth=depth,
    ):
        return False
    # Loop-carried: conditional writes after the spawn inside an
    # enclosing loop body (``<name>["env"] = ...`` or a rebinding)
    # run before the next iteration's spawn, so every such write
    # must itself be scrubbed -- a backwards-only look misses them.
    if not _star_loop_kwargs_writes_scrubbed(
        frame,
        expr.id,
        lookup_pos,
        effective_horizon,
        loops=loops,
        depth=depth,
    ):
        return False
    if not _star_loop_bindings_scrubbed(
        frame,
        expr.id,
        lookup_pos,
        loops,
        depth=depth,
        horizon=effective_horizon,
    ):
        return False
    return definite_scrubbed


def _star_has_scrubbed_env(
    expr: ast.AST | None,
    frame: "_Frame | None",
    *,
    loops: _LoopSpans = (),
    _depth: int = 0,
    _horizon: tuple[int, int] | None = None,
) -> bool:
    """True when expanding ``**expr`` provably supplies a scrubbed env.

    Only two forms qualify, resolved in the *enclosing function frame*:
    a dict literal carrying ``"env": <guard>`` (kotlin ``**options``
    binding), or a ``<name>["env"] = <guard>`` subscript write (rust
    nested ``run`` shim) -- and only as the *final* effective write
    before the spawn: a later overwrite or rebinding to an unscrubbed
    env fails. A dict that never sets ``env`` (jscpd ``popen_kwargs``)
    fails -- there is no blanket star-kwargs exemption.
    """
    if expr is None or _depth > 6:
        return False
    if isinstance(expr, ast.Dict):
        return _dict_literal_has_scrubbed_env(
            expr,
            frame,
            loops=loops,
            _depth=_depth + 1,
            _horizon=_horizon,
        )
    if isinstance(expr, ast.Name):
        if frame is None:
            return False
        return _star_name_env(
            expr, frame, loops=loops, depth=_depth, horizon=_horizon
        )
    if isinstance(expr, ast.IfExp):
        return _star_has_scrubbed_env(
            expr.body,
            frame,
            loops=loops,
            _depth=_depth + 1,
            _horizon=_horizon,
        ) and _star_has_scrubbed_env(
            expr.orelse,
            frame,
            loops=loops,
            _depth=_depth + 1,
            _horizon=_horizon,
        )
    return False


def _latest_binding_entry(
    table: dict[str, list[tuple[tuple[int, int], ast.AST]]],
    name: str,
    pos: tuple[int, int],
) -> tuple[tuple[int, int], ast.AST] | None:
    best: tuple[tuple[int, int], ast.AST] | None = None
    for cand_pos, value in table.get(name, ()):
        if cand_pos < pos and (best is None or cand_pos > best[0]):
            best = (cand_pos, value)
    return best


class _Frame:
    """One function scope: name bindings and subscript env writes.

    Resolution is scope- and position-aware: a name resolves only to a
    binding earlier in the same frame (or an enclosing frame for closures),
    so a scrubbed ``options``/``kwargs["env"]`` in one function can never
    bless a bare spawn in another (module-wide last-write-wins could).
    """

    def __init__(self, parent: "_Frame | None" = None) -> None:
        self.parent = parent
        self.bindings: dict[str, list[tuple[tuple[int, int], ast.AST]]] = {}
        self.kwargs_env: dict[
            str, list[tuple[tuple[int, int], ast.AST]]
        ] = {}
        # Writes under a conditional context (if/try/loop/match body):
        # they may or may not run, so they never replace the definite
        # value -- but an unscrubbed one taints every path through it.
        self.conditional_bindings: dict[
            str, list[tuple[tuple[int, int], ast.AST]]
        ] = {}
        self.conditional_kwargs_env: dict[
            str, list[tuple[tuple[int, int], ast.AST]]
        ] = {}
        self.params: set[str] = set()
        # ``pop``/``setdefault`` calls whose key is resolved only
        # after the whole frame is collected (see
        # :func:`_flush_pending_pops`): (dict name, conditional, pos, call).
        self.pending_pops: list[
            tuple[str, bool, tuple[int, int], ast.Call]
        ] = []

    def record(self, name: str, pos: tuple[int, int], value: ast.AST) -> None:
        self.bindings.setdefault(name, []).append((pos, value))

    def record_conditional(
        self, name: str, pos: tuple[int, int], value: ast.AST
    ) -> None:
        self.conditional_bindings.setdefault(name, []).append((pos, value))

    def record_kwargs_env(
        self, name: str, pos: tuple[int, int], value: ast.AST
    ) -> None:
        self.kwargs_env.setdefault(name, []).append((pos, value))

    def record_conditional_kwargs_env(
        self, name: str, pos: tuple[int, int], value: ast.AST
    ) -> None:
        self.conditional_kwargs_env.setdefault(name, []).append((pos, value))

    def _conditional_after(
        self,
        table_name: str,
        name: str,
        pos: tuple[int, int],
        after_pos: tuple[int, int],
    ) -> list[tuple[tuple[int, int], ast.AST]]:
        out: list[tuple[tuple[int, int], ast.AST]] = []
        frame: _Frame | None = self
        while frame is not None:
            table: dict[str, list[tuple[tuple[int, int], ast.AST]]] = getattr(
                frame, table_name
            )
            for cand_pos, value in table.get(name, ()):
                if after_pos < cand_pos < pos:
                    out.append((cand_pos, value))
            frame = frame.parent
        return out

    def conditional_bindings_after(
        self,
        name: str,
        pos: tuple[int, int],
        after_pos: tuple[int, int],
    ) -> list[tuple[tuple[int, int], ast.AST]]:
        return self._conditional_after(
            "conditional_bindings", name, pos, after_pos
        )

    def conditional_in_loops_after(
        self,
        table_name: str,
        name: str,
        pos: tuple[int, int],
        loops: _LoopSpans,
    ) -> list[tuple[tuple[int, int], ast.AST]]:
        """Conditional writes to *name* after *pos* inside any of *loops*.

        Such a write runs after the spawn at *pos* within one loop
        iteration and therefore before the next iteration's spawn --
        the forward direction :meth:`_conditional_after` cannot see.
        """
        out: list[tuple[tuple[int, int], ast.AST]] = []
        if not loops:
            return out
        frame: _Frame | None = self
        while frame is not None:
            table: dict[str, list[tuple[tuple[int, int], ast.AST]]] = getattr(
                frame, table_name
            )
            for cand_pos, value in table.get(name, ()):
                if cand_pos > pos and any(
                    start <= cand_pos <= end for start, end in loops
                ):
                    out.append((cand_pos, value))
            frame = frame.parent
        return out

    def latest_before(
        self, table: dict[str, list[tuple[tuple[int, int], ast.AST]]], name: str, pos: tuple[int, int]
    ) -> ast.AST | None:
        best: ast.AST | None = None
        best_pos: tuple[int, int] | None = None
        for cand_pos, value in table.get(name, ()):
            if cand_pos < pos and (best_pos is None or cand_pos > best_pos):
                best, best_pos = value, cand_pos
        return best

    def resolve_name(self, name: str, pos: tuple[int, int]) -> ast.AST | None:
        frame: _Frame | None = self
        while frame is not None:
            bound = frame.latest_before(frame.bindings, name, pos)
            if bound is not None:
                return bound
            if name in frame.params:
                # A parameter in ANY frame on the chain shadows every outer
                # binding — its value is whatever callers pass, never
                # provably scrubbed. Restricting the stop to the starting
                # frame would let a nested lambda's lookup walk past an
                # enclosing param frame and inherit an outer scrubbed
                # binding the spawn does not actually see.
                return None
            frame = frame.parent
        return None

    def latest_binding(
        self, name: str, pos: tuple[int, int]
    ) -> tuple[tuple[int, int], ast.AST] | None:
        """``(pos, value)`` of the latest binding of *name* before *pos*,
        walking enclosing frames like :meth:`resolve_name`."""
        frame: _Frame | None = self
        while frame is not None:
            entry = _latest_binding_entry(frame.bindings, name, pos)
            if entry is not None:
                return entry
            if name in frame.params:
                return None  # parameter in any chain frame: shadows outer
            frame = frame.parent
        return None

    def _all_names(self) -> set[str]:
        out: set[str] = set()
        frame: _Frame | None = self
        while frame is not None:
            out.update(frame.bindings)
            out.update(frame.conditional_bindings)
            out.update(frame.kwargs_env)
            out.update(frame.conditional_kwargs_env)
            frame = frame.parent
        return out

    def _definite_identity(
        self, name: str, pos: tuple[int, int]
    ) -> tuple[str, tuple[int, int] | None]:
        """Identity ``(root name, root binding pos)`` of the object
        *name* denotes at *pos*, following definite ``alias =
        <name>`` hops iteratively (each hop looked up where the
        alias was bound; a visited set terminates cycles, with no
        depth cap a long alias chain could slip under). The binding
        position distinguishes incarnations: a name rebound to a
        new dict is a different object than the one an older alias
        captured."""
        visited: set[str] = set()
        cur_name, cur_pos = name, pos
        while cur_name not in visited:
            visited.add(cur_name)
            info = self.latest_binding(cur_name, cur_pos)
            if info is None:
                return cur_name, None
            bound_pos, bound = info
            if isinstance(bound, ast.Name):
                cur_name, cur_pos = bound.id, (bound.lineno, bound.col_offset)
                continue
            return cur_name, bound_pos
        return cur_name, None

    def _possible_identities(
        self, name: str, pos: tuple[int, int]
    ) -> set[tuple[str, object]]:
        """Identities *name* may denote at *pos*: its definite
        identity plus, fail-closed, every identity a conditional
        binding after the definite one (``if c: alias = options``)
        may have installed -- a mutation through such a conditional
        alias mutates the root object on that path."""
        out: set[tuple[str, object]] = set()
        stack: list[tuple[str, tuple[int, int]]] = [(name, pos)]
        seen: set[tuple[str, tuple[int, int]]] = set()
        while stack:
            cur_name, cur_pos = stack.pop()
            if (cur_name, cur_pos) in seen:
                continue
            seen.add((cur_name, cur_pos))
            out.add(self._definite_identity(cur_name, cur_pos))
            info = self.latest_binding(cur_name, cur_pos)
            definite_pos = info[0] if info is not None else (-1, -1)

            def push_value(value: ast.AST) -> None:
                if isinstance(value, ast.Name):
                    stack.append((value.id, (value.lineno, value.col_offset)))
                elif isinstance(value, ast.IfExp):
                    push_value(value.body)
                    push_value(value.orelse)
                else:
                    out.add(("<expr>", id(value)))

            if info is not None and isinstance(info[1], ast.IfExp):
                push_value(info[1])
            for _, value in self.conditional_bindings_after(
                cur_name, cur_pos, definite_pos
            ):
                push_value(value)
        return out

    def _append_alias_entries(
        self,
        alias: str,
        table_name: str,
        roots: set[tuple[str, object]],
        out: list[tuple[tuple[int, int], ast.AST]],
    ) -> None:
        frame: _Frame | None = self
        while frame is not None:
            table: dict[str, list[tuple[tuple[int, int], ast.AST]]] = getattr(
                frame, table_name
            )
            for cand_pos, value in table.get(alias, ()):
                if self._possible_identities(alias, cand_pos) & roots:
                    out.append((cand_pos, value))
            frame = frame.parent

    def alias_kwargs_entries(
        self, table_name: str, name: str, lookup_pos: tuple[int, int]
    ) -> list[tuple[tuple[int, int], ast.AST]]:
        """Kwargs-env writes mutating the object *name* denotes at
        *lookup_pos*, pooled across alias names: an entry recorded
        under ``alias`` counts when the identities ``alias`` may
        denote at the write position intersect those of *name* at
        *lookup_pos* -- same root name *and* incarnation, both
        directions of alias mutation, conditional aliases included."""
        roots = self._possible_identities(name, lookup_pos)
        out: list[tuple[tuple[int, int], ast.AST]] = []
        for alias in self._all_names():
            self._append_alias_entries(alias, table_name, roots, out)
        return out


def _record_env_write(
    frame: _Frame, conditional: bool, name: str, pos: tuple[int, int], value: ast.AST
) -> None:
    """Route an env-relevant write to the definite or conditional table."""
    if conditional:
        frame.record_conditional_kwargs_env(name, pos, value)
    else:
        frame.record_kwargs_env(name, pos, value)


def _record_subscript_write(
    frame: _Frame,
    conditional: bool,
    name: str,
    pos: tuple[int, int],
    slice_node: ast.AST,
    value: ast.AST,
    fallback: ast.AST,
) -> None:
    """Record a ``<name>[key] = value`` write by its key's meaning.

    ``"env"`` records *value* (the kwargs-env mechanism). A scrubbed
    key (any casing) or a key that cannot be proven harmless records
    *fallback* (the write statement), which never qualifies as a
    scrubbed env -- reinserting the anchor into a dict that was
    scrubbed at binding time must fail closed, exactly like a
    non-literal ``pop`` key. Any other literal string key records
    nothing.
    """
    if isinstance(slice_node, ast.Constant) and isinstance(slice_node.value, str):
        if slice_node.value == "env":
            _record_env_write(frame, conditional, name, pos, value)
        elif _is_scrub_key_node(slice_node):
            _record_env_write(frame, conditional, name, pos, fallback)
        return
    _record_env_write(frame, conditional, name, pos, fallback)


def _record_binding_target(
    frame: "_Frame",
    conditional: bool,
    target: ast.AST,
    value: ast.AST,
    pos: tuple[int, int],
    fallback: ast.AST,
) -> None:
    """Record one assignment target, unpacking tuple/list targets.

    A paired unpack (``options, timeout = {...}, 5``) binds each
    element its own value; any other unpack binds the whole
    right-hand side, which never qualifies as a scrubbed env --
    an unpacked rebinding must not leave a stale scrubbed binding
    alive for a later spawn.
    """
    if isinstance(target, ast.Name):
        if conditional:
            frame.record_conditional(target.id, pos, value)
        else:
            frame.record(target.id, pos, value)
    elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
        _record_subscript_write(
            frame, conditional, target.value.id, pos, target.slice, value, fallback
        )
    elif isinstance(target, (ast.Tuple, ast.List)):
        if (
            isinstance(value, (ast.Tuple, ast.List))
            and len(value.elts) == len(target.elts)
        ):
            for elt, sub_value in zip(target.elts, value.elts, strict=True):
                _record_binding_target(
                    frame, conditional, elt, sub_value, pos, fallback
                )
        else:
            for elt in target.elts:
                _record_binding_target(
                    frame, conditional, elt, value, pos, fallback
                )
    elif isinstance(target, ast.Starred):
        _record_binding_target(
            frame, conditional, target.value, value, pos, fallback
        )


_BRANCH_NODES = (
    ast.If,
    ast.Try,
    ast.TryStar,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Match,
)


def _record_name_binding(
    frame: "_Frame",
    conditional: bool,
    name: str,
    pos: tuple[int, int],
    value: ast.AST,
) -> None:
    if conditional:
        frame.record_conditional(name, pos, value)
    else:
        frame.record(name, pos, value)


def _record_conditional_targets_at(
    frame: "_Frame",
    target: ast.AST,
    pos: tuple[int, int],
    iter_expr: ast.AST,
) -> None:
    for target_name in ast.walk(target):
        if isinstance(target_name, ast.Name):
            frame.record_conditional(target_name.id, pos, iter_expr)


def _record_conditional_targets_own_pos(
    frame: "_Frame",
    target: ast.AST,
    iter_expr: ast.AST,
) -> None:
    for target_name in ast.walk(target):
        if isinstance(target_name, ast.Name):
            frame.record_conditional(
                target_name.id,
                (target_name.lineno, target_name.col_offset),
                iter_expr,
            )


def _collect_assign(
    node: ast.Assign,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    for target in node.targets:
        _record_binding_target(
            frame, conditional, target, node.value, pos, node
        )


def _collect_ann_assign(
    node: ast.AnnAssign,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if node.value is None:
        return
    target = node.target
    if isinstance(target, ast.Name):
        _record_name_binding(
            frame, conditional, target.id, pos, node.value
        )
        return
    if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
        _record_subscript_write(
            frame,
            conditional,
            target.value.id,
            pos,
            target.slice,
            node.value,
            node,
        )


def _collect_comprehension_targets(
    node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
    frame: "_Frame",
    pos: tuple[int, int],
) -> None:
    # Comprehension targets bind before the element runs each
    # iteration, whatever their textual position: record them
    # at the comprehension's opening position so a pop/key
    # read in the element cannot resolve to a pre-loop literal.
    for generator in node.generators:
        _record_conditional_targets_at(
            frame, generator.target, pos, generator.iter
        )


def _collect_with_items(
    node: ast.With | ast.AsyncWith,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    for item in node.items:
        if item.optional_vars is not None:
            _record_binding_target(
                frame,
                conditional,
                item.optional_vars,
                item.context_expr,
                pos,
                node,
            )


def _collect_named_expr(
    node: ast.NamedExpr,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    # ``(options := {...})`` binds exactly like an assignment;
    # in a short-circuited/ternary operand *conditional* is
    # already True, so the binding records conditional there.
    if isinstance(node.target, ast.Name):
        _record_name_binding(
            frame, conditional, node.target.id, pos, node.value
        )


def _slice_is_provably_harmless(slice_node: ast.AST) -> bool:
    return (
        isinstance(slice_node, ast.Constant)
        and isinstance(slice_node.value, str)
        and slice_node.value != "env"
    )


def _record_delete_target(
    frame: "_Frame",
    conditional: bool,
    target: ast.AST,
    pos: tuple[int, int],
    node: ast.Delete,
) -> None:
    if not isinstance(target, ast.Subscript):
        return
    if not isinstance(target.value, ast.Name):
        return
    if _slice_is_provably_harmless(target.slice):
        return
    # ``del kwargs["env"]`` (or a key that cannot be
    # proven harmless): the spawn then inherits the
    # parent env unscrubbed -- record unproven.
    _record_env_write(frame, conditional, target.value.id, pos, node)


def _collect_delete(
    node: ast.Delete,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    for target in node.targets:
        _record_delete_target(frame, conditional, target, pos, node)


def _augassign_slice_touches_env(slice_node: ast.AST) -> bool:
    if not (
        isinstance(slice_node, ast.Constant)
        and isinstance(slice_node.value, str)
    ):
        return True
    return slice_node.value == "env" or _is_scrub_key_node(slice_node)


def _record_name_augassign(
    name: str,
    value: ast.AST,
    node: ast.AugAssign,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if not isinstance(value, ast.Dict):
        _record_env_write(frame, conditional, name, pos, node)
        return
    if _dict_has_scrub_key(value):
        _record_env_write(frame, conditional, name, pos, node)
        return
    # ``kwargs |= {'env': build...(), **evil}``: the trailing
    # unpack overrides the literal at runtime, so only the
    # EFFECTIVE env determination may be recorded.
    kind, env_value = _dict_effective_env(value)
    if kind == "env":
        assert env_value is not None
        _record_env_write(frame, conditional, name, pos, env_value)
    elif kind == "unknown":
        _record_env_write(frame, conditional, name, pos, node)
    # "none": provably never touches ``env`` -- record nothing.


def _record_subscript_augassign(
    name: str,
    slice_node: ast.AST,
    node: ast.AugAssign,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if _augassign_slice_touches_env(slice_node):
        _record_env_write(frame, conditional, name, pos, node)


def _collect_augassign(
    node: ast.AugAssign,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if not isinstance(node.op, ast.BitOr):
        return
    target = node.target
    if isinstance(target, ast.Name):
        _record_name_augassign(
            target.id, node.value, node, frame, conditional, pos
        )
        return
    if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
        _record_subscript_augassign(
            target.value.id, target.slice, node, frame, conditional, pos
        )


def _collect_setitem_call(
    node: ast.Call,
    name: str,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if len(node.args) >= 2:
        _record_subscript_write(
            frame,
            conditional,
            name,
            pos,
            node.args[0],
            node.args[1],
            node,
        )


def _collect_delitem_call(
    node: ast.Call,
    name: str,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if node.args and not _slice_is_provably_harmless(node.args[0]):
        _record_env_write(frame, conditional, name, pos, node)


def _collect_pop_call(
    node: ast.Call,
    name: str,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if node.args:
        # Defer: a rebinding of the key name later in a loop
        # enclosing this call is invisible until the frame
        # is fully collected (see ``_flush_pending_pops``).
        frame.pending_pops.append((name, conditional, pos, node))


def _collect_call_attr(
    node: ast.Call,
    attr: str,
    name: str,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if attr == "update":
        _record_update_env_write(node, frame, conditional)
    elif attr in {"clear", "popitem"}:
        _record_env_write(frame, conditional, name, pos, node)
    elif attr == "__setitem__":
        _collect_setitem_call(node, name, frame, conditional, pos)
    elif attr == "__delitem__":
        _collect_delitem_call(node, name, frame, conditional, pos)
    elif attr in {"pop", "setdefault"}:
        _collect_pop_call(node, name, frame, conditional, pos)


def _collect_call(
    node: ast.AST,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if not isinstance(node, ast.Call):
        return
    func = node.func
    if not isinstance(func, ast.Attribute) or not isinstance(func.value, ast.Name):
        return
    _collect_call_attr(
        node, func.attr, func.value.id, frame, conditional, pos
    )


def _collect_boolop(
    node: ast.BoolOp, frame: "_Frame", conditional: bool
) -> None:
    # The first operand always evaluates; later operands are
    # short-circuited behind it and run only conditionally.
    for index, child in enumerate(node.values):
        _collect_frame(child, frame, conditional if index == 0 else True)


def _collect_ifexp(
    node: ast.IfExp, frame: "_Frame", conditional: bool
) -> None:
    _collect_frame(node.test, frame, conditional)
    _collect_frame(node.body, frame, True)
    _collect_frame(node.orelse, frame, True)


def _child_is_conditional(node: ast.AST, conditional: bool) -> bool:
    # Comprehension elements and lambda bodies may run zero times
    # (empty iterable, never-called lambda): writes inside them are
    # conditional, never definite overwrites.
    return (
        conditional
        or isinstance(node, _BRANCH_NODES)
        or isinstance(
            node,
            (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda),
        )
    )


def _collect_children(
    node: ast.AST, frame: "_Frame", conditional: bool
) -> None:
    child_conditional = _child_is_conditional(node, conditional)
    for child in ast.iter_child_nodes(node):
        _collect_frame(child, frame, child_conditional)


def _collect_statement_write(
    node: ast.AST,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
) -> None:
    if isinstance(node, ast.Assign):
        _collect_assign(node, frame, conditional, pos)
    elif isinstance(node, ast.AnnAssign):
        _collect_ann_assign(node, frame, conditional, pos)
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        _collect_with_items(node, frame, conditional, pos)
    elif isinstance(node, ast.NamedExpr):
        _collect_named_expr(node, frame, conditional, pos)
    elif isinstance(node, ast.Delete):
        _collect_delete(node, frame, conditional, pos)
    elif isinstance(node, ast.AugAssign):
        _collect_augassign(node, frame, conditional, pos)


def _collect_target_binding(
    node: ast.AST, frame: "_Frame", pos: tuple[int, int]
) -> None:
    if isinstance(
        node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
    ):
        _collect_comprehension_targets(node, frame, pos)
    elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        # A loop target rebinds on every iteration the loop runs
        # (zero iterations leave the prior binding): a conditional
        # binding, so a key/env name reused as a loop target can
        # never be resolved to its pre-loop literal.
        _record_conditional_targets_own_pos(frame, node.target, node.iter)


def _collect_frame(node: ast.AST, frame: _Frame, conditional: bool = False) -> None:
    """Record bindings/subscripts belonging to *frame* (not nested scopes).

    Writes under a branch node (if/try/loop/match), or in a
    short-circuited/ternary operand, are conditional: recorded
    separately so a conditional overwrite can neither rescue an
    unscrubbed definite value nor hide behind a scrubbed one.
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return  # nested scope: collected into its own frame on entry
    pos = (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))
    _collect_statement_write(node, frame, conditional, pos)
    _collect_target_binding(node, frame, pos)
    _collect_call(node, frame, conditional, pos)
    # Short-circuit / ternary expressions: the body/orelse operands run
    # only conditionally (``c and kwargs.update(env=build...())`` must
    # not count as a definite overwrite), while an IfExp test always
    # evaluates when the IfExp itself does.
    if isinstance(node, ast.BoolOp):
        _collect_boolop(node, frame, conditional)
        return
    if isinstance(node, ast.IfExp):
        _collect_ifexp(node, frame, conditional)
        return
    _collect_children(node, frame, conditional)


def _literal_string_value(expr: ast.AST) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    return None


def _literal_pop_name_key(
    expr: ast.Name,
    frame: "_Frame",
    pos: tuple[int, int],
    loops: _LoopSpans,
) -> str | None:
    info = frame.latest_binding(expr.id, pos)
    if info is None:
        return None
    bound_pos, bound = info
    literal = _literal_string_value(bound)
    if literal is None:
        return None
    if frame.conditional_bindings_after(expr.id, pos, bound_pos):
        return None
    if loops and frame.conditional_in_loops_after(
        "conditional_bindings", expr.id, pos, loops
    ):
        return None
    return literal


def _literal_pop_key(
    expr: ast.AST,
    frame: "_Frame",
    pos: tuple[int, int],
    loops: _LoopSpans = (),
) -> str | None:
    """Literal string key of a ``pop``/``setdefault`` argument, else None.

    A name counts only when its latest definite binding before *pos*
    is that literal and no conditional rebinding intervenes; anything
    else (parameter, call, subscript) is unproven and fails closed.
    A conditional rebinding after *pos* inside a loop in *loops*
    (``key = 'timeout'`` ... ``pop(key)`` ... ``key = 'env'`` in the
    same loop body) pops the new key on the next iteration, so it
    disqualifies the literal too.
    """
    if isinstance(expr, ast.Constant):
        return _literal_string_value(expr)
    if isinstance(expr, ast.Name):
        return _literal_pop_name_key(expr, frame, pos, loops)
    return None


def _loop_spans(root: ast.AST) -> _LoopSpans:
    return tuple(
        _node_span(node)
        for node in ast.walk(root)
        if isinstance(
            node,
            (
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.ListComp,
                ast.SetComp,
                ast.DictComp,
                ast.GeneratorExp,
            ),
        )
    )


def _enclosing_loop_spans(
    spans: _LoopSpans, pos: tuple[int, int]
) -> _LoopSpans:
    return tuple(
        span for span in spans if span[0] <= pos <= span[1]
    )


def _pending_pop_key(
    node: ast.Call,
    frame: "_Frame",
    pos: tuple[int, int],
    enclosing: _LoopSpans,
) -> str | None:
    if not node.args:
        return None
    return _literal_pop_key(node.args[0], frame, pos, loops=enclosing)


def _pending_pop_records_env(node: ast.Call, key: str | None) -> bool:
    if key is None or key == "env":
        return True
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "setdefault"
        and key.upper() in CHILD_ENV_SCRUB_KEYS
    )


def _flush_pending_pops(frame: "_Frame", root: ast.AST) -> None:
    """Resolve deferred ``pop``/``setdefault`` keys for a whole frame.

    Runs after :func:`_collect_frame` has seen every statement of
    the frame: only then is a conditional rebinding of the key name
    inside a loop enclosing the pop (which happens after the pop in
    source order, and pops the new key on the next iteration)
    visible, so the pop fails closed instead of trusting the
    binding that was latest when the pop was first visited.
    """
    if not frame.pending_pops:
        return
    spans = _loop_spans(root)
    pending, frame.pending_pops = frame.pending_pops, []
    for name, conditional, pos, node in pending:
        enclosing = _enclosing_loop_spans(spans, pos)
        key = _pending_pop_key(node, frame, pos, enclosing)
        if _pending_pop_records_env(node, key):
            _record_env_write(frame, conditional, name, pos, node)


def _keyword_has_scrub_key(kw: ast.keyword) -> bool:
    if kw.arg is not None:
        return kw.arg.upper() in CHILD_ENV_SCRUB_KEYS
    return isinstance(kw.value, ast.Dict) and _dict_has_scrub_key(kw.value)


def _update_has_scrub_key(node: ast.Call) -> bool:
    if (
        node.args
        and isinstance(node.args[0], ast.Dict)
        and _dict_has_scrub_key(node.args[0])
    ):
        return True
    return any(_keyword_has_scrub_key(kw) for kw in node.keywords)


def _positional_update_env(
    node: ast.Call,
) -> tuple[str, ast.AST | None]:
    if not node.args:
        return "none", None
    if len(node.args) == 1 and isinstance(node.args[0], ast.Dict):
        return _dict_effective_env(node.args[0])
    return "unknown", None


def _keyword_update_env(
    kw: ast.keyword,
) -> tuple[str, ast.AST | None] | None:
    if kw.arg == "env":
        return "env", kw.value
    if kw.arg is None:
        if isinstance(kw.value, ast.Dict):
            return _dict_effective_env(kw.value)
        return "unknown", None
    return None


def _merge_update_keywords(
    keywords: list[ast.keyword],
    positional_kind: str,
    positional_value: ast.AST | None,
) -> tuple[str, ast.AST | None, int, bool]:
    kind, value = positional_kind, positional_value
    env_sources = 0
    kw_from_star = False
    for kw in keywords:
        keyword_env = _keyword_update_env(kw)
        if keyword_env is None:
            continue
        kw_kind, kw_value = keyword_env
        if kw_kind == "none":
            continue
        env_sources += 1
        kw_from_star = kw.arg is None
        kind, value = kw_kind, kw_value
    return kind, value, env_sources, kw_from_star


def _update_source_conflicts(
    env_sources: int, positional_kind: str, kw_from_star: bool
) -> bool:
    if env_sources > 1:
        return True
    return (
        env_sources == 1
        and positional_kind != "none"
        and kw_from_star
    )


def _record_update_result(
    node: ast.Call,
    name: str,
    frame: "_Frame",
    conditional: bool,
    pos: tuple[int, int],
    *,
    positional_kind: str,
    kind: str,
    value: ast.AST | None,
    env_sources: int,
    kw_from_star: bool,
) -> None:
    if _update_source_conflicts(env_sources, positional_kind, kw_from_star):
        _record_env_write(frame, conditional, name, pos, node)
        return
    if kind == "env":
        assert value is not None
        _record_env_write(frame, conditional, name, pos, value)
        return
    if kind == "unknown":
        _record_env_write(frame, conditional, name, pos, node)


def _record_update_env_write(
    node: ast.Call, frame: "_Frame", conditional: bool = False
) -> None:
    """Record a ``<name>.update(...)`` that may overwrite ``<name>["env"]``.

    Every argument form is inspected, in call order: the positional
    mapping, an explicit ``env=`` keyword, and EACH ``**`` expansion
    (a second ``**{'env': ...}`` behind a benign first
    ``**{'timeout': ...}`` must not hide). Keyword/``**`` sources win
    over the positional mapping; a source whose effective env
    determination (see :func:`_dict_effective_env`) is ``"none"``
    (``**{'timeout': 5}``) leaves the earlier determination in place.
    The winning ``"env"`` value is recorded as the latest env write
    for *name*; an ``"unknown"`` determination (mapping argument,
    dynamic ``**`` unpack, trailing ``**evil`` after a literal
    ``"env"``) records the call itself, which never qualifies as a
    scrubbed env -- failing closed rather than letting an overwritten
    scrubbed write stand. Two env-setting keyword/``**`` sources are
    a runtime ``TypeError`` (duplicate keyword), so the dict is left
    unchanged: fail closed via the call node rather than guessing
    which source the analyzer should believe if the call sits in a
    ``try``. An update that provably does not touch ``env`` records
    nothing.
    """
    name = node.func.value.id  # type: ignore[attr-defined]
    pos = (node.lineno, node.col_offset)

    # A literal scrubbed key (any casing) in ANY source -- positional
    # dict, ``<anchor>=`` keyword, or ``**`` dict -- re-poisons the
    # target dict regardless of its ``env`` determination.
    if _update_has_scrub_key(node):
        _record_env_write(frame, conditional, name, pos, node)
        return

    positional_kind, positional_value = _positional_update_env(node)
    kind, value, env_sources, kw_from_star = _merge_update_keywords(
        node.keywords, positional_kind, positional_value
    )
    _record_update_result(
        node,
        name,
        frame,
        conditional,
        pos,
        positional_kind=positional_kind,
        kind=kind,
        value=value,
        env_sources=env_sources,
        kw_from_star=kw_from_star,
    )


def _frame_params(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
) -> set[str]:
    args = node.args
    names = {
        a.arg
        for a in (
            *args.posonlyargs,
            *args.args,
            *args.kwonlyargs,
        )
    }
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _spawn_keyword_env_state(
    kw: ast.keyword,
    frame: "_Frame",
    loops: _LoopSpans,
) -> str:
    if kw.arg == "env":
        return (
            "scrubbed"
            if _is_env_guard_expr(kw.value, frame, loops=loops)
            else "unscrubbed"
        )
    if kw.arg is not None:
        return "ignore"
    if isinstance(kw.value, ast.Dict):
        return _dict_env_state(kw.value, frame, loops=loops)
    if _star_has_scrubbed_env(kw.value, frame, loops=loops):
        return "scrubbed"
    return "ignore"


def _is_spawn_func_composite(
    expr: ast.AST, module_aliases: set[str]
) -> bool:
    return isinstance(
        expr,
        (
            ast.Subscript,
            ast.IfExp,
            ast.BoolOp,
            ast.Starred,
            ast.List,
            ast.Tuple,
            ast.Dict,
        ),
    ) and _is_spawn_func_expr(expr, module_aliases)


class _SpawnVisitor(ast.NodeVisitor):
    """Collect spawn sites that lack a provably scrubbed ``env=``.

    A spawn passes only when its ``env=`` expression is (top-level) a
    ``build_child_env`` call -- or a name/IfExp resolving to one in the
    enclosing frame -- or, for ``**kwargs`` spawns, the expanded dict
    provably carries ``"env": build_child_env(...)`` in that frame. No
    star-kwargs exemption: ``Popen(..., **popen_kwargs)`` fails.
    """

    def __init__(
        self,
        module_aliases: set[str],
        func_aliases: set[str],
    ) -> None:
        self.module_aliases = module_aliases
        self.func_aliases = func_aliases
        self.stack: list[str] = []
        self.frames: list[_Frame] = [_Frame()]  # module frame
        self.loops: list[tuple[tuple[int, int], tuple[int, int]]] = []
        self.violations: list[tuple[int, str]] = []

    def _qualname(self) -> str:
        return ".".join(self.stack) if self.stack else "<module>"

    def _frame(self) -> _Frame:
        return self.frames[-1]

    def _visit_arg_annotations(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        for arg in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            node.args.vararg,
            node.args.kwarg,
        ):
            if arg is not None and arg.annotation is not None:
                self.visit(arg.annotation)

    def _visit_function_header(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        # Decorators, defaults, and annotations evaluate in the enclosing
        # scope at definition time: they are visited before the new frame
        # exists (annotations only as strings under the future import, but
        # the guard cannot assume the scanned module uses it).
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)
        self._visit_arg_annotations(node)
        if node.returns is not None:
            self.visit(node.returns)
        self._visit_type_params(node)

    def _function_frame(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> _Frame:
        parent = self._frame()
        frame = _Frame(parent)
        frame.params = _frame_params(node)
        for stmt in node.body:
            _collect_frame(stmt, frame)
        _flush_pending_pops(frame, node)
        return frame

    def _visit_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        self._visit_function_header(node)
        frame = self._function_frame(node)
        self.frames.append(frame)
        self.stack.append(node.name)
        for stmt in node.body:
            self.visit(stmt)
        self.stack.pop()
        self.frames.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        # Spawn checking inside a lambda body needs the params to shadow:
        # without a param-aware frame a shadowed name resolves to whatever
        # the enclosing scope holds, so a scrubbed outer binding would bless
        # ``lambda options: run(**options)`` regardless of what callers pass.
        # Writes inside the body stay collected into the enclosing frame as
        # conditional (the lambda may never run); this frame only scopes
        # resolution, so it carries no collected writes of its own.
        # Defaults evaluate in the ENCLOSING scope at definition time, so
        # they are visited before the param frame exists.
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)
        parent = self._frame()
        frame = _Frame(parent)
        frame.params = _frame_params(node)
        self.frames.append(frame)
        self.visit(node.body)
        self.frames.pop()

    @staticmethod
    def _loop_span(node: ast.For | ast.AsyncFor | ast.While) -> tuple[
        tuple[int, int], tuple[int, int]
    ]:
        return _node_span(node)

    def visit_For(self, node: ast.For) -> None:
        self.loops.append(self._loop_span(node))
        self.generic_visit(node)
        self.loops.pop()

    visit_AsyncFor = visit_For  # type: ignore[assignment]
    visit_While = visit_For  # type: ignore[assignment]

    def visit_ListComp(self, node: ast.ListComp) -> None:
        # A spawn in a comprehension element repeats per iteration
        # exactly like a loop body spawn: writes after it inside
        # the comprehension are loop-carried into the next element.
        self.loops.append(_node_span(node))
        self.generic_visit(node)
        self.loops.pop()

    visit_SetComp = visit_ListComp  # type: ignore[assignment]
    visit_DictComp = visit_ListComp  # type: ignore[assignment]
    visit_GeneratorExp = visit_ListComp  # type: ignore[assignment]

    def _visit_type_params(self, node: ast.AST) -> None:
        # PEP-695 type parameter bounds and defaults lexically belong to
        # the enclosing scope; visit them before the new frame exists.
        # getattr throughout: the field does not exist before 3.12 ASTs.
        for type_param in getattr(node, "type_params", ()):
            bound = getattr(type_param, "bound", None)
            if bound is not None:
                self.visit(bound)
            default_value = getattr(type_param, "default_value", None)
            if default_value is not None:
                self.visit(default_value)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        # Decorators, bases, keywords, and type params evaluate in the
        # enclosing scope at definition time — same split as function defs.
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for keyword in node.keywords:
            self.visit(keyword)
        self._visit_type_params(node)
        frame = _Frame(self._frame())
        for stmt in node.body:
            _collect_frame(stmt, frame)
        _flush_pending_pops(frame, node)
        self.frames.append(frame)
        self.stack.append(node.name)
        for stmt in node.body:
            self.visit(stmt)
        self.stack.pop()
        self.frames.pop()

    def visit_Call(self, node: ast.Call) -> None:
        if self._is_spawn(node) and not self._spawn_is_scrubbed(node):
            self.violations.append((node.lineno, self._qualname()))
        self.generic_visit(node)

    def _spawn_is_scrubbed(self, node: ast.Call) -> bool:
        # Every env-setting keyword is inspected in order: a provably
        # unscrubbed source (``env=os.environ``, ``**{'env':
        # os.environ}``) anywhere fails the spawn -- it must not hide
        # behind an earlier scrubbed source. More than one PROVABLE
        # env source also fails closed (mirroring ``update``
        # recording): at runtime that is a duplicate-keyword
        # ``TypeError`` before any spawn, so the shape is blessed by
        # nobody. A ``**`` expansion that cannot be proven either way
        # is not counted as a source and neither blesses nor condemns
        # an explicit scrubbed ``env=`` (if it carried ``env`` too,
        # the call would raise before spawning; if it carries none,
        # ``env=`` governs); alone, it leaves ``scrubbed`` False and
        # the spawn fails. A positional env argument is never
        # credited -- ``env`` must arrive by keyword.
        frame = self._frame()
        loops = tuple(self.loops)
        scrubbed = False
        env_sources = 0
        for kw in node.keywords:
            state = _spawn_keyword_env_state(kw, frame, loops)
            if state == "unscrubbed":
                return False
            if state == "scrubbed":
                scrubbed = True
                env_sources += 1
        return scrubbed and env_sources <= 1

    def _is_spawn_attribute(self, func: ast.AST) -> bool:
        if not isinstance(func, ast.Attribute):
            return False
        if func.attr in _SPAWN_FUNCS:
            # subprocess.run(...) / _proc_runtime.run(...)
            if _is_module_alias(func.value, self.module_aliases):
                return True
        # deps.subprocess_run(...) / self.runner(...)
        return func.attr in _RUNNER_ATTRS

    def _is_spawn(self, node: ast.Call) -> bool:
        func = node.func
        # getattr(subprocess, 'run')(...) -- a dynamically read spawn
        # function is inspected exactly like the direct attribute form.
        if _is_maybe_spawn_getattr(func, self.module_aliases):
            return True
        # [subprocess.run][0](...) -- spawn selected out of a collection.
        if _is_spawn_func_composite(func, self.module_aliases):
            return True
        if self._is_spawn_attribute(func):
            return True
        if isinstance(func, ast.Name):
            return func.id in self.func_aliases or func.id in _RUNNER_NAMES
            # runner(...) bound via BoolOp / alias above lands in func_aliases.
        return False


def _star_spawn_imports(tree: ast.AST) -> list[tuple[int, str]]:
    """``from subprocess/os/asyncio import *`` sites (fail closed).

    A star import binds unknown names, so a later bare ``run(...)`` /
    ``system(...)`` call cannot be attributed to a spawn function; the
    import itself is the violation, whatever follows it.
    """
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module in {"subprocess", "os", "asyncio"}
            and any(alias.name == "*" for alias in node.names)
        ):
            out.append((node.lineno, f"star_import:{node.module}"))
    return out


def _find_unscrubbed(tree: ast.AST) -> list[tuple[int, str]]:
    module_aliases, func_aliases = _subprocess_aliases(tree)
    visitor = _SpawnVisitor(module_aliases, func_aliases)
    visitor.visit(tree)
    return [*_star_spawn_imports(tree), *visitor.violations]


def _unparseable_violation(path: Path, exc: BaseException) -> list[str]:
    """Fail-closed report for a file the guard cannot parse/read."""
    rel = path.relative_to(REPO_ROOT).as_posix()
    lineno = getattr(exc, "lineno", None) or 1
    return [f"{rel}:{lineno} (unparseable)"]


def _parse_module_tree(path: Path) -> tuple[ast.Module | None, list[str]]:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path)), []
    except (OSError, SyntaxError, ValueError) as exc:
        return None, _unparseable_violation(path, exc)


def _unscrubbed_violations(tree: ast.AST, rel: str) -> list[str]:
    out: list[str] = []
    for lineno, qualname in _find_unscrubbed(tree):
        if (rel, qualname) in ALLOWLIST:
            continue
        out.append(f"{rel}:{lineno} ({qualname})")
    return out


def _collect_violations(path: Path) -> list[str]:
    tree, failure = _parse_module_tree(path)
    if tree is None:
        return failure
    return _unscrubbed_violations(tree, path.relative_to(REPO_ROOT).as_posix())


def _value_spreads_environ(value: ast.AST) -> bool:
    if isinstance(value, ast.Attribute):
        return value.attr == "environ"
    return isinstance(value, ast.Name) and value.id == "os.environ"


def _dict_spreads_environ(node: ast.Dict) -> bool:
    for key, value in zip(node.keys, node.values, strict=True):
        if key is None and _value_spreads_environ(value):
            return True
    return False


def _dict_construction_violation(
    node: ast.AST, rel: str
) -> str | None:
    if not isinstance(node, ast.Dict):
        return None
    if not any(key is None for key in node.keys):
        return None
    # Determine whether the dict spreads os.environ.
    if not _dict_spreads_environ(node):
        return None
    if _is_env_guard_expr(node):
        return None
    return f"{rel}:{node.lineno} (dict merge over os.environ)"


def _env_dict_violations(tree: ast.AST, rel: str) -> list[str]:
    out: list[str] = []
    for node in ast.walk(tree):
        violation = _dict_construction_violation(node, rel)
        if violation is not None:
            out.append(violation)
    return out


def _collect_module_violations(path: Path) -> list[str]:
    """Every spawn and env-construction violation in one parsed module."""
    tree, failure = _parse_module_tree(path)
    if tree is None:
        return failure
    rel = path.relative_to(REPO_ROOT).as_posix()
    return [*_unscrubbed_violations(tree, rel), *_env_dict_violations(tree, rel)]


def test_all_production_subprocess_calls_scrub_child_env() -> None:
    violations: list[str] = []
    for path in _production_modules():
        violations.extend(_collect_module_violations(path))
    assert not violations, (
        "production subprocess spawns without build_child_env env:\n"
        + "\n".join(sorted(violations))
    )


#: Modules permitted to spawn processes directly. Everything else must
#: route through the bounded runner, whose scrubbed env, caps, and tree
#: termination a direct spawn bypasses -- env scrubbing on a direct
#: ``subprocess.run`` is necessary but not sufficient.
SPAWN_ALLOWLIST_FILES = frozenset({"amussis/base/process_runner.py"})

_OS_SPAWN_NAMES = frozenset({"system", "popen", "posix_spawn", "posix_spawnp"})


def _is_direct_spawn_attr(module: str, attr: str) -> bool:
    """True when ``<module>.<attr>`` spawns a process directly."""
    if module == "subprocess":
        return attr in _SPAWN_FUNCS
    if module == "os":
        return (
            attr in _OS_SPAWN_NAMES
            or attr.startswith("spawn")
            or attr.startswith("exec")
        )
    if module == "asyncio":
        return attr.startswith("create_subprocess")
    return False


def _module_of_expr(
    expr: ast.AST, modules: dict[str, set[str]]
) -> str | None:
    """Canonical spawn module (*subprocess*/*os*/*asyncio*) behind *expr*."""
    if not isinstance(expr, ast.Name):
        return None
    for canonical, aliases in modules.items():
        if expr.id in aliases:
            return canonical
    return None


def _binds_direct_spawn(
    value: ast.AST,
    modules: dict[str, set[str]],
    func_aliases: set[str],
) -> bool:
    if isinstance(value, (ast.Starred, ast.Subscript)):
        return _binds_direct_spawn(value.value, modules, func_aliases)
    if isinstance(value, ast.BoolOp):
        return any(
            _binds_direct_spawn(item, modules, func_aliases)
            for item in value.values
        )
    if isinstance(value, ast.IfExp):
        return _binds_direct_spawn(
            value.body, modules, func_aliases
        ) or _binds_direct_spawn(value.orelse, modules, func_aliases)
    if isinstance(value, (ast.Tuple, ast.List)):
        return any(
            _binds_direct_spawn(elt, modules, func_aliases)
            for elt in value.elts
        )
    if isinstance(value, ast.Dict):
        return any(
            _binds_direct_spawn(item, modules, func_aliases)
            for item in value.values
        )
    return _binds_direct_spawn_leaf(value, modules, func_aliases)


def _getattr_call_args(
    value: ast.AST,
) -> tuple[ast.expr, ast.expr] | None:
    if not isinstance(value, ast.Call):
        return None
    if not isinstance(value.func, ast.Name) or value.func.id != "getattr":
        return None
    if len(value.args) < 2:
        return None
    return value.args[0], value.args[1]


def _getattr_binds_direct_spawn(
    module_expr: ast.AST,
    attr_expr: ast.AST,
    modules: dict[str, set[str]],
) -> bool:
    owner = _module_of_expr(module_expr, modules)
    if owner is None:
        return False
    if isinstance(attr_expr, ast.Constant) and isinstance(attr_expr.value, str):
        return _is_direct_spawn_attr(owner, attr_expr.value)
    return True


def _binds_direct_spawn_leaf(
    value: ast.AST,
    modules: dict[str, set[str]],
    func_aliases: set[str],
) -> bool:
    if isinstance(value, ast.Attribute):
        owner = _module_of_expr(value.value, modules)
        return owner is not None and _is_direct_spawn_attr(owner, value.attr)
    if isinstance(value, ast.Name):
        return value.id in func_aliases
    getattr_args = _getattr_call_args(value)
    if getattr_args is not None:
        return _getattr_binds_direct_spawn(*getattr_args, modules)
    return False


def _record_module_import(
    node: ast.AST, modules: dict[str, set[str]]
) -> None:
    if not isinstance(node, ast.Import):
        return
    for alias in node.names:
        if alias.name in modules:
            modules[alias.name].add(alias.asname or alias.name)


def _record_module_importfrom(
    node: ast.AST,
    modules: dict[str, set[str]],
    func_aliases: set[str],
) -> None:
    if not isinstance(node, ast.ImportFrom):
        return
    module = node.module
    if module is None or module not in modules:
        return
    for alias in node.names:
        if _is_direct_spawn_attr(module, alias.name):
            func_aliases.add(alias.asname or alias.name)


def _record_module_assign(
    node: ast.Assign,
    modules: dict[str, set[str]],
    func_aliases: set[str],
) -> None:
    canonical = _module_of_expr(node.value, modules)
    if canonical is not None:
        for target in node.targets:
            if isinstance(target, ast.Name):
                modules[canonical].add(target.id)
        return
    if _binds_direct_spawn(node.value, modules, func_aliases):
        _add_target_aliases(node.targets, func_aliases)


def _record_module_annassign(
    node: ast.AnnAssign,
    modules: dict[str, set[str]],
    func_aliases: set[str],
) -> None:
    if node.value is None or not isinstance(node.target, ast.Name):
        return
    canonical = _module_of_expr(node.value, modules)
    if canonical is not None:
        modules[canonical].add(node.target.id)
        return
    if _binds_direct_spawn(node.value, modules, func_aliases):
        func_aliases.add(node.target.id)


def _collect_spawn_module_alias_pass(
    tree: ast.AST,
    modules: dict[str, set[str]],
    func_aliases: set[str],
) -> None:
    for node in ast.walk(tree):
        _record_module_import(node, modules)
        _record_module_importfrom(node, modules, func_aliases)
        if isinstance(node, ast.Assign):
            _record_module_assign(node, modules, func_aliases)
        elif isinstance(node, ast.AnnAssign):
            _record_module_annassign(node, modules, func_aliases)


def _spawn_module_aliases(
    tree: ast.AST,
) -> tuple[dict[str, set[str]], set[str]]:
    """(canonical module -> aliases, direct-spawn function aliases).

    Tracks ``import subprocess/os/asyncio [as x]``, from-imports of
    spawn functions, module-holding variables, and plain
    ``x = subprocess.run`` bindings. Injected-runner delegation
    (``runner = run_subprocess or run_bounded``) is deliberately not
    tracked: those callables are the bounded runner by default and
    are policed for env scrubbing by the guard above, not here.
    """
    modules: dict[str, set[str]] = {
        "subprocess": set(),
        "os": set(),
        "asyncio": set(),
    }
    func_aliases: set[str] = set()
    for _ in range(2):
        _collect_spawn_module_alias_pass(tree, modules, func_aliases)
    return modules, func_aliases


class _DirectSpawnVisitor(ast.NodeVisitor):
    """Flag direct spawn calls regardless of env (allowlist guard)."""

    def __init__(
        self, modules: dict[str, set[str]], func_aliases: set[str]
    ) -> None:
        self.modules = modules
        self.func_aliases = func_aliases
        self.violations: list[tuple[int, str]] = []
        self._stack: list[str] = []

    def _qualname(self) -> str:
        return ".".join(self._stack) or "<module>"

    def _scoped(self, node: ast.AST, name: str) -> None:
        self._stack.append(name)
        self.generic_visit(node)
        self._stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scoped(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._scoped(node, node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scoped(node, node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._scoped(node, "<lambda>")

    def visit_Call(self, node: ast.Call) -> None:
        if self._is_direct_spawn(node.func):
            self.violations.append((node.lineno, self._qualname()))
        self.generic_visit(node)

    def _is_direct_spawn(self, func: ast.AST) -> bool:
        if isinstance(func, ast.Starred):
            return self._is_direct_spawn(func.value)
        if isinstance(func, ast.BoolOp):
            return any(self._is_direct_spawn(item) for item in func.values)
        if isinstance(func, ast.IfExp):
            return self._is_direct_spawn(func.body) or self._is_direct_spawn(
                func.orelse
            )
        if isinstance(func, (ast.List, ast.Tuple)):
            return any(self._is_direct_spawn(elt) for elt in func.elts)
        if isinstance(func, ast.Dict):
            return any(self._is_direct_spawn(item) for item in func.values)
        if isinstance(func, ast.Subscript):
            return self._is_direct_spawn(func.value)
        if isinstance(func, ast.Attribute):
            owner = _module_of_expr(func.value, self.modules)
            return owner is not None and _is_direct_spawn_attr(owner, func.attr)
        if isinstance(func, ast.Name):
            return func.id in self.func_aliases
        if (
            isinstance(func, ast.Call)
            and isinstance(func.func, ast.Name)
            and func.func.id == "getattr"
            and len(func.args) >= 2
        ):
            owner = _module_of_expr(func.args[0], self.modules)
            if owner is None:
                return False
            attr = func.args[1]
            if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
                return _is_direct_spawn_attr(owner, attr.value)
            return True
        return False


def _find_direct_spawns(tree: ast.AST) -> list[tuple[int, str]]:
    modules, func_aliases = _spawn_module_aliases(tree)
    visitor = _DirectSpawnVisitor(modules, func_aliases)
    visitor.visit(tree)
    return [*_star_spawn_imports(tree), *visitor.violations]


def _collect_direct_spawn_violations(path: Path) -> list[str]:
    rel = path.relative_to(REPO_ROOT).as_posix()
    if rel in SPAWN_ALLOWLIST_FILES:
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, ValueError) as exc:
        return _unparseable_violation(path, exc)
    return [
        f"{rel}:{lineno} ({qualname})"
        for lineno, qualname in _find_direct_spawns(tree)
    ]


def test_no_direct_spawns_outside_bounded_runner() -> None:
    """Only the bounded runner module may spawn processes directly."""
    violations: list[str] = []
    for path in _production_modules():
        violations.extend(_collect_direct_spawn_violations(path))
    assert not violations, (
        "direct spawns outside the bounded runner (use run_bounded):\n"
        + "\n".join(sorted(violations))
    )
    assert _collect_direct_spawn_violations(
        REPO_ROOT / "amussis/base/process_runner.py"
    ) == []


def test_spawn_allowlist_guard_fails_on_scrubbed_direct_spawn(
    tmp_path: Path,
) -> None:
    """A scrubbed-env direct spawn still fails outside the runner module."""
    probe = tmp_path / "probe_spawn.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "import subprocess as sp\n"
        "from subprocess import run as direct_run\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def boom():\n"
        "    subprocess.run(['tool'], env=build_child_env())\n"
        "\n"
        "def via_alias():\n"
        "    runner = subprocess.run\n"
        "    runner(['tool'], env=build_child_env())\n"
        "\n"
        "def via_from_import():\n"
        "    direct_run(['tool'], env=build_child_env())\n"
        "\n"
        "def via_getattr():\n"
        "    getattr(subprocess, 'run')(['tool'], env=build_child_env())\n"
        "\n"
        "def via_getattr_alias():\n"
        "    runner = getattr(sp, 'Popen')\n"
        "    runner(['tool'], env=build_child_env())\n"
        "\n"
        "def via_boolop_or():\n"
        "    runner = subprocess.run or subprocess.Popen\n"
        "    runner(['tool'], env=build_child_env())\n"
        "\n"
        "def via_ternary(c):\n"
        "    runner = subprocess.run if c else subprocess.Popen\n"
        "    runner(['tool'], env=build_child_env())\n"
        "\n"
        "def via_tuple():\n"
        "    first, _second = subprocess.run, subprocess.Popen\n"
        "    first(['tool'], env=build_child_env())\n"
        "\n"
        "def via_os():\n"
        "    os.system('tool')\n"
        "\n"
        "def via_posix_spawn():\n"
        "    os.posix_spawn('/bin/true', ['true'], {})\n"
        "\n"
        "def via_posix_spawnp():\n"
        "    os.posix_spawnp('true', ['true'], {})\n"
        "\n"
        "def via_bounded():\n"
        "    from amussis.base.process_runner import run_bounded\n"
        "    return run_bounded(['tool'])\n",
        encoding="utf-8",
    )
    qualnames = {
        qualname
        for _, qualname in _find_direct_spawns(
            ast.parse(probe.read_text(encoding="utf-8"))
        )
    }
    assert {
        "boom",
        "via_alias",
        "via_from_import",
        "via_getattr",
        "via_getattr_alias",
        "via_boolop_or",
        "via_ternary",
        "via_tuple",
        "via_os",
        "via_posix_spawn",
        "via_posix_spawnp",
    } <= qualnames
    assert "via_bounded" not in qualnames


def test_guard_covers_getoutput_family(tmp_path: Path) -> None:
    """``subprocess.getoutput``/``getstatusoutput`` spawn like ``run``."""
    probe = tmp_path / "probe_getoutput.py"
    probe.write_text(
        "import subprocess\n"
        "\n"
        "def via_getoutput():\n"
        "    return subprocess.getoutput('tool')\n"
        "\n"
        "def via_getstatusoutput():\n"
        "    return subprocess.getstatusoutput('tool')\n",
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    qualnames = {q for _, q in _find_unscrubbed(tree)}
    assert "via_getoutput" in qualnames
    assert "via_getstatusoutput" in qualnames
    direct = {q for _, q in _find_direct_spawns(tree)}
    assert "via_getoutput" in direct
    assert "via_getstatusoutput" in direct


def test_guard_fails_closed_on_star_imports(tmp_path: Path) -> None:
    """A spawn-module star import is itself a violation in both guards."""
    probe = tmp_path / "probe_star.py"
    probe.write_text(
        "from subprocess import *\n"
        "from os import *\n"
        "\n"
        "def boom():\n"
        "    run(['tool'])\n",
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    unscrubbed = {q for _, q in _find_unscrubbed(tree)}
    assert "star_import:subprocess" in unscrubbed
    direct = {q for _, q in _find_direct_spawns(tree)}
    assert "star_import:subprocess" in direct
    assert "star_import:os" in direct


def test_guard_fails_closed_on_unparseable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unparseable production file is reported, never silently clean."""
    monkeypatch.setattr(
        sys.modules[__name__], "REPO_ROOT", tmp_path, raising=False
    )
    probe = tmp_path / "probe_broken.py"
    probe.write_text("def broken(:\n    subprocess.run([\n", encoding="utf-8")
    violations = _collect_violations(probe)
    assert violations and "unparseable" in violations[0]
    direct = _collect_direct_spawn_violations(probe)
    assert direct and "unparseable" in direct[0]


def test_guard_covers_computed_subscript_callables(tmp_path: Path) -> None:
    """Spawn selected out of a literal collection is still a spawn."""
    probe = tmp_path / "probe_subscript.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "\n"
        "def via_list_index():\n"
        "    return [subprocess.run][0](['tool'])\n"
        "\n"
        "def via_dict_index():\n"
        "    return {'r': subprocess.run}['r'](['tool'])\n"
        "\n"
        "def via_bound_subscript():\n"
        "    spawn = [subprocess.Popen][0]\n"
        "    return spawn(['tool'])\n"
        "\n"
        "def via_os_subscript():\n"
        "    spawn = [os.system][0]\n"
        "    return spawn('tool')\n"
        "\n"
        "def via_nested_subscript():\n"
        "    return [[subprocess.run]][0][0](['tool'])\n"
        "\n"
        "def via_ternary_container(c):\n"
        "    return [subprocess.run if c else subprocess.Popen][0](['tool'])\n"
        "\n"
        "def via_boolop_container(c):\n"
        "    return [subprocess.run or subprocess.Popen][0](['tool'])\n"
        "\n"
        "def via_starred_container():\n"
        "    return [*[subprocess.run]][0](['tool'])\n"
        "\n"
        "def via_bound_nested():\n"
        "    spawn = [[subprocess.run]][0][0]\n"
        "    return spawn(['tool'])\n"
        "\n"
        "def via_os_nested():\n"
        "    return [[os.system]][0][0]('tool')\n"
        "\n"
        "def via_os_ternary(c):\n"
        "    return [os.system if c else os.popen][0]('tool')\n"
        "\n"
        "def via_os_starred():\n"
        "    return [*[os.system]][0]('tool')\n",
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    qualnames = {q for _, q in _find_unscrubbed(tree)}
    assert "via_list_index" in qualnames
    assert "via_dict_index" in qualnames
    assert "via_bound_subscript" in qualnames
    assert "via_nested_subscript" in qualnames
    assert "via_ternary_container" in qualnames
    assert "via_boolop_container" in qualnames
    assert "via_starred_container" in qualnames
    assert "via_bound_nested" in qualnames
    direct = {q for _, q in _find_direct_spawns(tree)}
    assert "via_os_subscript" in direct
    assert "via_list_index" in direct
    assert "via_os_nested" in direct
    assert "via_os_ternary" in direct
    assert "via_os_starred" in direct
    assert "via_bound_nested" in direct


def test_guard_fails_on_synthetic_violation(tmp_path: Path) -> None:
    """Negative self-probe: the visitor bites on an unscrubbed spawn."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "\n"
        "def boom():\n"
        "    subprocess.run(['tool'], env={**os.environ, 'X': 'y'})\n"
        "\n"
        "def bare():\n"
        "    subprocess.run(['tool'])\n"
        "\n"
        "def ternary_spawn(c):\n"
        "    runner = subprocess.run if c else subprocess.Popen\n"
        "    runner(['tool'])\n"
        "\n"
        "def tuple_spawn():\n"
        "    first, _second = subprocess.run, subprocess.Popen\n"
        "    first(['tool'])\n",
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    violations = _find_unscrubbed(tree)
    assert violations, "guard visitor must FAIL on a synthetic violating snippet"
    qualnames = {q for _, q in violations}
    assert "boom" in qualnames
    assert "bare" in qualnames
    assert "ternary_spawn" in qualnames
    assert "tuple_spawn" in qualnames


def test_guard_fails_on_alias_runner_and_kwargs_spawns(tmp_path: Path) -> None:
    """Injected runners and ``**kwargs`` carry no exemption."""
    probe = tmp_path / "probe2.py"
    probe.write_text(
        "import subprocess\n"
        "\n"
        "def alias_spawn(run_subprocess=None):\n"
        "    runner = run_subprocess or subprocess.run\n"
        "    runner(['tool'])\n"
        "\n"
        "def injected(deps):\n"
        "    deps.subprocess_run(['tool'])\n"
        "\n"
        "def kwargs_spawn():\n"
        "    popen_kwargs = {'start_new_session': True}\n"
        "    subprocess.Popen(['tool'], **popen_kwargs)\n",
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    qualnames = {q for _, q in _find_unscrubbed(tree)}
    assert "alias_spawn" in qualnames
    assert "injected" in qualnames
    assert "kwargs_spawn" in qualnames


def test_guard_passes_on_scrubbed_spawn_forms(tmp_path: Path) -> None:
    """Scrubbed **options / kwargs["env"] forms pass; unscrubbed ones fail."""
    ok = tmp_path / "ok2.py"
    ok.write_text(
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def via_options(run_subprocess=None):\n"
        "    runner = run_subprocess or subprocess.run\n"
        "    options = {'env': build_child_env(), 'timeout': 5}\n"
        "    runner(['tool'], **options)\n"
        "\n"
        "def via_kwargs(env_overlay=None):\n"
        "    def run(args, **kwargs):\n"
        "        kwargs['env'] = build_child_env(env_overlay)\n"
        "        return subprocess.run(args, **kwargs)\n"
        "    return run\n",
        encoding="utf-8",
    )
    assert _find_unscrubbed(ast.parse(ok.read_text(encoding="utf-8"))) == []
    bad = tmp_path / "bad2.py"
    bad.write_text(
        "import subprocess\n"
        "\n"
        "def via_options(run_subprocess=None):\n"
        "    runner = run_subprocess or subprocess.run\n"
        "    options = {'timeout': 5}\n"
        "    runner(['tool'], **options)\n",
        encoding="utf-8",
    )
    assert _find_unscrubbed(ast.parse(bad.read_text(encoding="utf-8")))


def test_guard_fails_on_buried_constructor_forms(tmp_path: Path) -> None:
    """A constructor buried in a larger env expression must not bless it."""
    probe = tmp_path / "probe3.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def merge_over():\n"
        "    subprocess.run(['t'], env={**build_child_env(), **os.environ})\n"
        "\n"
        "def one_sided(c):\n"
        "    subprocess.run(['t'], env=build_child_env() if c else os.environ)\n"
        "\n"
        "def star_wrong_env():\n"
        "    subprocess.run(['t'], **{'env': os.environ, 'o': build_child_env()})\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "merge_over" in qualnames
    assert "one_sided" in qualnames
    assert "star_wrong_env" in qualnames


def test_guard_frames_do_not_cross_contaminate(tmp_path: Path) -> None:
    """A scrubbed options/kwargs write in one function blesses nothing else."""
    probe = tmp_path / "probe4.py"
    probe.write_text(
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def good():\n"
        "    options = {'env': build_child_env()}\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def bad_options():\n"
        "    options = {'timeout': 5}\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def setter(**kw):\n"
        "    kw['env'] = build_child_env()\n"
        "\n"
        "def bad_kwargs():\n"
        "    subprocess.run(['t'], **{})\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "bad_options" in qualnames
    assert "bad_kwargs" in qualnames
    assert "good" not in qualnames


def test_guard_uses_final_kwargs_env_write(tmp_path: Path) -> None:
    """A later ``kwargs["env"]`` overwrite replaces an earlier scrubbed
    write: the guard must judge the final effective value, not any
    intermediate one. A final scrubbed write still passes."""
    probe = tmp_path / "final_kwargs.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def overwritten_kwargs():\n"
        "    kwargs = {}\n"
        "    kwargs['env'] = build_child_env()\n"
        "    kwargs['env'] = os.environ\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def overwritten_options():\n"
        "    options = {'env': build_child_env()}\n"
        "    options['env'] = os.environ\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def rebound_options():\n"
        "    options = {'env': build_child_env()}\n"
        "    options = {'env': os.environ}\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def overwritten_by_update():\n"
        "    kwargs = {}\n"
        "    kwargs['env'] = build_child_env()\n"
        "    kwargs.update(env=os.environ)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def final_scrubbed():\n"
        "    kwargs = {}\n"
        "    kwargs['env'] = os.environ\n"
        "    kwargs['env'] = build_child_env()\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def final_update_scrubbed():\n"
        "    kwargs = {'env': os.environ}\n"
        "    kwargs.update({'env': build_child_env()})\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "overwritten_kwargs" in qualnames
    assert "overwritten_options" in qualnames
    assert "rebound_options" in qualnames
    assert "overwritten_by_update" in qualnames
    assert "final_scrubbed" not in qualnames
    assert "final_update_scrubbed" not in qualnames


def test_guard_treats_conditional_and_mutation_writes_conservatively(
    tmp_path: Path,
) -> None:
    """Conditional writes run on some paths only, and env-removing
    mutations (``del``/``pop``/``|=``/``clear``) overwrite like writes:
    neither may hide behind (or rescue) the definite value."""
    probe = tmp_path / "conditional_mutation.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def conditional_scrubbed(c):\n"
        "    kwargs = {'env': os.environ}\n"
        "    if c:\n"
        "        kwargs['env'] = build_child_env()\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def conditional_unscrubbed(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    if c:\n"
        "        kwargs['env'] = os.environ\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def deleted_env():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    del kwargs['env']\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def augassign_overwrite():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs |= {'env': os.environ}\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def popped_env():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.pop('env', None)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def conditional_scrubbed_after_scrubbed(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    if c:\n"
        "        kwargs['env'] = build_child_env()\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def augassign_other_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs |= {'timeout': 5}\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def pop_other_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.pop('timeout', None)\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "conditional_scrubbed" in qualnames
    assert "conditional_unscrubbed" in qualnames
    assert "deleted_env" in qualnames
    assert "augassign_overwrite" in qualnames
    assert "popped_env" in qualnames
    assert "conditional_scrubbed_after_scrubbed" not in qualnames
    assert "augassign_other_key" not in qualnames
    assert "pop_other_key" not in qualnames


def test_guard_inspects_getattr_subprocess_spawns(tmp_path: Path) -> None:
    """``getattr(subprocess, 'run')`` is a spawn site like ``subprocess.run``:
    direct calls and runner bindings through it need a scrubbed env."""
    probe = tmp_path / "getattr_spawn.py"
    probe.write_text(
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def direct_unscrubbed():\n"
        "    getattr(subprocess, 'run')(['t'])\n"
        "\n"
        "def direct_scrubbed():\n"
        "    getattr(subprocess, 'run')(['t'], env=build_child_env())\n"
        "\n"
        "def assigned_runner():\n"
        "    runner = getattr(subprocess, 'run')\n"
        "    runner(['t'])\n"
        "\n"
        "def assigned_scrubbed():\n"
        "    runner = getattr(subprocess, 'run')\n"
        "    runner(['t'], env=build_child_env())\n"
        "\n"
        "def dynamic_unscrubbed(name):\n"
        "    getattr(subprocess, name)(['t'])\n"
        "\n"
        "def dynamic_scrubbed(name):\n"
        "    getattr(subprocess, name)(['t'], env=build_child_env())\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "direct_unscrubbed" in qualnames
    assert "assigned_runner" in qualnames
    assert "dynamic_unscrubbed" in qualnames
    assert "direct_scrubbed" not in qualnames
    assert "assigned_scrubbed" not in qualnames
    assert "dynamic_scrubbed" not in qualnames


def test_guard_passes_on_scrubbed_snippet(tmp_path: Path) -> None:
    probe = tmp_path / "ok.py"
    probe.write_text(
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def fine():\n"
        "    subprocess.run(['tool'], env=build_child_env())\n"
        "    subprocess.run(['tool'], env=build_child_env({'X': 'y'}))\n",
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    assert _find_unscrubbed(tree) == []


def test_guard_treats_short_circuit_overwrites_as_conditional(tmp_path: Path) -> None:
    """``c and kwargs.update(env=build_child_env())`` runs only when
    ``c`` holds: recorded as a definite overwrite it would bless the
    fall-through path where the earlier unscrubbed env survives. The
    same applies to an ``IfExp``-guarded update and (inverted) to a
    short-circuited unscrubbed update behind a scrubbed definite. A
    short-circuited scrubbed update behind a scrubbed definite is
    still fine on every path."""
    probe = tmp_path / "short_circuit.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def boolop_scrubbed_after_unscrubbed(c):\n"
        "    kwargs = {'env': os.environ}\n"
        "    c and kwargs.update(env=build_child_env())\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def ifexp_scrubbed_after_unscrubbed(c):\n"
        "    kwargs = {'env': os.environ}\n"
        "    kwargs.update(env=build_child_env()) if c else None\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def boolop_unscrubbed_after_scrubbed(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    c and kwargs.update(env=os.environ)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def boolop_scrubbed_after_scrubbed(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    c and kwargs.update(env=build_child_env())\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def nested_boolop_in_if(c, d):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    if c:\n"
        "        d and kwargs.update(env=os.environ)\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "boolop_scrubbed_after_unscrubbed" in qualnames
    assert "ifexp_scrubbed_after_unscrubbed" in qualnames
    assert "boolop_unscrubbed_after_scrubbed" in qualnames
    assert "boolop_scrubbed_after_scrubbed" not in qualnames
    assert "nested_boolop_in_if" in qualnames


def test_guard_env_dict_mutations_do_not_hide_behind_the_binding(
    tmp_path: Path,
) -> None:
    """Mutating the env dict itself after ``child = build_child_env()``
    (``child.update(evil)``, ``child['env'] = ...``) accumulates into
    the mapping passed as ``env=child``: a definite or conditional
    unproven mutation must fail the spawn even though the binding is
    scrubbed. Reinserting the anchor key itself -- any casing, via
    subscript, ``|=``, ``update`` (dict or keyword form), a non-literal
    subscript key, or a spawn-literal entry -- fails the same way. An
    update that provably never touches ``env`` is fine."""
    probe = tmp_path / "env_dict_mutation.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def conditional_update_evil(c, evil):\n"
        "    child = build_child_env()\n"
        "    c and child.update(evil)\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def definite_update_evil(evil):\n"
        "    child = build_child_env()\n"
        "    child.update(evil)\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def subscript_env_write():\n"
        "    child = build_child_env()\n"
        "    child['env'] = os.environ\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def update_other_key():\n"
        "    child = build_child_env()\n"
        "    child.update({'X': '1'})\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def subscript_scrub_key():\n"
        "    child = build_child_env()\n"
        "    child['AMUSSIS_REVIEW_ANCHOR_KEY'] = 'x'\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def subscript_scrub_key_lower():\n"
        "    child = build_child_env()\n"
        "    child['amussis_review_anchor_key'] = 'x'\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def augassign_scrub_key():\n"
        "    child = build_child_env()\n"
        "    child |= {'AMUSSIS_REVIEW_ANCHOR_KEY': 'x'}\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def update_scrub_key():\n"
        "    child = build_child_env()\n"
        "    child.update({'AMUSSIS_REVIEW_ANCHOR_KEY': 'x'})\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def update_scrub_key_kwarg():\n"
        "    child = build_child_env()\n"
        "    child.update(AMUSSIS_REVIEW_ANCHOR_KEY='x')\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def subscript_var_key(key):\n"
        "    child = build_child_env()\n"
        "    child[key] = 'v'\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def spawn_literal_scrub_key():\n"
        "    subprocess.run(['t'], **{'env': build_child_env(), 'AMUSSIS_REVIEW_ANCHOR_KEY': 'x'})\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "conditional_update_evil" in qualnames
    assert "definite_update_evil" in qualnames
    assert "subscript_env_write" in qualnames
    assert "update_other_key" not in qualnames
    assert "subscript_scrub_key" in qualnames
    assert "subscript_scrub_key_lower" in qualnames
    assert "augassign_scrub_key" in qualnames
    assert "update_scrub_key" in qualnames
    assert "update_scrub_key_kwarg" in qualnames
    assert "subscript_var_key" in qualnames
    assert "spawn_literal_scrub_key" in qualnames


def test_guard_inspects_every_update_and_spawn_star_source(
    tmp_path: Path,
) -> None:
    """``update(env=os.environ, **{'timeout': 5})`` and
    ``update({'env': os.environ}, **{'timeout': 5})`` record the
    unscrubbed env the benign ``**`` used to hide, and a second
    ``**{'env': ...}`` behind a benign first is inspected too -- at
    ``update`` sites and at the spawn call itself. Scrubbed sources
    in the same positions still pass."""
    probe = tmp_path / "star_sources.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def kw_then_benign_star():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.update(env=os.environ, **{'timeout': 5})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def arg_then_benign_star():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.update({'env': os.environ}, **{'timeout': 5})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def second_star_env():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.update(**{'timeout': 5}, **{'env': os.environ})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def spawn_second_star_env():\n"
        "    subprocess.run(['t'], **{'env': build_child_env()}, **{'env': os.environ})\n"
        "\n"
        "def kw_scrubbed_benign_star():\n"
        "    kwargs = {'env': os.environ}\n"
        "    kwargs.update(env=build_child_env(), **{'timeout': 5})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def second_star_scrubbed():\n"
        "    kwargs = {'env': os.environ}\n"
        "    kwargs.update(**{'timeout': 5}, **{'env': build_child_env()})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def dup_kw_star_scrubbed():\n"
        "    subprocess.run(['t'], env=build_child_env(), **{'env': build_child_env()})\n"
        "\n"
        "def dup_star_star_scrubbed():\n"
        "    subprocess.run(['t'], **{'env': build_child_env()}, **{'env': build_child_env()})\n"
        "\n"
        "def env_plus_unknown_star(kw):\n"
        "    subprocess.run(['t'], env=build_child_env(), **kw)\n"
        "\n"
        "def positional_plus_kw_scrubbed():\n"
        "    kwargs = {'env': os.environ}\n"
        "    kwargs.update({'env': os.environ}, env=build_child_env())\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def positional_plus_star_scrubbed():\n"
        "    kwargs = {'env': os.environ}\n"
        "    kwargs.update({'env': build_child_env()}, **{'env': build_child_env()})\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "kw_then_benign_star" in qualnames
    assert "arg_then_benign_star" in qualnames
    assert "second_star_env" in qualnames
    assert "spawn_second_star_env" in qualnames
    assert "kw_scrubbed_benign_star" not in qualnames
    assert "second_star_scrubbed" not in qualnames
    assert "dup_kw_star_scrubbed" in qualnames
    assert "dup_star_star_scrubbed" in qualnames
    assert "env_plus_unknown_star" not in qualnames
    assert "positional_plus_kw_scrubbed" not in qualnames
    assert "positional_plus_star_scrubbed" in qualnames


def test_guard_dict_unpack_after_literal_env_overrides_it(tmp_path: Path) -> None:
    """``{'env': build_child_env(), **evil}`` carries ``evil``'s env
    at runtime (last unpack wins): the literal must not bless the
    dict in ``|=``, ``update`` (mapping and ``**`` forms), or a direct
    spawn literal. An unpack BEFORE the literal, or a nested literal
    unpack that provably sets no ``env``, leaves the scrubbed literal
    in effect and passes."""
    probe = tmp_path / "unpack_after_env.py"
    probe.write_text(
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def augassign_unpack(evil):\n"
        "    kwargs = {'timeout': 5}\n"
        "    kwargs |= {'env': build_child_env(), **evil}\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def update_unpack(evil):\n"
        "    kwargs = {}\n"
        "    kwargs.update({'env': build_child_env(), **evil})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def update_star_unpack(evil):\n"
        "    kwargs = {}\n"
        "    kwargs.update(**{'env': build_child_env(), **evil})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def direct_unpack(evil):\n"
        "    subprocess.run(['t'], **{'env': build_child_env(), **evil})\n"
        "\n"
        "def unpack_before_literal(evil):\n"
        "    subprocess.run(['t'], **{**evil, 'env': build_child_env()})\n"
        "\n"
        "def benign_unpack_after():\n"
        "    kwargs = {}\n"
        "    kwargs.update({'env': build_child_env(), **{'timeout': 5}})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def augassign_unpack_before(evil):\n"
        "    kwargs = {'timeout': 5}\n"
        "    kwargs |= {**evil, 'env': build_child_env()}\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "augassign_unpack" in qualnames
    assert "update_unpack" in qualnames
    assert "update_star_unpack" in qualnames
    assert "direct_unpack" in qualnames
    assert "unpack_before_literal" not in qualnames
    assert "benign_unpack_after" not in qualnames
    assert "augassign_unpack_before" not in qualnames


def test_guard_loop_carried_overwrite_after_spawn_taints_next_iteration(
    tmp_path: Path,
) -> None:
    """A conditional overwrite AFTER the spawn inside the same loop
    body runs before the next iteration's spawn: judging only writes
    before the spawn blesses iteration two. Rewriting a scrubbed env
    after the spawn, or overwriting after the loop has exited, is
    scrubbed on every iteration and passes."""
    probe = tmp_path / "loop_carried.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def while_after_spawn_unscrubbed(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    while c:\n"
        "        subprocess.run(['t'], **kwargs)\n"
        "        kwargs['env'] = os.environ\n"
        "\n"
        "def for_after_spawn_rebinding(c):\n"
        "    options = {'env': build_child_env()}\n"
        "    for _ in range(3):\n"
        "        subprocess.run(['t'], **options)\n"
        "        options = {'env': os.environ}\n"
        "\n"
        "def after_spawn_scrubbed_rewrite(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    while c:\n"
        "        subprocess.run(['t'], **kwargs)\n"
        "        kwargs['env'] = build_child_env()\n"
        "\n"
        "def overwrite_after_loop(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    while c:\n"
        "        subprocess.run(['t'], **kwargs)\n"
        "    kwargs['env'] = os.environ\n"
        "\n"
        "def nested_outer_loop_write(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    for _ in range(3):\n"
        "        for _ in range(2):\n"
        "            subprocess.run(['t'], **kwargs)\n"
        "        kwargs['env'] = os.environ\n"
        "\n"
        "def evil_then_scrubbed_reset(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    while c:\n"
        "        subprocess.run(['t'], **kwargs)\n"
        "        kwargs['env'] = os.environ\n"
        "        kwargs['env'] = build_child_env()\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "while_after_spawn_unscrubbed" in qualnames
    assert "for_after_spawn_rebinding" in qualnames
    assert "after_spawn_scrubbed_rewrite" not in qualnames
    assert "overwrite_after_loop" not in qualnames
    assert "nested_outer_loop_write" in qualnames
    assert "evil_then_scrubbed_reset" in qualnames


def test_guard_pop_variants_fail_closed(tmp_path: Path) -> None:
    """``pop`` with a non-literal key (``key = 'env'; kwargs.pop(key)``,
    a parameter) and ``popitem()`` may each strip the scrubbed env:
    both fail closed. A variable provably bound to a non-``env``
    literal still passes."""
    probe = tmp_path / "pop_variants.py"
    probe.write_text(
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def pop_var_env_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    key = 'env'\n"
        "    kwargs.pop(key)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def pop_param_key(key):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.pop(key)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def popitem_env():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.popitem()\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def pop_var_other_key():\n"
        "    kwargs = {'env': build_child_env(), 'timeout': 5}\n"
        "    key = 'timeout'\n"
        "    kwargs.pop(key)\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "pop_var_env_key" in qualnames
    assert "pop_param_key" in qualnames
    assert "popitem_env" in qualnames
    assert "pop_var_other_key" not in qualnames


def test_guard_recognizes_annassign_module_aliases(tmp_path: Path) -> None:
    """``mod: Any = subprocess`` binds a module alias exactly like
    ``mod = subprocess``: spawns through it are inspected (scrubbed
    ones pass, bare ones fail), at module level and inside a
    function."""
    probe = tmp_path / "annassign_alias.py"
    probe.write_text(
        "import subprocess\n"
        "from typing import Any\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "mod: Any = subprocess\n"
        "\n"
        "def unscrubbed():\n"
        "    mod.run(['t'])\n"
        "\n"
        "def scrubbed():\n"
        "    mod.run(['t'], env=build_child_env())\n"
        "\n"
        "def inner_unscrubbed():\n"
        "    local_mod: Any = subprocess\n"
        "    local_mod.run(['t'])\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "unscrubbed" in qualnames
    assert "inner_unscrubbed" in qualnames
    assert "scrubbed" not in qualnames


def test_guard_rejects_nonliteral_dict_keys(tmp_path: Path) -> None:
    """A dict key that is not provably a harmless literal may be
    ``"env"`` at runtime (``'en' + 'v'``, a variable): after a
    scrubbed literal ``env`` it decides like an unproven unpack in
    a spawn literal, an ``update`` argument, and a ``|=`` merge. A
    provably harmless literal key -- or a later literal ``env``
    overriding the unproven key -- still passes."""
    probe = tmp_path / "nonliteral_keys.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def concat_key_after():\n"
        "    subprocess.run(['t'], **{'env': build_child_env(), 'en' + 'v': os.environ})\n"
        "\n"
        "def var_key_after(key):\n"
        "    subprocess.run(['t'], **{'env': build_child_env(), key: os.environ})\n"
        "\n"
        "def bound_env_key():\n"
        "    key = 'env'\n"
        "    subprocess.run(['t'], **{'env': build_child_env(), key: os.environ})\n"
        "\n"
        "def update_concat_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.update({'env': build_child_env(), 'en' + 'v': os.environ})\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def augassign_concat_key():\n"
        "    kwargs = {}\n"
        "    kwargs |= {'env': build_child_env(), 'en' + 'v': os.environ}\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def other_literal_key():\n"
        "    subprocess.run(['t'], **{'env': build_child_env(), 'timeout': 5})\n"
        "\n"
        "def bound_timeout_key():\n"
        "    key = 'timeout'\n"
        "    subprocess.run(['t'], **{'env': build_child_env(), key: 5})\n"
        "\n"
        "def concat_before_literal():\n"
        "    subprocess.run(['t'], **{'en' + 'v': os.environ, 'env': build_child_env()})\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "concat_key_after" in qualnames
    assert "var_key_after" in qualnames
    assert "bound_env_key" in qualnames
    assert "update_concat_key" in qualnames
    assert "augassign_concat_key" in qualnames
    assert "other_literal_key" not in qualnames
    assert "bound_timeout_key" not in qualnames
    assert "concat_before_literal" not in qualnames


def test_guard_alias_mutation_through_original_name_taints_spawn(
    tmp_path: Path,
) -> None:
    """``alias = options`` shares one dict: mutating it through the
    original name after the alias binding (subscript or ``update``,
    directly or through a dict entry capturing an env dict) taints
    a spawn through the alias. A clean alias, a scrubbed rewrite,
    and rebinding the original name (which leaves the captured
    dict untouched) still pass."""
    probe = tmp_path / "alias_mutation.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def alias_subscript_mutated():\n"
        "    options = {'env': build_child_env()}\n"
        "    alias = options\n"
        "    options['env'] = os.environ\n"
        "    subprocess.run(['t'], **alias)\n"
        "\n"
        "def alias_update_mutated():\n"
        "    options = {'env': build_child_env()}\n"
        "    alias = options\n"
        "    options.update(env=os.environ)\n"
        "    subprocess.run(['t'], **alias)\n"
        "\n"
        "def env_alias_update_mutated():\n"
        "    child = build_child_env()\n"
        "    alias = child\n"
        "    child.update({'AMUSSIS_REVIEW_ANCHOR_KEY': 'x'})\n"
        "    subprocess.run(['t'], env=alias)\n"
        "\n"
        "def dict_entry_child_mutated():\n"
        "    child = build_child_env()\n"
        "    options = {'env': child}\n"
        "    child.update({'AMUSSIS_REVIEW_ANCHOR_KEY': 'x'})\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def alias_mutated_spawn_original():\n"
        "    options = {'env': build_child_env()}\n"
        "    alias = options\n"
        "    alias['env'] = os.environ\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def env_alias_mutated_spawn_original():\n"
        "    child = build_child_env()\n"
        "    alias = child\n"
        "    alias.update({'AMUSSIS_REVIEW_ANCHOR_KEY': 'x'})\n"
        "    subprocess.run(['t'], env=child)\n"
        "\n"
        "def rebound_incarnation_mutated_via_old_alias():\n"
        "    options = {'env': build_child_env()}\n"
        "    alias = options\n"
        "    options = {'env': os.environ}\n"
        "    alias['env'] = build_child_env()\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def conditional_alias_mutated_spawn_original(c):\n"
        "    options = {'env': build_child_env()}\n"
        "    if c:\n"
        "        alias = options\n"
        "    alias['env'] = os.environ\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def deep_chain_alias_mutated_spawn_original():\n"
        "    options = {'env': build_child_env()}\n"
        "    a1 = options\n"
        "    a2 = a1\n"
        "    a3 = a2\n"
        "    a4 = a3\n"
        "    a5 = a4\n"
        "    a6 = a5\n"
        "    a7 = a6\n"
        "    a8 = a7\n"
        "    a8['env'] = os.environ\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def deep_chain_original_mutated_spawn_alias():\n"
        "    options = {'env': build_child_env()}\n"
        "    a1 = options\n"
        "    a2 = a1\n"
        "    a3 = a2\n"
        "    a4 = a3\n"
        "    a5 = a4\n"
        "    a6 = a5\n"
        "    a7 = a6\n"
        "    a8 = a7\n"
        "    options['env'] = os.environ\n"
        "    subprocess.run(['t'], **a8)\n"
        "\n"
        "def conditional_alias_scrubbed_rewrite(c):\n"
        "    options = {'env': os.environ}\n"
        "    if c:\n"
        "        alias = options\n"
        "    alias['env'] = build_child_env()\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def clean_alias():\n"
        "    options = {'env': build_child_env()}\n"
        "    alias = options\n"
        "    subprocess.run(['t'], **alias)\n"
        "\n"
        "def rebound_original_after_alias():\n"
        "    options = {'env': build_child_env()}\n"
        "    alias = options\n"
        "    options = {'env': os.environ}\n"
        "    subprocess.run(['t'], **alias)\n"
        "\n"
        "def alias_scrubbed_rewrite():\n"
        "    options = {'env': build_child_env()}\n"
        "    alias = options\n"
        "    options['env'] = build_child_env()\n"
        "    subprocess.run(['t'], **alias)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "alias_subscript_mutated" in qualnames
    assert "alias_update_mutated" in qualnames
    assert "env_alias_update_mutated" in qualnames
    assert "dict_entry_child_mutated" in qualnames
    assert "alias_mutated_spawn_original" in qualnames
    assert "env_alias_mutated_spawn_original" in qualnames
    assert "rebound_incarnation_mutated_via_old_alias" in qualnames
    assert "conditional_alias_mutated_spawn_original" in qualnames
    assert "deep_chain_alias_mutated_spawn_original" in qualnames
    assert "deep_chain_original_mutated_spawn_alias" in qualnames
    assert "clean_alias" not in qualnames
    assert "conditional_alias_scrubbed_rewrite" not in qualnames
    assert "rebound_original_after_alias" not in qualnames
    assert "alias_scrubbed_rewrite" not in qualnames


def test_guard_subscript_augassign_and_delete_unproven_key(
    tmp_path: Path,
) -> None:
    """``kwargs[key] |= ...``, ``del kwargs[key]``, and
    ``kwargs.__setitem__(key, ...)`` with a key that
    is not provably harmless (concatenated, variable, or the anchor
    key itself) record as unproven env writes, mirroring plain
    subscript assignment. A provably harmless literal key passes."""
    probe = tmp_path / "augsub_key.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def augsub_concat_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs['en' + 'v'] |= os.environ\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def augsub_var_key(key):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs[key] |= os.environ\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def augsub_scrub_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs['AMUSSIS_REVIEW_ANCHOR_KEY'] |= {'x': 1}\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def del_var_key(key):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    del kwargs[key]\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def augsub_timeout_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs['timeout'] |= 5\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def del_timeout_key():\n"
        "    kwargs = {'env': build_child_env(), 'timeout': 5}\n"
        "    del kwargs['timeout']\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def setitem_concat_key():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    kwargs.__setitem__('en' + 'v', os.environ)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def setitem_env_scrubbed():\n"
        "    kwargs = {'env': os.environ}\n"
        "    kwargs.__setitem__('env', build_child_env())\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "augsub_concat_key" in qualnames
    assert "augsub_var_key" in qualnames
    assert "augsub_scrub_key" in qualnames
    assert "del_var_key" in qualnames
    assert "augsub_timeout_key" not in qualnames
    assert "del_timeout_key" not in qualnames
    assert "setitem_concat_key" in qualnames
    assert "setitem_env_scrubbed" not in qualnames


def test_guard_pop_key_rebound_inside_enclosing_loop_fails_closed(
    tmp_path: Path,
) -> None:
    """``key = 'timeout'`` then in a loop body ``kwargs.pop(key)``
    followed by ``key = 'env'`` pops ``env`` on the second
    iteration: the key is resolved only after the frame is fully
    collected, and a conditional rebinding inside a loop enclosing
    the pop fails closed (even a rebinding to the same literal is
    disqualified -- an accepted conservative false positive: the
    guard does not track which value each iteration held). A pop
    before the loop, with the rebinding after it, is unaffected."""
    probe = tmp_path / "pop_loop_key.py"
    probe.write_text(
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def pop_loop_env_key(c):\n"
        "    kwargs = {'env': build_child_env(), 'timeout': 5}\n"
        "    key = 'timeout'\n"
        "    while c:\n"
        "        kwargs.pop(key, None)\n"
        "        key = 'env'\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def pop_loop_target_key():\n"
        "    kwargs = {'env': build_child_env(), 'timeout': 5}\n"
        "    key = 'timeout'\n"
        "    for key in ['timeout', 'env']:\n"
        "        kwargs.pop(key, None)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def pop_comp_loopvar_key(keys):\n"
        "    kwargs = {'env': build_child_env(), 'timeout': 5}\n"
        "    key = 'timeout'\n"
        "    [kwargs.pop(key, None) for key in keys]\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def pop_loop_same_literal_rebind(c):\n"
        "    kwargs = {'env': build_child_env(), 'timeout': 5}\n"
        "    key = 'timeout'\n"
        "    while c:\n"
        "        kwargs.pop(key, None)\n"
        "        key = 'timeout'\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def pop_then_loop_rebind(c):\n"
        "    kwargs = {'env': build_child_env(), 'timeout': 5}\n"
        "    key = 'timeout'\n"
        "    kwargs.pop(key, None)\n"
        "    while c:\n"
        "        key = 'env'\n"
        "    subprocess.run(['t'], **kwargs)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "pop_loop_env_key" in qualnames
    assert "pop_loop_target_key" in qualnames
    assert "pop_comp_loopvar_key" in qualnames
    assert "pop_loop_same_literal_rebind" in qualnames
    assert "pop_then_loop_rebind" not in qualnames


def test_guard_walrus_bindings_recorded_with_their_context(
    tmp_path: Path,
) -> None:
    """A walrus binding in a short-circuited or ternary operand
    (``c or (options := {...})``) records as conditional, like any
    other conditional overwrite; an unconditional walrus (including
    a first short-circuit operand, which always evaluates) records
    as the definite binding."""
    probe = tmp_path / "walrus_binding.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def boolop_walrus_evil(c):\n"
        "    options = {'env': build_child_env()}\n"
        "    c or (options := {'env': os.environ})\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def ifexp_walrus_evil(c):\n"
        "    options = {'env': build_child_env()}\n"
        "    (options := {'env': os.environ}) if c else None\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def definite_walrus_scrubbed():\n"
        "    options = {'env': os.environ}\n"
        "    (options := {'env': build_child_env()})\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def first_operand_walrus_scrubbed(c):\n"
        "    options = {'env': os.environ}\n"
        "    (options := {'env': build_child_env()}) or c\n"
        "    subprocess.run(['t'], **options)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "boolop_walrus_evil" in qualnames
    assert "ifexp_walrus_evil" in qualnames
    assert "definite_walrus_scrubbed" not in qualnames
    assert "first_operand_walrus_scrubbed" not in qualnames


def test_guard_comprehension_and_lambda_writes_are_conditional(
    tmp_path: Path,
) -> None:
    """A write inside a comprehension element or a lambda body may
    never run (empty iterable, never-called lambda): it records as
    conditional, so it can neither rescue an unscrubbed definite
    env nor hide behind a scrubbed one."""
    probe = tmp_path / "comp_lambda_writes.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def comp_rescue_scrubbed(c):\n"
        "    kwargs = {'env': os.environ}\n"
        "    [kwargs.update(env=build_child_env()) for _ in c]\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def lambda_rescue_scrubbed():\n"
        "    kwargs = {'env': os.environ}\n"
        "    run = lambda: kwargs.update(env=build_child_env())\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def comp_evil_after_scrubbed(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    [kwargs.update(env=os.environ) for _ in c]\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def lambda_evil_after_scrubbed():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    run = lambda: kwargs.update(env=os.environ)\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def comp_scrubbed_after_scrubbed(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    [kwargs.update(env=build_child_env()) for _ in c]\n"
        "    subprocess.run(['t'], **kwargs)\n"
        "\n"
        "def comp_spawn_then_evil_update(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    [(subprocess.run(['t'], **kwargs), kwargs.update(env=os.environ)) for _ in c]\n"
        "\n"
        "def comp_spawn_then_scrubbed_update(c):\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    [(subprocess.run(['t'], **kwargs), kwargs.update(env=build_child_env())) for _ in c]\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "comp_rescue_scrubbed" in qualnames
    assert "lambda_rescue_scrubbed" in qualnames
    assert "comp_evil_after_scrubbed" in qualnames
    assert "lambda_evil_after_scrubbed" in qualnames
    assert "comp_scrubbed_after_scrubbed" not in qualnames
    assert "comp_spawn_then_evil_update" in qualnames
    assert "comp_spawn_then_scrubbed_update" not in qualnames


def test_guard_while_test_writes_are_loop_carried(tmp_path: Path) -> None:
    """A write in a ``while`` test after the spawn in the same test
    (``while (run(**kwargs), kwargs.update(...), True)[2]:``) runs
    before the next iteration's spawn: loop spans cover the whole
    loop node, header included. A scrubbed rewrite there passes."""
    probe = tmp_path / "while_test_write.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def while_test_evil():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    while (subprocess.run(['t'], **kwargs), kwargs.update(env=os.environ), True)[2]:\n"
        "        pass\n"
        "\n"
        "def while_test_scrubbed_rewrite():\n"
        "    kwargs = {'env': build_child_env()}\n"
        "    while (subprocess.run(['t'], **kwargs), kwargs.update(env=build_child_env()), True)[2]:\n"
        "        pass\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "while_test_evil" in qualnames
    assert "while_test_scrubbed_rewrite" not in qualnames


def test_guard_type_param_exprs_visit_enclosing_scope(tmp_path: Path) -> None:
    """Type parameter bounds and defaults are enclosing-scope expressions.

    Bounds (``class C[T: <expr>]``, PEP 695) parse from 3.12 and defaults
    (``def f[T = <expr>]``, PEP 696) only from 3.13 — the two gates are
    pinned as separate probes because a mixed source is unparseable on
    3.12 for the wrong reason. Where a probe cannot parse, that is itself
    the relevant fact: production modules using the syntax cannot reach
    the guard on such a runtime. Where it parses, an evil env flags
    exactly once (no double-visiting) and a scrubbed one passes.
    """
    header = (
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
    )
    bound_source = header + (
        "\n"
        "def evil_bound():\n"
        "    class C[T: subprocess.run(['t'], env=os.environ)]: ...\n"
        "\n"
        "def scrubbed_bound():\n"
        "    class C[T: subprocess.run(['t'], env=build_child_env())]: ...\n"
    )
    default_source = header + (
        "\n"
        "def evil_default():\n"
        "    def f[T = subprocess.run(['t'], env=os.environ)](x: T) -> T: ...\n"
        "\n"
        "def scrubbed_default():\n"
        "    def f[T = subprocess.run(['t'], env=build_child_env())](x: T) -> T: ...\n"
    )
    try:
        bound_tree = ast.parse(bound_source)
    except SyntaxError:
        assert sys.version_info < (3, 12)
        return
    bound_names = [q for _, q in _find_unscrubbed(bound_tree)]
    assert "evil_bound" in bound_names
    assert bound_names.count("evil_bound") == 1  # visited once, not twice
    assert "scrubbed_bound" not in bound_names
    try:
        default_tree = ast.parse(default_source)
    except SyntaxError:
        assert sys.version_info < (3, 13)
        return
    default_names = [q for _, q in _find_unscrubbed(default_tree)]
    assert "evil_default" in default_names
    assert default_names.count("evil_default") == 1  # visited once
    assert "scrubbed_default" not in default_names


def test_guard_lambda_params_shadow_enclosing_bindings(tmp_path: Path) -> None:
    """A lambda parameter shadows the enclosing binding for spawn checks.

    Pinned at function scope deliberately: the module frame never collects
    bindings, so every ``**name`` spawn flags spuriously there and a
    module-scope pin would pass with or without param handling. Inside a
    function, ``lambda options: run(**options)`` must flag — the param's
    origin is whatever callers pass — while a closure over the enclosing
    scrubbed binding and an in-body scrubbed spawn pass.
    """
    probe = tmp_path / "lambda_param_shadow.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def param_shadow():\n"
        "    options = {'env': build_child_env()}\n"
        "    fn = lambda options: subprocess.run(['t'], **options)\n"
        "\n"
        "def nested_param_shadow():\n"
        "    options = {'env': build_child_env()}\n"
        "    fn = lambda options: (lambda: subprocess.run(['t'], **options))()\n"
        "\n"
        "def closure_scrubbed():\n"
        "    options = {'env': build_child_env()}\n"
        "    fn = lambda: subprocess.run(['t'], **options)\n"
        "\n"
        "def nested_closure_scrubbed():\n"
        "    options = {'env': build_child_env()}\n"
        "    fn = lambda: (lambda: subprocess.run(['t'], **options))()\n"
        "\n"
        "def scrubbed_in_body():\n"
        "    fn = lambda: subprocess.run(['t'], env=build_child_env())\n"
        "\n"
        "def evil_in_body():\n"
        "    fn = lambda: subprocess.run(['t'], env=os.environ)\n"
        "\n"
        "def default_reads_enclosing():\n"
        "    options = {'env': build_child_env()}\n"
        "    fn = lambda options, _=subprocess.run(['t'], **options): None\n"
        "\n"
        "def evil_default_reads_enclosing():\n"
        "    options = {'env': os.environ}\n"
        "    fn = lambda options, _=subprocess.run(['t'], **options): None\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "param_shadow" in qualnames
    assert "nested_param_shadow" in qualnames
    assert "evil_in_body" in qualnames
    assert "evil_default_reads_enclosing" in qualnames
    assert "closure_scrubbed" not in qualnames
    assert "nested_closure_scrubbed" not in qualnames
    assert "scrubbed_in_body" not in qualnames
    assert "default_reads_enclosing" not in qualnames


def test_guard_unpack_and_with_bindings_replace_stale_binding(
    tmp_path: Path,
) -> None:
    """An unpacking assignment or a ``with ... as`` target rebinds
    its name like any assignment: a stale scrubbed binding must
    not bless a later spawn after an unscrubbed unpack/with
    rebinding, while a paired unpack binding the scrubbed dict
    itself passes."""
    probe = tmp_path / "unpack_with_binding.py"
    probe.write_text(
        "import os\n"
        "import subprocess\n"
        "from amussis.base.exec_resolution import build_child_env\n"
        "\n"
        "def tuple_unpack_evil():\n"
        "    options = {'env': build_child_env()}\n"
        "    options, x = {'env': os.environ}, 1\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def with_as_evil(cm):\n"
        "    options = {'env': build_child_env()}\n"
        "    with cm() as options:\n"
        "        pass\n"
        "    subprocess.run(['t'], **options)\n"
        "\n"
        "def tuple_unpack_scrubbed():\n"
        "    options = {'env': os.environ}\n"
        "    options, x = {'env': build_child_env()}, 1\n"
        "    subprocess.run(['t'], **options)\n",
        encoding="utf-8",
    )
    qualnames = {
        q for _, q in _find_unscrubbed(ast.parse(probe.read_text(encoding="utf-8")))
    }
    assert "tuple_unpack_evil" in qualnames
    assert "with_as_evil" in qualnames
    assert "tuple_unpack_scrubbed" not in qualnames


# ---------------------------------------------------------------------------
# build_child_env unit contract
# ---------------------------------------------------------------------------


def test_anchor_key_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret-anchor-value")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    monkeypatch.setenv("AMUSSIS_TEST_SANDBOX_DIR", "/tmp/sandbox")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = build_child_env()
    assert ANCHOR_KEY not in env
    assert env["AMUSSIS_OPERATOR_CONFIG"] == "/tmp/op.json"
    assert env["AMUSSIS_TEST_SANDBOX_DIR"] == "/tmp/sandbox"
    assert env["PATH"] == "/usr/bin"
    assert CHILD_ENV_SCRUB_KEYS == frozenset({ANCHOR_KEY})


def test_overrides_applied_on_top(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("X_EXISTING", "old")
    env = build_child_env({"X_EXISTING": "new", "X_ADDED": "1"})
    assert env["X_EXISTING"] == "new"
    assert env["X_ADDED"] == "1"
    assert ANCHOR_KEY not in env


def test_explicit_override_cannot_readd_scrubbed_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scrubbing is LAST: an explicit anchor override is still stripped."""
    monkeypatch.setenv(ANCHOR_KEY, "from-parent")
    env = build_child_env({ANCHOR_KEY: "deliberate", "X_KEEP": "1"})
    assert ANCHOR_KEY not in env
    assert env["X_KEEP"] == "1"


def test_raw_environ_caller_cannot_readd_scrubbed_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewer shape: ``{**os.environ}`` handed in by a caller must
    not re-add the anchor past the scrub, via overrides or via ``base=``,
    while unrelated overrides still land."""
    monkeypatch.setenv(ANCHOR_KEY, "raw-secret")
    monkeypatch.setenv("X_UNRELATED", "parent-value")

    env = build_child_env({**os.environ})
    assert ANCHOR_KEY not in env
    assert env["X_UNRELATED"] == "parent-value"

    env = build_child_env({"X_UNRELATED": "override-value"})
    assert env["X_UNRELATED"] == "override-value"
    assert ANCHOR_KEY not in env

    env = build_child_env(base={**os.environ, ANCHOR_KEY: "base-secret"})
    assert ANCHOR_KEY not in env
    assert env["X_UNRELATED"] == "parent-value"


def test_case_variant_override_cannot_readd_scrubbed_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows env blocks are case-insensitive: a differently-cased
    spelling of the anchor must not slip past the scrub either."""
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    env = build_child_env({"amussis_review_anchor_key": "lowercase"})
    assert not any(key.upper() == ANCHOR_KEY for key in env)


def test_none_override_deletes_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``None`` override deletes the key (any casing) — git-probe
    sentinel for ambient ``GIT_DIR``/``GIT_WORK_TREE``, whose empty
    spelling git rejects as a path."""
    monkeypatch.setenv("SENTINEL_DELETE_ME", "present")
    env = build_child_env({"SENTINEL_DELETE_ME": None, "X_KEEP": "1"})
    assert "SENTINEL_DELETE_ME" not in env
    assert env["X_KEEP"] == "1"
    lowered = build_child_env(
        {"GIT_DIR": None}, base={"git_dir": "/evil", "PATH": "/bin"}
    )
    assert "git_dir" not in lowered
    assert lowered["PATH"] == "/bin"


def test_string_override_replaces_case_variant_key() -> None:
    env = build_child_env(
        {"GIT_CONFIG_GLOBAL": "/dev/null"},
        base={"git_config_global": "/evil", "PATH": "/bin"},
    )
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert "git_config_global" not in env
    assert env["PATH"] == "/bin"


def test_base_honored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "parent-secret")
    base = {ANCHOR_KEY: "base-secret", "KEEP": "yes", "PATH": "/bin"}
    env = build_child_env(base=base)
    assert ANCHOR_KEY not in env
    assert env["KEEP"] == "yes"
    # base must not be mutated
    assert base[ANCHOR_KEY] == "base-secret"


def test_base_none_defaults_to_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONLY_IN_ENVIRON", "present")
    monkeypatch.delenv(ANCHOR_KEY, raising=False)
    env = build_child_env()
    assert env["ONLY_IN_ENVIRON"] == "present"


# ---------------------------------------------------------------------------
# Real-subprocess proof
# ---------------------------------------------------------------------------


def test_real_child_cannot_see_anchor_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "real-secret-value")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    child_script = (
        "import os, json, sys\n"
        "print(json.dumps({\n"
        "  'anchor': os.environ.get('AMUSSIS_REVIEW_ANCHOR_KEY'),\n"
        "  'operator': os.environ.get('AMUSSIS_OPERATOR_CONFIG'),\n"
        "  'sandbox': os.environ.get('AMUSSIS_TEST_SANDBOX_DIR'),\n"
        "}))\n"
    )
    # Follow the hermetic pattern exactly: explicit child env built from
    # os.environ + child_sandbox_env(), then scrubbed via build_child_env.
    raw_env = {**os.environ, **child_sandbox_env()}
    child_env = build_child_env(base=raw_env)
    result = subprocess.run(
        [sys.executable, "-c", child_script],
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.strip())
    assert seen["anchor"] is None
    assert seen["operator"] == "/tmp/op.json"
    assert seen["sandbox"], "sandbox marker must survive into the child"


# ---------------------------------------------------------------------------
# Linux /proc readback probe: scrubbing the child's own env is not
# enough while the parent stays dumpable — a same-uid child reads the
# anchor back from /proc/<ppid>/environ (the initial-stack snapshot, so
# popping os.environ does not help). The intermediary parent below is
# launched WITH the anchor in its initial environment, exactly like an
# operator-exported amussis launch; its grandchild probes the parent's
# /proc entry before and after the hardening call.
# ---------------------------------------------------------------------------

_PROC_CHILD_SCRIPT = (
    "import json, os, sys\n"
    "secret = sys.argv[1].encode()\n"
    "ppid = os.getppid()\n"
    "own_has_anchor = 'AMUSSIS_REVIEW_ANCHOR_KEY' in os.environ\n"
    "try:\n"
    "    data = open('/proc/%d/environ' % ppid, 'rb').read()\n"
    "    print(json.dumps({'has': secret in data, 'err': None,\n"
    "                      'own_has_anchor': own_has_anchor}))\n"
    "except Exception as exc:\n"
    "    print(json.dumps({'has': False,\n"
    "                      'err': type(exc).__name__ + ':' + str(exc),\n"
    "                      'own_has_anchor': own_has_anchor}))\n"
)


# The intermediary parent resets dumpable to the fresh-launch default (1)
# before probing, establishing a known starting state regardless of any
# flag inherited from the test worker (exec normally resets dumpable in
# the child, but the probe does not rely on that). Without a known
# starting state, a previously hardened worker could void the probe's
# "before" half.
_PROC_PARENT_RESET = (
    "import ctypes\n"
    "try:\n"
    "    ctypes.CDLL(None, use_errno=True).prctl(4, 1, 0, 0, 0)\n"
    "except Exception:\n"
    "    pass\n"
)


def _proc_parent_env(**extra: str) -> dict[str, str]:
    env = {**os.environ, **child_sandbox_env(), **extra}
    pythonpath = str(REPO_ROOT)
    if env.get("PYTHONPATH"):
        pythonpath = pythonpath + os.pathsep + env["PYTHONPATH"]
    env["PYTHONPATH"] = pythonpath
    return env


def _run_proc_parent(tmp_path: Path, script: str, env: dict[str, str]) -> dict:
    parent = tmp_path / "proc_probe_parent.py"
    parent.write_text(script, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(parent)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip())


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc probe only")
@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses dumpable restrictions",
)
def test_child_cannot_read_anchor_from_parent_proc_environ(tmp_path: Path) -> None:
    secret = "proc-probe-anchor-secret-0123456789"
    script = (
        "import json, os, subprocess, sys\n"
        + _PROC_PARENT_RESET
        + "from amussis.base.exec_resolution import build_child_env\n"
        f"CHILD = { _PROC_CHILD_SCRIPT !r}\n"
        "SECRET = os.environ['AMUSSIS_REVIEW_ANCHOR_KEY']\n"
        "def probe():\n"
        "    r = subprocess.run([sys.executable, '-c', CHILD, SECRET],\n"
        "                       env=build_child_env(), capture_output=True,\n"
        "                       text=True, check=False)\n"
        "    return json.loads(r.stdout.strip())\n"
        "result = {'before': probe(), 'import_error': None}\n"
        "try:\n"
        "    from amussis.base.exec_resolution import (\n"
        "        harden_process_against_environ_readback,\n"
        "    )\n"
        "except Exception as exc:\n"
        "    result['import_error'] = type(exc).__name__ + ': ' + str(exc)\n"
        "    result['applied_first'] = False\n"
        "else:\n"
        "    result['applied_first'] = harden_process_against_environ_readback()\n"
        "    result['after_first'] = probe()\n"
        "    result['applied_second'] = harden_process_against_environ_readback()\n"
        "    result['after_second'] = probe()\n"
        "print(json.dumps(result))\n"
    )
    env = _proc_parent_env(**{ANCHOR_KEY: secret})
    result = _run_proc_parent(tmp_path, script, env)

    # The probe must bite: before hardening, the scrubbed grandchild
    # still reads the anchor verbatim from its parent's /proc entry.
    assert result["before"]["own_has_anchor"] is False
    assert result["before"]["has"] is True, result
    assert result["import_error"] is None, result
    # After hardening (idempotently): same-uid readback is refused.
    assert result["applied_first"] is True
    assert result["after_first"]["has"] is False
    assert result["after_first"]["err"] is not None
    assert result["applied_second"] is True
    assert result["after_second"]["has"] is False
    assert result["after_second"]["err"] is not None


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc probe only")
@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses dumpable restrictions",
)
def test_cli_main_hardens_parent_against_proc_readback(tmp_path: Path) -> None:
    """cli.main (the production entry) applies the hardening: a child
    spawned after main() returns still cannot read the anchor from the
    (still-running) parent's /proc entry."""
    secret = "proc-probe-cli-secret-0123456789"
    script = (
        "import json, os, subprocess, sys\n"
        + _PROC_PARENT_RESET
        + f"CHILD = { _PROC_CHILD_SCRIPT !r}\n"
        "sys.argv = ['amussis', '--version']\n"
        "from amussis.cli import main\n"
        "main()\n"
        "env = {k: v for k, v in os.environ.items()\n"
        "       if k != 'AMUSSIS_REVIEW_ANCHOR_KEY'}\n"
        "r = subprocess.run([sys.executable, '-c', CHILD,\n"
        "                    os.environ['AMUSSIS_REVIEW_ANCHOR_KEY']],\n"
        "                   env=env, capture_output=True, text=True, check=False)\n"
        "print('PROBE:' + r.stdout.strip())\n"
    )
    parent = tmp_path / "proc_probe_cli_parent.py"
    parent.write_text(script, encoding="utf-8")
    env = _proc_parent_env(**{ANCHOR_KEY: secret})
    result = subprocess.run(
        [sys.executable, str(parent)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    probe_lines = [ln for ln in result.stdout.splitlines() if ln.startswith("PROBE:")]
    assert len(probe_lines) == 1, result.stdout
    probed = json.loads(probe_lines[0][len("PROBE:"):])
    assert probed["own_has_anchor"] is False
    assert probed["has"] is False
    assert probed["err"] is not None


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc probe only")
@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses dumpable restrictions",
)
def test_hardening_is_noop_without_anchor_key(tmp_path: Path) -> None:
    """No anchor in the parent env -> no dumpable change (marker readable)."""
    marker = "proc-probe-marker-value-0123456789"
    script = (
        "import json, os, subprocess, sys\n"
        + _PROC_PARENT_RESET
        + "from amussis.base.exec_resolution import build_child_env\n"
        f"CHILD = { _PROC_CHILD_SCRIPT !r}\n"
        "MARKER = os.environ['AMUSSIS_PROBE_MARKER']\n"
        "def probe():\n"
        "    r = subprocess.run([sys.executable, '-c', CHILD, MARKER],\n"
        "                       env=build_child_env(), capture_output=True,\n"
        "                       text=True, check=False)\n"
        "    return json.loads(r.stdout.strip())\n"
        "result = {'before': probe(), 'import_error': None}\n"
        "try:\n"
        "    from amussis.base.exec_resolution import (\n"
        "        harden_process_against_environ_readback,\n"
        "    )\n"
        "    result['applied'] = harden_process_against_environ_readback()\n"
        "except Exception as exc:\n"
        "    result['import_error'] = type(exc).__name__ + ': ' + str(exc)\n"
        "    result['applied'] = False\n"
        "result['after'] = probe()\n"
        "print(json.dumps(result))\n"
    )
    env = _proc_parent_env(AMUSSIS_PROBE_MARKER=marker)
    env.pop(ANCHOR_KEY, None)
    result = _run_proc_parent(tmp_path, script, env)

    assert result["before"]["has"] is True, result
    assert result["import_error"] is None, result
    assert result["applied"] is False
    # Still dumpable: the marker remains readable from /proc/<ppid>.
    assert result["after"]["has"] is True
    assert result["after"]["err"] is None


# ---------------------------------------------------------------------------
# Per-adapter capture: the env the real bounded runner actually delivers
# to the child Popen is scrubbed and keeps the operator config.
# ---------------------------------------------------------------------------


def _assert_scrubbed(env: object) -> None:
    assert isinstance(env, dict), f"expected env dict, got {type(env).__name__}"
    assert ANCHOR_KEY not in env  # type: ignore[operator]
    assert env.get("AMUSSIS_OPERATOR_CONFIG") == "/tmp/op.json"  # type: ignore[attr-defined]


def _completed(stdout: str = "{}", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(
        args=["tool"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _fake_popen_class(captured: dict, stdout: str):
    """Fake ``subprocess.Popen`` capturing the env the real runner delivers.

    The class deliberately exposes no ``stdout``/``stderr`` pipes and no
    ``wait``: ``run_bounded`` then takes its ``communicate`` branch,
    whose result the adapters parse exactly as a real run's.
    """

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            captured.update(kwargs)
            captured["cmd"] = cmd
            self.returncode = 0

        def communicate(self, timeout=None):
            return stdout, ""

    return FakePopen


def test_bandit_adapter_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.python.detectors import bandit_adapter

    captured: dict = {}

    monkeypatch.setattr(
        subprocess, "Popen", _fake_popen_class(captured, '{"results": []}')
    )
    bandit_adapter._run_bandit([Path("file.py")], None, timeout=10, recursive=False)
    _assert_scrubbed(captured.get("env"))


def test_ruff_cli_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.python.detectors import ruff_cli

    captured: dict = {}

    monkeypatch.setattr(subprocess, "Popen", _fake_popen_class(captured, "[]"))
    ruff_cli.run_check(
        ["ruff"],
        select="F401",
        path=Path("."),
        cwd=Path("."),
        timeout=10,
        gitignore_exclude_paths=[],
    )
    _assert_scrubbed(captured.get("env"))


def test_import_linter_env_scrubbed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.python.detectors import import_linter_adapter

    captured: dict = {}
    monkeypatch.setattr(subprocess, "Popen", _fake_popen_class(captured, ""))
    config_dir = tmp_path / "proj"
    config_dir.mkdir()
    (config_dir / ".importlinter").write_text(
        "[importlinter]\nroot_package = app\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        import_linter_adapter,
        "_resolve_import_linter_command",
        lambda d: "/usr/bin/lint-imports",
    )
    result = import_linter_adapter.detect_with_import_linter_result(config_dir)
    assert result.status.ran, result.status
    env = captured.get("env")
    assert isinstance(env, dict)
    _assert_scrubbed(env)
    assert env.get("COLUMNS") == "10000"


def test_knip_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.typescript.detectors import knip_adapter

    captured: dict = {}

    monkeypatch.setattr(subprocess, "Popen", _fake_popen_class(captured, "{}"))
    monkeypatch.setattr(
        knip_adapter, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/npx"
    )
    monkeypatch.setattr(
        knip_adapter, "_knip_install_root", lambda path: Path(".")
    )
    knip_adapter._run_knip(Path("."), timeout=10)
    _assert_scrubbed(captured.get("env"))


def test_jscpd_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.engine.detectors import jscpd_process

    # npx path: _jscpd_env must return a scrubbed env with the npm overlay.
    env = jscpd_process._jscpd_env(["/usr/bin/npx", "jscpd"])
    assert env is not None
    _assert_scrubbed(env)
    assert env.get("NPM_CONFIG_PREFER_OFFLINE") == "true"
    # installed-binary path returns None (inherit) -- _run_jscpd_command
    # must scrub at spawn time instead.
    assert jscpd_process._jscpd_env(["/usr/bin/jscpd"]) is None
    captured: dict = {}

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            captured.update(kwargs)
            captured["cmd"] = cmd
            self.returncode = 0

        def communicate(self, timeout=None):
            return "{}", ""

    monkeypatch.setattr(jscpd_process.subprocess, "Popen", FakePopen)
    jscpd_process._run_jscpd_command(["jscpd", "--version"], timeout=5, env=None)
    _assert_scrubbed(captured.get("env"))
    # A caller handing raw os.environ as the overlay must not re-add the
    # anchor past spawn-time scrubbing, while its overlay survives.
    jscpd_process._run_jscpd_command(
        ["jscpd", "--version"], timeout=5, env={**os.environ}
    )
    _assert_scrubbed(captured.get("env"))


def test_rust_tools_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.rust import tools as rust_tools

    captured: dict = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        captured["args"] = args
        return _completed("{}")

    # _run_cargo_metadata is the direct spawn seam for cargo metadata.
    monkeypatch.setattr(
        rust_tools, "resolve_command_argv", lambda cmd, scan_root=None: ["cargo", "metadata"]
    )
    monkeypatch.setattr(rust_tools, "is_unresolvable_argv", lambda argv: False)
    result = rust_tools._run_cargo_metadata(
        Path("."), run_subprocess=fake_run, timeout_seconds=10
    )
    _assert_scrubbed(captured.get("env"))
    assert result == (None, [], [], {})


def test_tool_runner_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages._framework.generic_parts import tool_runner

    captured: dict = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        return _completed("")

    monkeypatch.setattr(
        tool_runner, "resolve_command_argv", lambda cmd, scan_root=None: ["tool"]
    )
    tool_runner.run_tool_result(
        "tool", Path("."), lambda out, p: [], run_subprocess=fake_run
    )
    _assert_scrubbed(captured.get("env"))


def test_generic_fixer_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages._framework.generic_parts import tool_factories

    captured: dict = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        return _completed("")

    monkeypatch.setattr(
        tool_factories, "resolve_command_argv", lambda cmd, scan_root=None: ["tool"]
    )
    monkeypatch.setattr(tool_factories, "is_unresolvable_argv", lambda argv: False)
    # make_generic_fixer fix path spawns via runner(...) directly.
    tool = {
        "id": "x",
        "label": "X tool",
        "cmd": "tool",
        "fix_cmd": "tool --fix",
        "fmt": "json",
    }
    fixer = tool_factories.make_generic_fixer(tool, run_subprocess=fake_run)  # type: ignore[arg-type]
    monkeypatch.setattr(
        tool_factories, "run_tool_result", lambda *a, **k: SimpleNamespace(status="ok", entries=[])
    )
    fixer.fix([{"file": "a.py", "name": "n"}], path=Path("."))
    _assert_scrubbed(captured.get("env"))


def test_kotlin_fixer_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.kotlin import fixers as kotlin_fixers

    captured: dict = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        argv = " ".join(str(a) for a in (args if isinstance(args, (list, tuple)) else [args]))
        if "--reporter=json" in argv:
            return _completed("[]")
        return _completed("fun x() {}")

    monkeypatch.setattr(
        kotlin_fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    result = kotlin_fixers._format_source(
        Path("a.kt"), "fun x() {}", Path("."), run_subprocess=fake_run
    )
    assert result == ("fun x() {}", True)
    _assert_scrubbed(captured.get("env"))


def test_coordinator_git_baseline_env_scrubbed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.intelligence.review import coordinator

    captured_list: list[dict] = []

    def fake_run(command, **kwargs):
        captured_list.append(dict(kwargs))
        joined = " ".join(str(c) for c in command)
        if "rev-parse" in joined:
            return SimpleNamespace(returncode=0, stdout="abc123\n")
        return SimpleNamespace(returncode=0, stdout="")

    head, _ = coordinator.git_baseline(tmp_path, subprocess_run=fake_run)
    assert head == "abc123"
    # Working-tree status is intentionally not measured (see git_baseline):
    # the rev-parse probe is the only spawn.
    assert len(captured_list) == 1
    for kwargs in captured_list:
        _assert_scrubbed(kwargs.get("env"))


def test_followup_scan_env_scrubbed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.app.commands.review import followup_scan

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0)

    deps = followup_scan.FollowupScanDeps(
        project_root=tmp_path,
        timeout_seconds=10,
        python_executable=sys.executable,
        subprocess_run=fake_run,
        timeout_error=subprocess.TimeoutExpired,
        colorize_fn=lambda text, _tone: text,
    )
    code = followup_scan.run_followup_scan(
        lang_name="python", scan_path=".", deps=deps
    )
    assert code == 0
    _assert_scrubbed(captured.get("env"))
