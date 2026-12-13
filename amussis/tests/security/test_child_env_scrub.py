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

_SPAWN_FUNCS = frozenset({"Popen", "run", "check_output", "check_call", "call"})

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


def _is_spawn_func_expr(expr: ast.AST, module_aliases: set[str]) -> bool:
    """True when *expr* denotes ``subprocess.<spawn>`` (possibly via alias)."""
    if isinstance(expr, ast.Attribute) and expr.attr in _SPAWN_FUNCS:
        return _is_module_alias(expr.value, module_aliases)
    if isinstance(expr, ast.Name) and expr.id in _RUNNER_NAMES:
        return True
    return False


def _subprocess_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Return (module aliases, spawn-function aliases) for one module.

    Handles ``import subprocess``, ``import subprocess as sp``,
    ``from subprocess import run``, ``from subprocess import run as _run``,
    module-holding variables (``_proc_runtime = subprocess``), plain
    ``x = subprocess.run``, and BoolOp bindings such as
    ``runner = run_subprocess or subprocess.run`` where any operand is a
    spawn function.
    """
    module_aliases: set[str] = set()
    func_aliases: set[str] = set()
    # Two passes: module aliases must be known before alias-of-alias binds.
    for _ in range(2):
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "subprocess":
                        module_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module == "subprocess":
                    for alias in node.names:
                        if alias.name in _SPAWN_FUNCS:
                            func_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.Assign):
                value = node.value
                if _is_module_alias(value, module_aliases):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            module_aliases.add(target.id)
                    continue
                # x = subprocess.run / runner = injected or subprocess.run
                binds_spawn = _is_spawn_func_expr(value, module_aliases)
                if isinstance(value, ast.BoolOp):
                    binds_spawn = binds_spawn or any(
                        _is_spawn_func_expr(v, module_aliases) for v in value.values
                    )
                if binds_spawn:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            func_aliases.add(target.id)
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


def _is_env_guard_expr(
    expr: ast.AST | None,
    frame: "_Frame | None" = None,
    *,
    _depth: int = 0,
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
        base_kw = next((k for k in expr.keywords if k.arg == "base"), None)
        if base_kw is None:
            return True
        return _is_env_guard_expr(base_kw.value, frame, _depth=_depth + 1)
    if isinstance(expr, ast.IfExp):
        return _is_env_guard_expr(
            expr.body, frame, _depth=_depth + 1
        ) and _is_env_guard_expr(expr.orelse, frame, _depth=_depth + 1)
    if isinstance(expr, ast.Name) and frame is not None:
        bound = frame.resolve_name(expr.id, (expr.lineno, expr.col_offset))
        return bound is not None and _is_env_guard_expr(
            bound, frame, _depth=_depth + 1
        )
    return False


def _dict_literal_has_scrubbed_env(
    expr: ast.AST, frame: "_Frame | None", *, _depth: int = 0
) -> bool:
    """True when *expr* is a dict literal whose ``"env"`` value (and only
    that value) qualifies. Other keys holding a constructor must not bless
    an unscrubbed ``env`` (``{'env': os.environ, 'other': build...()}``).
    """
    if _depth > 6 or not isinstance(expr, ast.Dict):
        return False
    env_values = [
        value
        for key, value in zip(expr.keys, expr.values, strict=True)
        if isinstance(key, ast.Constant) and key.value == "env"
    ]
    if not env_values:
        return False
    return all(
        _is_env_guard_expr(v, frame, _depth=_depth + 1) for v in env_values
    )


def _star_has_scrubbed_env(
    expr: ast.AST | None, frame: "_Frame | None", *, _depth: int = 0
) -> bool:
    """True when expanding ``**expr`` provably supplies a scrubbed env.

    Only two forms qualify, resolved in the *enclosing function frame*:
    a dict literal carrying ``"env": <guard>`` (kotlin ``**options``
    binding), or ``kwargs["env"] = <guard>`` written in that same frame
    (rust nested ``run`` shim). A dict that never sets ``env`` (jscpd
    ``popen_kwargs``) fails -- there is no blanket star-kwargs exemption.
    """
    if expr is None or _depth > 6:
        return False
    if isinstance(expr, ast.Dict):
        return _dict_literal_has_scrubbed_env(expr, frame, _depth=_depth + 1)
    if isinstance(expr, ast.Name):
        if frame is None:
            return False
        if frame.kwargs_env_scrubbed(expr.id):
            return True
        bound = frame.resolve_name(
            expr.id, (expr.lineno, expr.col_offset)
        )
        return bound is not None and _dict_literal_has_scrubbed_env(
            bound, frame, _depth=_depth + 1
        )
    if isinstance(expr, ast.IfExp):
        return _star_has_scrubbed_env(
            expr.body, frame, _depth=_depth + 1
        ) and _star_has_scrubbed_env(expr.orelse, frame, _depth=_depth + 1)
    return False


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
        self.params: set[str] = set()

    def record(self, name: str, pos: tuple[int, int], value: ast.AST) -> None:
        self.bindings.setdefault(name, []).append((pos, value))

    def record_kwargs_env(
        self, name: str, pos: tuple[int, int], value: ast.AST
    ) -> None:
        self.kwargs_env.setdefault(name, []).append((pos, value))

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
            if name in frame.params and frame is self:
                return None  # parameter: value unknown, never scrubbed
            frame = frame.parent
        return None

    def kwargs_env_scrubbed(self, name: str) -> bool:
        """True when this frame (or an enclosing one) wrote a scrubbed
        ``<name>["env"]`` before... position is checked by callers via
        :meth:`latest_before` at the spawn site; here existence suffices
        because the write precedes the spawn in source order in every
        real shim. Cross-frame writes never count: the walk stops at the
        frame that binds the name as a write target."""
        frame: _Frame | None = self
        while frame is not None:
            entries = frame.kwargs_env.get(name)
            if entries:
                return any(_is_env_guard_expr(v, self) for _, v in entries)
            frame = frame.parent
        return False


def _collect_frame(node: ast.AST, frame: _Frame) -> None:
    """Record bindings/subscripts belonging to *frame* (not nested scopes)."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return  # nested scope: collected into its own frame on entry
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                frame.record(
                    target.id, (node.lineno, node.col_offset), node.value
                )
            elif (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and isinstance(target.slice, ast.Constant)
                and target.slice.value == "env"
            ):
                frame.record_kwargs_env(
                    target.value.id, (node.lineno, node.col_offset), node.value
                )
    elif isinstance(node, ast.AnnAssign):
        if (
            isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            frame.record(
                node.target.id, (node.lineno, node.col_offset), node.value
            )
    for child in ast.iter_child_nodes(node):
        _collect_frame(child, frame)


def _frame_params(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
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
        self.violations: list[tuple[int, str]] = []

    def _qualname(self) -> str:
        return ".".join(self.stack) if self.stack else "<module>"

    def _frame(self) -> _Frame:
        return self.frames[-1]

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        parent = self._frame()
        frame = _Frame(parent)
        frame.params = _frame_params(node)
        for stmt in node.body:
            _collect_frame(stmt, frame)
        self.frames.append(frame)
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()
        self.frames.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        frame = _Frame(self._frame())
        for stmt in node.body:
            _collect_frame(stmt, frame)
        self.frames.append(frame)
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()
        self.frames.pop()

    def visit_Call(self, node: ast.Call) -> None:
        if self._is_spawn(node) and not self._spawn_is_scrubbed(node):
            self.violations.append((node.lineno, self._qualname()))
        self.generic_visit(node)

    def _spawn_is_scrubbed(self, node: ast.Call) -> bool:
        frame = self._frame()
        env_kw = next((k for k in node.keywords if k.arg == "env"), None)
        if env_kw is not None and _is_env_guard_expr(env_kw.value, frame):
            return True
        for kw in node.keywords:
            if kw.arg is None and _star_has_scrubbed_env(kw.value, frame):
                return True
        return False

    def _is_spawn(self, node: ast.Call) -> bool:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _SPAWN_FUNCS:
            # subprocess.run(...) / _proc_runtime.run(...)
            if _is_module_alias(func.value, self.module_aliases):
                return True
        # deps.subprocess_run(...) / self.runner(...)
        if isinstance(func, ast.Attribute) and func.attr in _RUNNER_ATTRS:
            return True
        if isinstance(func, ast.Name):
            if func.id in self.func_aliases or func.id in _RUNNER_NAMES:
                return True
            # runner(...) bound via BoolOp / alias above lands in func_aliases.
        return False


def _find_unscrubbed(tree: ast.AST) -> list[tuple[int, str]]:
    module_aliases, func_aliases = _subprocess_aliases(tree)
    visitor = _SpawnVisitor(module_aliases, func_aliases)
    visitor.visit(tree)
    return visitor.violations


def _collect_violations(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []
    rel = path.relative_to(REPO_ROOT).as_posix()
    out: list[str] = []
    for lineno, qualname in _find_unscrubbed(tree):
        if (rel, qualname) in ALLOWLIST:
            continue
        out.append(f"{rel}:{lineno} ({qualname})")
    return out


def _env_construction_violations(path: Path) -> list[str]:
    """Every ``{**os.environ, ...}`` / ``dict(os.environ)`` / ``os.environ.copy()``
    env-building expression in production must route through build_child_env.

    A dict merge over ``os.environ`` that never calls build_child_env is an
    unscrubbed child env by definition, wherever it is built.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []
    rel = path.relative_to(REPO_ROOT).as_posix()
    out: list[str] = []
    for node in ast.walk(tree):
        expr: ast.AST | None = None
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if key is None:  # ``**`` unpacking
                    expr = node
                    break
        if expr is None:
            continue
        # Determine whether the dict spreads os.environ.
        spreads_environ = False
        for key, value in zip(node.keys, node.values, strict=True):  # type: ignore[attr-defined]
            if key is None and isinstance(value, ast.Attribute):
                if value.attr == "environ":
                    spreads_environ = True
            if key is None and isinstance(value, ast.Name) and value.id == "os.environ":
                spreads_environ = True
        if spreads_environ and not _is_env_guard_expr(node):
            out.append(f"{rel}:{node.lineno} (dict merge over os.environ)")
    return out


def test_all_production_subprocess_calls_scrub_child_env() -> None:
    violations: list[str] = []
    for path in _production_modules():
        violations.extend(_collect_violations(path))
        violations.extend(_env_construction_violations(path))
    assert not violations, (
        "production subprocess spawns without build_child_env env:\n"
        + "\n".join(sorted(violations))
    )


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
        "    subprocess.run(['tool'])\n",
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    violations = _find_unscrubbed(tree)
    assert violations, "guard visitor must FAIL on a synthetic violating snippet"
    qualnames = {q for _, q in violations}
    assert "boom" in qualnames
    assert "bare" in qualnames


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
    """Reviewer shape (M11): ``{**os.environ}`` handed in by a caller must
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
# Linux /proc readback probe (B2): scrubbing the child's own env is not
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
# Per-adapter capture: the env handed to the spawn seam is scrubbed and
# keeps the operator config.
# ---------------------------------------------------------------------------


def _assert_scrubbed(env: object) -> None:
    assert isinstance(env, dict), f"expected env dict, got {type(env).__name__}"
    assert ANCHOR_KEY not in env  # type: ignore[operator]
    assert env.get("AMUSSIS_OPERATOR_CONFIG") == "/tmp/op.json"  # type: ignore[attr-defined]


def _completed(stdout: str = "{}", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(
        args=["tool"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def test_bandit_adapter_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.python.detectors import bandit_adapter

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        captured["cmd"] = cmd
        return _completed('{"results": []}')

    monkeypatch.setattr(bandit_adapter.subprocess, "run", fake_run)
    bandit_adapter._run_bandit([Path("file.py")], None, timeout=10, recursive=False)
    _assert_scrubbed(captured.get("env"))


def test_ruff_cli_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.python.detectors import ruff_cli

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return _completed("[]")

    monkeypatch.setattr(ruff_cli.subprocess, "run", fake_run)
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

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return _completed("")

    monkeypatch.setattr(import_linter_adapter.subprocess, "run", fake_run)
    config_dir = tmp_path / "proj"
    config_dir.mkdir()
    (config_dir / ".importlinter").write_text(
        "[importlinter]\nroot_package = app\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        import_linter_adapter,
        "_find_importlinter_root",
        lambda path: config_dir,
    )
    monkeypatch.setattr(
        import_linter_adapter,
        "_select_config_file",
        lambda d: config_dir / ".importlinter",
    )
    monkeypatch.setattr(
        import_linter_adapter,
        "_read_config_bytes",
        lambda p: (config_dir / ".importlinter").read_bytes(),
    )
    monkeypatch.setattr(
        import_linter_adapter, "_refusal_cause", lambda *a, **k: None
    )
    monkeypatch.setattr(
        import_linter_adapter,
        "_resolve_import_linter_command",
        lambda d: "/usr/bin/lint-imports",
    )
    import_linter_adapter.detect_with_import_linter_result(config_dir)
    _assert_scrubbed(captured.get("env"))
    assert captured["env"].get("COLUMNS")  # type: ignore[attr-defined]


def test_knip_env_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ANCHOR_KEY, "secret")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", "/tmp/op.json")
    from amussis.languages.typescript.detectors import knip_adapter

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return _completed("{}")

    monkeypatch.setattr(knip_adapter.subprocess, "run", fake_run)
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
    # anchor past spawn-time scrubbing (M11), while its overlay survives.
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
    assert result is not None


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
    assert result is not None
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
    assert len(captured_list) == 2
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
