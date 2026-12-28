"""Meta-gate: no test may be vacuous by construction, and every test must run.

A test that cannot fail is not evidence, and a test that cannot run is worse:
it reads as coverage while proving nothing. This gate enforces seven rules over
every test module in the project:

1. **No callable-only tests.**  A test whose every assertion is
   ``assert callable(x)`` cannot fail when ``x`` is emptied out.  Such a test
   either becomes a behavioural test (assert on output, returned payload, or
   raised error) or it is deleted.  There is no allowlist: the 41 functions
   that used to be recorded here as debt were either converted or deleted.

2. **No callable assertions, even inside a real test.**  The whole-function
   verdict above is disabled by a single unrelated assertion, which is how 49
   ``assert callable(...)`` lines survived the first pass.  This rule judges
   each assertion on its own.

3. **No always-true assertions.**  ``assert True`` (and its cousins: a truthy
   literal, ``not False``) can never fail, whatever the code does.

4. **No unfalsifiable import assertions.**  ``assert mod is not None`` straight
   after ``import_module`` (which raises on failure) and
   ``assert module.__name__.endswith(...)`` (which re-states the import) can
   never fail.

5. **No uncollectable test functions.**  pytest only runs a function named
   ``test*`` when it is reachable through its collection rules: at module
   level, or in a class named ``Test*`` (without ``__init__``) or in a
   ``unittest.TestCase`` subclass.  A definition nested inside another
   function, a plain class, or a conditional/try/match block is reported:
   static analysis cannot prove it binds a module attribute, and an
   unexecuted branch silently never runs it.

6. **No orphaned test modules.**  pytest only imports a module whose filename
   matches ``python_files`` (``test_*.py``).  A module that defines tests under
   any other name runs only if a ``test_*.py`` module re-exports its tests into
   its own namespace — importing it is not enough, because ``from . import
   cases as _cases`` binds one name and collects nothing.  Five such modules
   (74 tests) sat in the tree unimported: they read as coverage while never
   executing.  This rule walks the re-export graph from the ``test_*.py``
   entry points and reports every module that defines tests but is not
   reachable from one.

7. **No unregistered module-entry skips.**  A module-scope ``pytestmark =
   pytest.mark.skip/skipif``, ``pytest.importorskip``, or ``pytest.skip(...,
   allow_module_level=True)`` skips every test in the module.  The JUnit gate
   observes it only on a host where the guard actually fires — on healthy CI
   the same guard is silent, so a new one can be merged unreviewed.  Every
   site must be registered as a ``module`` entry in
   ``tools/ci/expected_skips.toml``; registration is what makes the guard a
   reviewed decision rather than a latent one.

Scanning covers every module pytest is configured to run (``testpaths`` in
``pyproject.toml``, including the arch instruments), not only ``test_*.py``:
a ``*_cases.py`` module re-exported by a wrapper runs its tests, so its
assertions are scanned too.

8. **No zero-assertion tests.**  A test with no ``assert``, no
   ``pytest.raises``/``warns`` context, no effective ``assert*`` call and no
   assertion-bearing helper call proves nothing -- ``try: boom() except:
   pass`` passes while checking nothing.  Helpers reached from a test count:
   the assertion lives in the called helper, not the caller.
9. **No vacuous unittest/constant assertions.**  ``self.assertTrue(True)``,
   ``self.assertTrue(callable(x))``, ``self.assertIsNotNone`` on an
   ``import_module`` result, ``assert 1 == 1`` and ``assert x == x`` are true
   by construction (rules 2-4 in unittest/constant spelling).

Rules 2-4 and 9 are judged over *all* functions reachable from tests,
including helpers in the same module: an assertion extracted into a
``_check_*`` helper was previously invisible, which is how a live
``assert callable(...)`` shipped inside a helper while this gate stayed
green.  Rule 7 resolves module aliases (``import pytest as pt``), ``from
pytest import mark`` spellings and ``globals()["pytestmark"] = ...`` writes.
A module that does not parse on this interpreter (future syntax on the CI
Python) is recorded in ``scan_failures`` naming the path, never a bare
traceback out of the scanner.  Orphan reachability is keyed by dotted module
path, not bare stem: two same-stem ``*_cases.py`` files must not vouch for
each other.  ``tools/arch/test_arch_timing.py`` is deliberately outside
``testpaths`` (see ``pyproject.toml``) and therefore outside this scan --
its exclusion is documented there, not silent here.

The self-probes at the bottom run each rule against a throwaway module and
prove the scanner bites, so the gate cannot silently stop detecting anything.
"""

from __future__ import annotations

import ast
import functools
import operator
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[3]
EXCLUDED_DIRS = frozenset({"fixtures", "__pycache__"})
MIN_SCANNED_MODULES = 300

def _configured_scan_roots() -> tuple[Path, ...]:
    """Scan exactly the modules pytest is configured to run.

    Derived from ``pyproject.toml``'s ``testpaths`` rather than hardcoded, so
    the gate cannot drift from the suite it polices — the arch instruments
    under ``tools/arch`` are test modules too.  Every language
    plugin's ``tests`` package is added as well: plugins are collected through
    their package even when the config lists them one directory at a time.
    """
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    configured = config["tool"]["pytest"]["ini_options"]["testpaths"]
    roots = [REPO_ROOT / entry for entry in configured]
    roots.extend(sorted((REPO_ROOT / "amussis" / "languages").glob("*/tests")))
    return tuple(dict.fromkeys(roots))

SCAN_ROOTS = _configured_scan_roots()


class ScanResult(NamedTuple):
    """Everything the gate knows about one tree.

    ``callable_only`` maps a test id to its assertion count; ``tautologies``,
    ``constants`` and ``callable_asserts`` map a test id to one reason per
    offending assertion; ``uncollectable`` maps a test id to why pytest would
    never run it; ``orphaned`` maps a test module path to the number of tests
    it defines while no ``test_*.py`` module imports it.

    ``callable_only`` and ``callable_asserts`` differ in granularity:
    ``callable_only`` is a whole-function verdict ("every assertion in this
    test is ``assert callable(x)``"), which a single unrelated assertion
    disables.  ``callable_asserts`` reports each ``assert callable(x)`` on its
    own, so a test cannot buy an exemption for sixteen vacuous lines by adding
    one ``isinstance`` check.

    ``module_entry_skips`` maps a module to the module-scope skips it
    contains.  The JUnit gate only sees these when the guard fires on that
    host (one module-level skip or a per-test skip); a latent guard is silent
    on healthy CI, so this static record lets the manifest gate review every
    site up front.

    ``no_assertion`` maps a test id to why it asserts nothing (rule 8);
    ``scan_failures`` maps an unparseable module path to the parse error
    (rule: fail closed, naming the file, never a scanner traceback).
    """

    callable_only: dict[str, int]
    tautologies: dict[str, list[str]]
    constants: dict[str, list[str]]
    uncollectable: dict[str, str]
    callable_asserts: dict[str, list[str]]
    orphaned: dict[str, int]
    module_entry_skips: dict[str, list[str]]
    no_assertion: dict[str, str] | None = None
    scan_failures: dict[str, str] | None = None


def _is_callable_call(node: ast.expr) -> bool:
    """True for ``callable(x)`` and the attribute spelling ``builtins.callable(x)``."""
    if not isinstance(node, ast.Call) or len(node.args) != 1 or node.keywords:
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "callable"
    return isinstance(func, ast.Attribute) and func.attr == "callable"


def _is_callable_assert(node: ast.Assert) -> bool:
    return _is_callable_call(node.test)


def _is_import_module_call(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "import_module"
    return isinstance(func, ast.Attribute) and func.attr == "import_module"


_CONSTANT_COMPARE_OPS: dict[type[ast.cmpop], Callable[..., bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _is_not_false_literal(expr: ast.expr) -> bool:
    return (
        isinstance(expr, ast.UnaryOp)
        and isinstance(expr.op, ast.Not)
        and isinstance(expr.operand, ast.Constant)
        and not expr.operand.value
    )


def _constant_compare_is_true(left: object, op: ast.cmpop, right: object) -> bool:
    compare = _CONSTANT_COMPARE_OPS.get(type(op))
    if compare is None:
        return False
    try:
        return bool(compare(left, right))
    except TypeError:
        return False


def _compare_always_true(left: ast.expr, op: ast.cmpop, right: ast.expr) -> bool:
    if (
        isinstance(left, ast.Name)
        and isinstance(right, ast.Name)
        and left.id == right.id
    ):
        return isinstance(op, (ast.Eq, ast.Is))
    if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
        return _constant_compare_is_true(left.value, op, right.value)
    return False


def _is_always_true(expr: ast.expr) -> bool:
    """Return whether ``expr`` is true by construction (no folding beyond this).

    Covers the literal forms (``True``, ``1``, ``not False``), constant
    comparisons over literals (``1 == 1``, ``len([]) == 0`` stays out --
    ``len`` is a call, not a literal), and same-name comparisons
    (``x == x``, ``x is x``).  Full constant folding is deliberately out of
    scope: the point is the spelling a vacuous test actually reaches for.
    """
    if isinstance(expr, ast.Constant):
        return bool(expr.value)
    if _is_not_false_literal(expr):
        return True
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1:
        return _compare_always_true(expr.left, expr.ops[0], expr.comparators[0])
    return False

_PYTEST_SKIP_MARKS = frozenset({"skip", "skipif"})
_TRY_STAR = getattr(ast, "TryStar", None)


def _record_pytest_import_alias(node: ast.Import, names: set[str]) -> None:
    for alias in node.names:
        if alias.name == "pytest":
            names.add(alias.asname or "pytest")


def _record_pytest_mark_alias(node: ast.ImportFrom, names: set[str]) -> None:
    if node.module != "pytest":
        return
    for alias in node.names:
        if alias.name == "mark":
            names.add(alias.asname or "mark")


def _pytest_aliases(tree: ast.Module) -> set[str]:
    """Names bound to the ``pytest`` module or its ``mark`` namespace in *tree*.

    ``import pytest``, ``import pytest as pt`` and ``from pytest import mark``
    (optionally aliased) all bind a name pytest honours at module scope; a
    scanner keyed only on the literal name ``pytest`` misses the aliased
    spellings entirely, which is a one-line bypass of rule 7.
    """
    names = {"pytest"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            _record_pytest_import_alias(node, names)
        elif isinstance(node, ast.ImportFrom):
            _record_pytest_mark_alias(node, names)
    return names


def _is_known_pytest_attribute(func: ast.expr, known: set[str]) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in known
    )


def _pytest_direct_call(node: ast.AST, aliases: set[str] | None = None) -> str | None:
    """Return the attribute of a direct ``pytest.<name>(...)`` call."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    known = aliases if aliases is not None else {"pytest"}
    if not isinstance(func, ast.Attribute):
        return None
    if not _is_known_pytest_attribute(func, known):
        return None
    # ``mark`` aliases reach ``mark.skip`` through the bare name; an
    # attribute call on a mark alias is a skip-mark invocation.
    return func.attr


def _module_level_skip_call(node: ast.AST, aliases: set[str] | None = None) -> str | None:
    """Return the name of a module-scope ``pytest`` skip call, if any."""
    name = _pytest_direct_call(node, aliases)
    if name == "importorskip":
        return name
    if name != "skip" or not isinstance(node, ast.Call):
        return None
    allow = any(
        keyword.arg == "allow_module_level"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in node.keywords
    )
    return name if allow else None


def _is_literal_pytest_name(value: ast.expr) -> bool:
    return isinstance(value, ast.Name) and value.id == "pytest"


def _is_pytest_mark_alias(value: ast.expr, known: set[str]) -> bool:
    return (
        isinstance(value, ast.Name)
        and value.id in known
        and not _is_literal_pytest_name(value)
    )


def _is_pytest_mark_attribute(value: ast.expr, known: set[str]) -> bool:
    return (
        isinstance(value, ast.Attribute)
        and value.attr == "mark"
        and isinstance(value.value, ast.Name)
        and value.value.id in known
    )


def _pytest_skip_mark(node: ast.AST, aliases: set[str] | None = None) -> str | None:
    """Return ``skip``/``skipif`` for a ``pytest.mark.<name>`` attribute."""
    if not isinstance(node, ast.Attribute) or node.attr not in _PYTEST_SKIP_MARKS:
        return None
    known = aliases if aliases is not None else {"pytest"}
    # ``from pytest import mark as m`` -> ``m.skip`` carries the mark directly.
    # The mark-name set overlaps the pytest-name set by design (``mark`` is
    # both the literal submodule name and a possible alias target); resolve
    # positionally: a bare ``<name>.skip`` where <name> was imported from
    # pytest is a mark, a ``pytest.mark.skip`` chain is doubly so.
    if _is_pytest_mark_alias(node.value, known):
        return node.attr
    if _is_pytest_mark_attribute(node.value, known):
        return node.attr
    return None


def _same_scope_bodies(node: ast.AST) -> list[list[ast.stmt]]:
    """Statement lists that stay in the same lexical scope.

    Definitions inside these blocks are the traversal blind spot: a walker
    that follows only ``body`` never reads an ``else``/``except``/``case``
    branch, even though its contents live at the same scope.
    """
    if isinstance(node, ast.If):
        return [node.body, node.orelse]
    if isinstance(node, ast.Try) or (_TRY_STAR is not None and isinstance(node, _TRY_STAR)):
        return [
            node.body,
            *(handler.body for handler in node.handlers),
            node.orelse,
            node.finalbody,
        ]
    if isinstance(node, ast.Match):
        return [case.body for case in node.cases]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [node.body]
    if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
        return [node.body, node.orelse]
    return []


def _is_globals_expr(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "globals"
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "globals"
    )


def _is_globals_pytestmark_write(target: ast.expr) -> bool:
    """True for ``globals()["pytestmark"] = ...`` (subscript into globals())."""
    if not isinstance(target, ast.Subscript):
        return False
    key = target.slice
    if not (isinstance(key, ast.Constant) and key.value == "pytestmark"):
        return False
    return _is_globals_expr(target.value)


def _inspect_skip_value(
    value: ast.expr,
    *,
    pytestmark: bool,
    aliases: set[str],
    reasons: list[str],
) -> None:
    for node in ast.walk(value):
        name = _module_level_skip_call(node, aliases)
        if name is not None:
            reasons.append(f"line {_node_lineno(node)}: module-level pytest.{name}()")
        if pytestmark:
            mark = _pytest_skip_mark(node, aliases)
            if mark is not None:
                reasons.append(
                    f"line {_node_lineno(node)}: pytestmark = pytest.mark.{mark}"
                )


def _is_globals_update_func(func: ast.expr) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "update"
        and isinstance(func.value, ast.Call)
        and isinstance(func.value.func, ast.Name)
        and func.value.func.id == "globals"
    )


def _globals_update_call(stmt: ast.stmt) -> ast.Call | None:
    if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
        return None
    call = stmt.value
    if not _is_globals_update_func(call.func):
        return None
    return call


def _scan_globals_update(
    stmt: ast.stmt, *, aliases: set[str], reasons: list[str]
) -> None:
    call = _globals_update_call(stmt)
    if call is None:
        return
    for keyword in call.keywords:
        if keyword.arg == "pytestmark":
            _inspect_skip_value(
                keyword.value, pytestmark=True, aliases=aliases, reasons=reasons
            )


def _assignment_targets(item: ast.Assign | ast.AnnAssign) -> list[ast.expr]:
    if isinstance(item, ast.Assign):
        return list(item.targets)
    return [item.target]


def _is_pytestmark_assignment(targets: list[ast.expr]) -> bool:
    named = any(
        isinstance(target, ast.Name) and target.id == "pytestmark"
        for target in targets
    )
    return named or any(_is_globals_pytestmark_write(target) for target in targets)


def _scan_skip_item(
    item: ast.stmt, *, aliases: set[str], reasons: list[str]
) -> None:
    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    if isinstance(item, (ast.Assign, ast.AnnAssign)) and item.value is not None:
        targets = _assignment_targets(item)
        _inspect_skip_value(
            item.value,
            pytestmark=_is_pytestmark_assignment(targets),
            aliases=aliases,
            reasons=reasons,
        )
    elif isinstance(item, ast.Expr):
        _inspect_skip_value(
            item.value, pytestmark=False, aliases=aliases, reasons=reasons
        )
        _scan_globals_update(item, aliases=aliases, reasons=reasons)


def _scan_skip_body(
    body: list[ast.stmt], *, aliases: set[str], reasons: list[str]
) -> None:
    for item in body:
        _scan_skip_item(item, aliases=aliases, reasons=reasons)
        for nested in _same_scope_bodies(item):
            _scan_skip_body(nested, aliases=aliases, reasons=reasons)


def _module_entry_skip_reasons(tree: ast.Module) -> list[str]:
    """Return module-scope skip constructs, one line-prefixed reason each.

    A module-scope skip suppresses every test in the module.  The JUnit gate
    only sees it when the guard fires on the host that produced the report, so
    a latent guard passes healthy CI unregistered.  Every site must therefore
    be registered in ``tools/ci/expected_skips.toml`` by
    ``test_every_module_entry_skip_is_registered``.  Function and class bodies
    are skipped: a skip there affects one test, which the manifest already
    covers through ordinary node ids.
    """
    reasons: list[str] = []
    aliases = _pytest_aliases(tree)

    def inspect_value(value: ast.expr, *, pytestmark: bool) -> None:
        _inspect_skip_value(
            value, pytestmark=pytestmark, aliases=aliases, reasons=reasons
        )

    def is_globals_pytestmark_write(target: ast.expr) -> bool:
        """True for ``globals()["pytestmark"] = ...`` (subscript into globals())."""
        return _is_globals_pytestmark_write(target)

    def scan_globals_update(stmt: ast.stmt) -> None:
        """Flag ``globals().update(pytestmark=...)`` / dict-literal writes."""
        _scan_globals_update(stmt, aliases=aliases, reasons=reasons)

    def scan_body(body: list[ast.stmt]) -> None:
        _scan_skip_body(body, aliases=aliases, reasons=reasons)

    scan_body(tree.body)
    return reasons


def _assignment_name_targets(node: ast.AST) -> list[ast.Name]:
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    else:
        return []
    return [target for target in targets if isinstance(target, ast.Name)]


def _is_none_constant(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _import_not_none_name(
    test: ast.expr, imported_names: set[str]
) -> str | None:
    if not isinstance(test, ast.Compare):
        return None
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.IsNot):
        return None
    if not _is_none_constant(test.comparators[0]):
        return None
    left = test.left
    if not isinstance(left, ast.Name) or left.id not in imported_names:
        return None
    return left.id


def _module_name_endswith_reason(test: ast.expr) -> str | None:
    if not isinstance(test, ast.Call) or not isinstance(test.func, ast.Attribute):
        return None
    if test.func.attr != "endswith":
        return None
    value = test.func.value
    if not isinstance(value, ast.Attribute) or value.attr != "__name__":
        return None
    return "assert <module>.__name__.endswith(...)"


def _imported_module_names(body: ast.AST) -> set[str]:
    imported_names: set[str] = set()
    for node in ast.walk(body):
        if (
            isinstance(node, (ast.Assign, ast.AnnAssign))
            and node.value is not None
            and _is_import_module_call(node.value)
        ):
            imported_names.update(
                target.id for target in _assignment_name_targets(node)
            )
    return imported_names


def _tautology_reasons(body: ast.AST) -> list[str]:
    """Return the unfalsifiable import assertions found in one test function."""
    imported_names = _imported_module_names(body)
    reasons: list[str] = []
    for node in ast.walk(body):
        if not isinstance(node, ast.Assert):
            continue
        test = node.test
        import_name = _import_not_none_name(test, imported_names)
        if import_name is not None:
            reasons.append(f"assert {import_name} is not None after import_module()")
            continue
        endswith_reason = _module_name_endswith_reason(test)
        if endswith_reason is not None:
            reasons.append(endswith_reason)
    return reasons


def _constant_assert_reasons(body: ast.AST) -> list[str]:
    """Return one reason per assertion that is true by construction."""
    reasons: list[str] = []
    for node in ast.walk(body):
        if isinstance(node, ast.Assert) and _is_always_true(node.test):
            reasons.append(f"line {node.lineno}: assert {ast.unparse(node.test)}")
    return reasons


def _defines_init(cls: ast.ClassDef) -> bool:
    return any(
        isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "__init__"
        for item in cls.body
    )


def _is_unittest_case(cls: ast.ClassDef, classmap: dict[str, ast.ClassDef]) -> bool | None:
    """Return whether ``cls`` derives from ``unittest.TestCase``.

    Bases defined in the same module are followed so that an intermediate
    project base class still counts.  ``None`` means the chain leaves the
    module: pytest may still collect the class, so the gate must not guess.
    """
    for base in cls.bases:
        text = ast.unparse(base)
        if "TestCase" in text:
            return True
        parent = classmap.get(text.split(".")[-1])
        if parent is None:
            return None
        resolved = _is_unittest_case(parent, classmap)
        if resolved is not False:
            return resolved
    return False


def _uncollectable_reason(
    *,
    classes: tuple[ast.ClassDef, ...],
    classmap: dict[str, ast.ClassDef],
    inside_function: bool,
    inside_conditional: bool,
) -> str | None:
    """Return why the gate refuses to count a function as collectable.

    Module-level ``test*`` functions, ``Test*`` classes without ``__init__``,
    and any ``unittest.TestCase`` subclass are collectable.  A definition in a
    control-flow block is reported conservatively: whether it binds a module
    attribute depends on which branch runs at import time, which static
    analysis cannot decide.
    """
    if inside_function:
        return "defined inside a function, so pytest never reaches it"
    if inside_conditional:
        return (
            "defined inside a conditional/with/try block, so collection "
            "depends on the branch executing at import time"
        )
    for cls in classes:
        unittest_style = _is_unittest_case(cls, classmap)
        if unittest_style is not False:
            continue
        if not cls.name.startswith("Test"):
            return f"class {cls.name!r} is not a pytest test class (name must start with 'Test')"
        if _defines_init(cls):
            return f"class {cls.name!r} defines __init__, so pytest cannot instantiate it"
    return None


def _iter_test_functions(tree: ast.Module):
    """Yield ``(qualname, node, uncollectable_reason)`` for test-prefixed functions.

    Every function whose name starts with ``test`` is yielded, whether or not
    pytest would collect it, so the gate can report the ones that would never
    run.  ``qualname`` is module-relative and stable across class nesting.

    The traversal follows ``else``/``except``/``case``/``finally`` branches,
    not just happy-path bodies: a test hidden in one of those branches is
    just as uncollectable, and a walker blind to them leaves vacuous tests
    invisible to every rule above.  ``tree`` is the caller's shared parse.
    """
    classmap = {
        node.name: node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
    }

    def walk(
        body: list[ast.stmt],
        *,
        prefix: str,
        classes: tuple[ast.ClassDef, ...],
        inside_function: bool,
        inside_conditional: bool,
    ):
        for item in body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if item.name.startswith("test"):
                    reason = _uncollectable_reason(
                        classes=classes,
                        classmap=classmap,
                        inside_function=inside_function,
                        inside_conditional=inside_conditional,
                    )
                    yield f"{prefix}{item.name}", item, reason
                yield from walk(
                    item.body,
                    prefix=f"{prefix}{item.name}.",
                    classes=classes,
                    inside_function=True,
                    inside_conditional=False,
                )
            elif isinstance(item, ast.ClassDef):
                yield from walk(
                    item.body,
                    prefix=f"{prefix}{item.name}.",
                    classes=(*classes, item),
                    inside_function=inside_function,
                    inside_conditional=inside_conditional,
                )
            else:
                for branch in _same_scope_bodies(item):
                    yield from walk(
                        branch,
                        prefix=prefix,
                        classes=classes,
                        inside_function=inside_function,
                        inside_conditional=True,
                    )

    yield from walk(
        tree.body,
        prefix="",
        classes=(),
        inside_function=False,
        inside_conditional=False,
    )


def _iter_modules(root: Path):
    """Every Python module under the scan roots, collected or not.

    Not just ``test_*.py``: a ``*_cases.py`` module re-exported by a wrapper
    runs its tests, so its assertions must be scanned too.  Otherwise the gate
    is blind to the largest test modules in the tree.

    Exclusion is judged on the path *relative* to ``root``, so a checkout that
    happens to live under a directory called ``fixtures`` still scans
    everything.
    """
    roots = SCAN_ROOTS if root == REPO_ROOT else (root,)
    seen: set[Path] = set()
    for scan_root in roots:
        if not scan_root.exists():
            continue
        candidates = (
            [scan_root] if scan_root.is_file() else sorted(scan_root.rglob("*.py"))
        )
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            if EXCLUDED_DIRS & set(path.relative_to(root).parts):
                continue
            yield path


def _is_globals_write(target: ast.expr) -> bool:
    """Return whether ``target`` writes into the module namespace.

    Both ``globals()[name] = ...`` and ``globals().update(...)``-style writes
    go through a ``globals()`` call; a plain ``globals`` name is accepted too
    so an aliased ``g = globals()`` spelling is not silently ignored.
    """
    if not isinstance(target, ast.Subscript):
        return False
    container = target.value
    if isinstance(container, ast.Name):
        return container.id == "globals"
    return (
        isinstance(container, ast.Call)
        and isinstance(container.func, ast.Name)
        and container.func.id == "globals"
    )


def _module_dotted(path: Path, root: Path) -> str:
    """Dotted module name for *path* relative to *root* (``pkg.sub.mod``)."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = path
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _package_parts_for_import(importing_path: Path, root: Path) -> list[str]:
    importing = _module_dotted(importing_path, root)
    parts = importing.split(".") if importing else []
    if importing_path.name == "__init__.py":
        return parts
    return parts[:-1]


def _resolve_import_module(
    importing_path: Path, root: Path, module: str | None, level: int
) -> str:
    """Resolve an ``ImportFrom`` to an absolute dotted name.

    Relative imports resolve against the importing file's package; absolute
    imports are taken as written.  ``__init__.py`` files are their package.
    """
    base = (module or "").strip(".")
    if level <= 0:
        return base
    package = _package_parts_for_import(importing_path, root)
    keep = len(package) - (level - 1)
    if keep <= 0:
        return base
    head = ".".join(package[:keep])
    if head and base:
        return f"{head}.{base}"
    return head or base


def _record_submodule_import(
    alias: ast.alias,
    importing_path: Path,
    root: Path,
    level: int,
    bindings: dict[str, str],
) -> bool:
    if level <= 0:
        return False
    bindings[alias.asname or alias.name] = _resolve_import_module(
        importing_path, root, alias.name, level
    )
    return True


def _record_import_from_alias(
    alias: ast.alias,
    node: ast.ImportFrom,
    *,
    resolved: str,
    importing_path: Path,
    root: Path,
    bindings: dict[str, str],
    modules: set[str],
) -> None:
    if alias.name == "*":
        if resolved:
            modules.add(resolved)
        return
    binding = alias.asname or alias.name
    if node.module is None and node.level:
        _record_submodule_import(
            alias, importing_path, root, node.level, bindings
        )
        return
    if not resolved:
        return
    bindings[binding] = resolved
    if alias.name.startswith(("Test", "test")):
        modules.add(resolved)


def _record_import_from_node(
    node: ast.ImportFrom,
    importing_path: Path,
    root: Path,
    bindings: dict[str, str],
    modules: set[str],
) -> None:
    resolved = _resolve_import_module(importing_path, root, node.module, node.level)
    for alias in node.names:
        _record_import_from_alias(
            alias,
            node,
            resolved=resolved,
            importing_path=importing_path,
            root=root,
            bindings=bindings,
            modules=modules,
        )


def _record_import_node(node: ast.Import, bindings: dict[str, str]) -> None:
    for alias in node.names:
        if alias.asname:
            bindings[alias.asname] = alias.name
        # ``import pkg.cases`` without alias binds ``pkg`` only.


def _globals_getattr_base(value: ast.expr) -> str | None:
    if not isinstance(value, ast.Call):
        return None
    func = value.func
    if not isinstance(func, ast.Name) or func.id != "getattr":
        return None
    if not value.args:
        return None
    first = value.args[0]
    if not isinstance(first, ast.Name):
        return None
    return first.id


def _record_globals_getattr_reexport(
    node: ast.Assign, bindings: dict[str, str], modules: set[str]
) -> None:
    if not any(_is_globals_write(target) for target in node.targets):
        return
    base = _globals_getattr_base(node.value)
    if base is None:
        return
    target = bindings.get(base)
    if target:
        modules.add(target)


def _is_globals_call(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "globals"
        and not node.args
        and not node.keywords
    )


def _is_case_wrapper_export(func: ast.expr, bindings: dict[str, str]) -> bool:
    if not isinstance(func, ast.Name) or func.id != "export_cases":
        return False
    helper = bindings.get(func.id) or ""
    return helper.split(".")[-1] == "_case_wrapper"


def _export_cases_target(args: list[ast.expr]) -> ast.Name | None:
    if len(args) < 2 or not _is_globals_call(args[0]):
        return None
    cases_arg = args[1]
    return cases_arg if isinstance(cases_arg, ast.Name) else None


def _record_export_cases_reexport(
    node: ast.Call, bindings: dict[str, str], modules: set[str]
) -> None:
    if not _is_case_wrapper_export(node.func, bindings):
        return
    cases_arg = _export_cases_target(node.args)
    if cases_arg is None:
        return
    target = bindings.get(cases_arg.id)
    if target:
        modules.add(target)


def _reexported_modules(
    tree: ast.Module, importing_path: Path, root: Path
) -> set[str]:
    """Return dotted module names whose tests this module actually re-exports.

    Importing a module is not enough: pytest collects the ``Test*``/``test_*``
    names bound in *this* module's namespace.  ``from . import cases as
    _cases`` alone binds ``_cases`` and collects nothing, which is why the
    reachability edge must be a re-export -- either ``from .cases import
    TestThing`` or the ``globals()[_name] = getattr(_cases, _name)`` loop every
    wrapper in this tree uses.  ``from pkg.cases import *`` with a permissive
    ``__all__`` also re-exports (pytest collects star-imported ``Test*``
    names); keyed by dotted path so same-stem siblings cannot vouch for
    each other.
    """
    bindings: dict[str, str] = {}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            _record_import_from_node(
                node, importing_path, root, bindings, modules
            )
        elif isinstance(node, ast.Import):
            _record_import_node(node, bindings)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            _record_globals_getattr_reexport(node, bindings, modules)
        elif isinstance(node, ast.Call):
            _record_export_cases_reexport(node, bindings, modules)
    return modules


def _defines_tests(tree: ast.Module) -> int:
    """Count the test functions pytest could collect from this module."""
    count = 0
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test"):
                count += 1
        elif isinstance(node, ast.ClassDef):
            count += sum(
                1
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name.startswith("test")
            )
    return count


def _parse_orphan_trees(root: Path) -> dict[Path, ast.Module]:
    trees: dict[Path, ast.Module] = {}
    for path in _iter_modules(root):
        try:
            trees[path] = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
    return trees


def _reachable_module_names(
    trees: dict[Path, ast.Module],
    root: Path,
    dotted: dict[Path, str],
    known: set[str],
) -> set[str]:
    reachable: set[str] = {
        dotted[path] for path in trees if path.name.startswith("test_")
    }
    frontier = set(reachable)
    while frontier:
        discovered: set[str] = set()
        for path, tree in trees.items():
            if dotted[path] not in frontier:
                continue
            discovered |= _reexported_modules(tree, path, root) & known
        discovered -= reachable
        reachable |= discovered
        frontier = discovered
    return reachable


def _orphaned_test_modules(
    root: Path, trees: dict[Path, ast.Module] | None = None
) -> dict[str, int]:
    """Modules that define tests but that pytest will never import.

    ``trees`` lets ``_scan_cached`` share the parse it already performed; on
    its own this parses the scan roots and skips unreadable modules.
    Reachability is keyed by dotted module path: two ``helpers_cases.py``
    files in different packages are different modules, and a wrapper
    re-exporting one must not vouch for the other.
    """
    if trees is None:
        trees = _parse_orphan_trees(root)
    dotted = {path: _module_dotted(path, root) for path in trees}
    known = set(dotted.values())
    reachable = _reachable_module_names(trees, root, dotted, known)
    orphaned: dict[str, int] = {}
    for path, tree in trees.items():
        if path.name.startswith("test_") or dotted[path] in reachable:
            continue
        defined = _defines_tests(tree)
        if defined:
            orphaned[path.relative_to(root).as_posix()] = defined
    return orphaned



def _own_nodes(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST]:
    """Nodes in *func*'s own body, excluding nested def/class/lambda bodies."""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        out.append(node)
        stack.extend(
            child
            for child in ast.iter_child_nodes(node)
            if not isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            )
        )
    return out


def _call_name(node: ast.AST) -> str | None:
    """Bare callee name for a ``Call`` (attribute or name), else ``None``."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


# unittest assertion methods that only build a context manager unless given a
# callable.  The value is how many positional arguments precede the optional
# callable (expected exception/warning, then optional regex).  The
# context-manager-only methods below have no callable slot at all, so their
# arguments never make a bare call assert.
_UNITTEST_CONTEXT_MANAGER_ASSERTS = {
    "assertRaises": 1,
    "assertRaisesRegex": 2,
    "assertWarns": 1,
    "assertWarnsRegex": 2,
}
_UNITTEST_CONTEXT_MANAGER_ONLY = frozenset({"assertLogs", "assertNoLogs"})


def _assignment_pairs(
    node: ast.AST,
) -> list[tuple[ast.Name, ast.expr | None]]:
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        return []
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [
        (target, node.value) for target in targets if isinstance(target, ast.Name)
    ]


def _literal_sequence_length(value: ast.expr | None) -> int | None:
    if not isinstance(value, (ast.Tuple, ast.List)):
        return None
    if any(isinstance(elt, ast.Starred) for elt in value.elts):
        return None
    return len(value.elts)


def _local_tuple_lengths(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, int]:
    """Lengths of unambiguously assigned tuple/list locals in *func*.

    A splatted argument such as ``assertRaisesRegex(*facts)`` is only
    checkable when ``facts`` has a single literal tuple/list binding in the
    function.  Rebound or non-literal names stay unknown so the gate does not
    guess; a known short binding is caught instead of being trusted as an
    indeterminate splat.
    """
    lengths: dict[str, int | None] = {}
    for node in _own_nodes(func):
        for target, value in _assignment_pairs(node):
            length = _literal_sequence_length(value)
            if target.id in lengths:
                lengths[target.id] = None
            else:
                lengths[target.id] = length
    return {
        name: length
        for name, length in lengths.items()
        if length is not None
    }


def _starred_arg_length(arg: ast.Starred, known: dict[str, int]) -> int | None:
    value = arg.value
    if not isinstance(value, ast.Name) or value.id not in known:
        return None
    return known[value.id]


def _supplied_args_exceed(
    node: ast.Call, expected_args: int, known: dict[str, int]
) -> bool:
    supplied = 0
    for arg in node.args:
        if isinstance(arg, ast.Starred):
            length = _starred_arg_length(arg, known)
            if length is None:
                return True
            supplied += length
        else:
            supplied += 1
        if supplied > expected_args:
            return True
    return False


def _bare_call_asserts(
    node: ast.Call,
    local_tuple_lengths: dict[str, int] | None = None,
) -> bool:
    """True when an ``assert*`` attribute call asserts without ``with``.

    ``unittest``'s ``assertRaises``/``assertRaisesRegex``/``assertWarns``/
    ``assertWarnsRegex`` only return a context manager unless a callable is
    supplied positionally (``callable=`` is rejected by unittest), so a bare
    ``self.assertRaises(ValueError)`` asserts nothing.  ``assertLogs`` and
    ``assertNoLogs`` are context-manager-only whatever their arguments, so
    even ``self.assertLogs("pkg")`` asserts nothing bare.  A splatted
    argument after the expected exception/warning counts as a callable slot,
    and a splat covering the expected slots themselves
    (``assertRaises(*facts)``) is resolved when the local literal tuple length
    is known; an unknown splat stays indeterminate rather than vacuous.
    """
    name = _call_name(node)
    if name in _UNITTEST_CONTEXT_MANAGER_ONLY:
        return False
    expected_args = _UNITTEST_CONTEXT_MANAGER_ASSERTS.get(name or "")
    if expected_args is None:
        return True
    return _supplied_args_exceed(node, expected_args, local_tuple_lengths or {})


def _is_assert_call(
    node: ast.Call,
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
    local_tuple_lengths: dict[str, int],
) -> bool:
    name = _call_name(node)
    if name == "fail":
        return True
    if name is None or not name.startswith("assert"):
        return False
    if not isinstance(node.func, ast.Attribute):
        return False
    if name in by_name:
        return False
    return _bare_call_asserts(node, local_tuple_lengths)


def _is_assert_context_expr(
    expr: ast.expr,
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
) -> bool:
    name = _call_name(expr)
    if name is None or not name.startswith("assert"):
        return False
    if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Attribute):
        return False
    return name not in by_name


def _with_context_asserts(
    node: ast.With | ast.AsyncWith,
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
) -> bool:
    for item in node.items:
        expr = item.context_expr
        if _call_name(expr) in {"raises", "warns"}:
            return True
        if _is_assert_context_expr(expr, by_name):
            return True
    return False


def _asserts_directly(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
) -> bool:
    """True when *func* itself contains an assertion that can fail.

    A name is not an assertion.  ``pytest.raises(...)`` as a bare statement
    only builds a context manager -- it asserts nothing until ``with`` enters
    it -- and a call to a no-op helper called ``assert_ok`` proves nothing
    either.  ``x.assert*()`` methods (unittest, mock, numpy.testing) do raise
    on failure, except unittest's ``assertRaises``/``assertWarns`` family,
    which without a callable also only builds a context manager, and
    ``assertLogs``/``assertNoLogs``, which are context-manager-only however
    they are called; a bare ``assert*`` helper is trusted only when the
    transitive resolution below reaches a real assertion in its body.
    """
    local_tuple_lengths = _local_tuple_lengths(func)
    for node in _own_nodes(func):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call) and _is_assert_call(
            node, by_name, local_tuple_lengths
        ):
            return True
        if isinstance(node, (ast.With, ast.AsyncWith)) and _with_context_asserts(
            node, by_name
        ):
            return True
    return False


def _call_target_helpers(
    node: ast.AST,
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    if not isinstance(node, ast.Call):
        return []
    name = _call_name(node)
    if name is None:
        return []
    return [helper for helper in by_name.get(name, ()) if helper is not func]


def _asserts_transitively(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
    seen: frozenset[ast.FunctionDef | ast.AsyncFunctionDef],
) -> bool:
    """True when *func* or any helper it calls (transitively) asserts."""
    if func in seen:
        return False
    seen = seen | {func}
    if _asserts_directly(func, by_name):
        return True
    for node in _own_nodes(func):
        for helper in _call_target_helpers(node, by_name, func):
            if _asserts_transitively(helper, by_name, seen):
                return True
    return False


def _own_import_module_names(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> set[str]:
    imported_names: set[str] = set()
    for node in _own_nodes(func):
        if (
            isinstance(node, (ast.Assign, ast.AnnAssign))
            and node.value is not None
            and _is_import_module_call(node.value)
        ):
            imported_names.update(
                target.id for target in _assignment_name_targets(node)
            )
    return imported_names


def _self_call_method(node: ast.Call) -> str | None:
    func_node = node.func
    if not isinstance(func_node, ast.Attribute):
        return None
    if not isinstance(func_node.value, ast.Name) or func_node.value.id != "self":
        return None
    return func_node.attr


def _assert_true_vacuity_reason(
    node: ast.Call, arg: ast.expr
) -> str | None:
    if _is_callable_call(arg):
        return f"line {node.lineno}: self.assertTrue(callable(...))"
    if isinstance(arg, ast.Constant) and bool(arg.value):
        return f"line {node.lineno}: self.assertTrue({ast.unparse(arg)})"
    return None


def _assert_is_not_none_vacuity_reason(
    node: ast.Call, arg: ast.expr, imported_names: set[str]
) -> str | None:
    if isinstance(arg, ast.Name):
        if arg.id in imported_names:
            return (
                f"line {node.lineno}: self.assertIsNotNone({arg.id}) "
                "after import_module()"
            )
        return None
    if isinstance(arg, ast.Constant) and arg.value is not None:
        return f"line {node.lineno}: self.assertIsNotNone(constant)"
    return None


def _unittest_vacuity_for_call(
    node: ast.Call, imported_names: set[str]
) -> str | None:
    method = _self_call_method(node)
    if method == "assertTrue" and node.args:
        return _assert_true_vacuity_reason(node, node.args[0])
    if method == "assertIsNotNone" and node.args:
        return _assert_is_not_none_vacuity_reason(
            node, node.args[0], imported_names
        )
    return None


def _unittest_vacuity_reasons(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[str]:
    """Rule 9: vacuous ``self.assert*`` spellings in one function body."""
    imported_names = _own_import_module_names(func)
    reasons: list[str] = []
    for node in _own_nodes(func):
        if not isinstance(node, ast.Call):
            continue
        reason = _unittest_vacuity_for_call(node, imported_names)
        if reason is not None:
            reasons.append(reason)
    return reasons


def _has_no_assertion(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    all_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef],
) -> str | None:
    """Rule 8 verdict for one test, or ``None`` when it asserts something."""
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for fn in all_funcs:
        by_name.setdefault(fn.name, []).append(fn)
    if _asserts_transitively(func, by_name, frozenset()):
        return None
    return (
        "test has no assertion (no assert, pytest.raises/warns, assert* call, "
        "or assertion-bearing helper call): it cannot fail when the code "
        "under test is emptied -- add a behavioural assertion or delete it"
    )


def scan(root: Path = REPO_ROOT) -> ScanResult:
    """Return what the gate knows about the tree rooted at ``root``."""
    cached = _scan_cached(root)
    return ScanResult(
        dict(cached.callable_only),
        {key: list(value) for key, value in cached.tautologies.items()},
        {key: list(value) for key, value in cached.constants.items()},
        dict(cached.uncollectable),
        {key: list(value) for key, value in cached.callable_asserts.items()},
        dict(cached.orphaned),
        {key: list(value) for key, value in cached.module_entry_skips.items()},
        dict(cached.no_assertion or {}),
        dict(cached.scan_failures or {}),
    )


def _parse_scan_modules(
    paths: list[Path], root: Path, scan_failures: dict[str, str]
) -> dict[Path, ast.Module]:
    trees: dict[Path, ast.Module] = {}
    for path in paths:
        try:
            trees[path] = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError) as exc:
            # Fail closed, naming the file: a module this interpreter cannot
            # parse (e.g. 3.12+ syntax under CI's 3.11) would otherwise crash
            # the whole gate with a scanner traceback instead of a finding.
            scan_failures[path.relative_to(root).as_posix()] = (
                f"{type(exc).__name__}: {exc}"
            )
    return trees


def _callable_assert_lines(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[str]:
    asserts: list[ast.Assert] = [
        node for node in _own_nodes(func) if isinstance(node, ast.Assert)
    ]
    return [
        f"line {node.lineno}: {ast.unparse(node.test)}"
        for node in asserts
        if _is_callable_assert(node)
    ]


def _scan_function_rules(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    fn_id: str,
    callable_asserts: dict[str, list[str]],
    tautologies: dict[str, list[str]],
    constants: dict[str, list[str]],
) -> None:
    per_assert = _callable_assert_lines(func)
    if per_assert:
        callable_asserts.setdefault(fn_id, []).extend(sorted(per_assert))
    reasons = _tautology_reasons(func)
    if reasons:
        tautologies.setdefault(fn_id, []).extend(reasons)
    constant_reasons = _constant_assert_reasons(func)
    if constant_reasons:
        constants.setdefault(fn_id, []).extend(constant_reasons)
    vacuity = _unittest_vacuity_reasons(func)
    if vacuity:
        constants.setdefault(fn_id, []).extend(vacuity)


def _scan_module_functions(
    all_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef],
    module: str,
    tree: ast.Module,
    callable_asserts: dict[str, list[str]],
    tautologies: dict[str, list[str]],
    constants: dict[str, list[str]],
) -> None:
    # Rules 2-4/9 are per-assertion: scan *every* function in the module,
    # not a reachability subset.  A hop-limited expansion (the earlier
    # 2-3 hop ``_reachable_functions``) still lets a deeper helper hide
    # ``assert callable(x)`` from the gate; the assignment is "scan all
    # module functions".  Census at widening: zero additional violations
    # tree-wide (the one live helper violation had been fixed), so the
    # wider scan costs nothing today and cannot silently regain a hole.
    # Reachability is retained only for the rule-8 excuse
    # (``_has_no_assertion``), where call precision matters.
    for func in all_funcs:
        fn_id = f"{module}.{_qualname_for(tree, func)}"
        _scan_function_rules(
            func, fn_id, callable_asserts, tautologies, constants
        )


def _callable_only_assertion_count(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> int | None:
    asserts: list[ast.Assert] = [
        node for node in ast.walk(func) if isinstance(node, ast.Assert)
    ]
    if asserts and all(_is_callable_assert(node) for node in asserts):
        return len(asserts)
    return None


def _scan_test_row(
    qualname: str,
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    uncollectable_reason: str | None,
    *,
    module: str,
    all_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef],
    uncollectable: dict[str, str],
    callable_only: dict[str, int],
    no_assertion: dict[str, str],
) -> None:
    test_id = f"{module}.{qualname}"
    if uncollectable_reason is not None:
        uncollectable[test_id] = uncollectable_reason
    callable_only_count = _callable_only_assertion_count(func)
    if callable_only_count is not None:
        callable_only[test_id] = callable_only_count
    verdict = _has_no_assertion(func, all_funcs)
    if verdict is not None:
        no_assertion[test_id] = verdict


def _scan_module_tests(
    test_rows: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, str | None]],
    module: str,
    all_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef],
    uncollectable: dict[str, str],
    callable_only: dict[str, int],
    no_assertion: dict[str, str],
) -> None:
    for qualname, func, uncollectable_reason in test_rows:
        _scan_test_row(
            qualname,
            func,
            uncollectable_reason,
            module=module,
            all_funcs=all_funcs,
            uncollectable=uncollectable,
            callable_only=callable_only,
            no_assertion=no_assertion,
        )


def _scan_module_tree(
    tree: ast.Module,
    module: str,
    *,
    callable_only: dict[str, int],
    tautologies: dict[str, list[str]],
    constants: dict[str, list[str]],
    uncollectable: dict[str, str],
    callable_asserts: dict[str, list[str]],
    module_entry_skips: dict[str, list[str]],
    no_assertion: dict[str, str],
) -> None:
    entry_skips = _module_entry_skip_reasons(tree)
    if entry_skips:
        module_entry_skips[module] = entry_skips
    all_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    test_rows = list(_iter_test_functions(tree))
    _scan_module_functions(
        all_funcs, module, tree, callable_asserts, tautologies, constants
    )
    _scan_module_tests(
        test_rows, module, all_funcs, uncollectable, callable_only, no_assertion
    )


@functools.lru_cache(maxsize=8)
def _scan_cached(root: Path) -> ScanResult:
    callable_only: dict[str, int] = {}
    tautologies: dict[str, list[str]] = {}
    constants: dict[str, list[str]] = {}
    uncollectable: dict[str, str] = {}
    callable_asserts: dict[str, list[str]] = {}
    module_entry_skips: dict[str, list[str]] = {}
    no_assertion: dict[str, str] = {}
    scan_failures: dict[str, str] = {}
    paths = list(_iter_modules(root))
    if root == REPO_ROOT:
        assert len(paths) >= MIN_SCANNED_MODULES, (
            f"the gate found only {len(paths)} test modules under {REPO_ROOT}; "
            "its scan roots or exclusions no longer match the suite, so every "
            "rule below would pass without scanning anything"
        )
    trees = _parse_scan_modules(paths, root, scan_failures)
    for path, tree in trees.items():
        module = path.relative_to(root).as_posix().removesuffix(".py").replace("/", ".")
        _scan_module_tree(
            tree,
            module,
            callable_only=callable_only,
            tautologies=tautologies,
            constants=constants,
            uncollectable=uncollectable,
            callable_asserts=callable_asserts,
            module_entry_skips=module_entry_skips,
            no_assertion=no_assertion,
        )
    return ScanResult(
        callable_only,
        tautologies,
        constants,
        uncollectable,
        callable_asserts,
        _orphaned_test_modules(root, trees),
        module_entry_skips,
        no_assertion,
        scan_failures,
    )


def _consider_qualname(
    item: ast.FunctionDef | ast.AsyncFunctionDef,
    prefix: str,
    target: ast.FunctionDef | ast.AsyncFunctionDef,
    best: tuple[int, str],
    end_lineno_fn: Callable[[ast.AST], int],
) -> tuple[int, str]:
    if item is not target:
        return best
    qual = f"{prefix}{item.name}"
    span = end_lineno_fn(item) - item.lineno
    if span < best[0]:
        return (span, qual)
    return best


def _walk_qualname_nodes(
    body: list[ast.stmt],
    prefix: str,
    target: ast.FunctionDef | ast.AsyncFunctionDef,
    best: tuple[int, str],
    end_lineno_fn: Callable[[ast.AST], int],
) -> tuple[int, str]:
    for item in body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            best = _consider_qualname(
                item, prefix, target, best, end_lineno_fn
            )
            best = _walk_qualname_nodes(
                item.body,
                f"{prefix}{item.name}.",
                target,
                best,
                end_lineno_fn,
            )
        elif isinstance(item, ast.ClassDef):
            best = _walk_qualname_nodes(
                item.body,
                f"{prefix}{item.name}.",
                target,
                best,
                end_lineno_fn,
            )
    return best


def _node_lineno(node: ast.AST) -> int:
    lineno = getattr(node, "lineno", 0)
    return lineno if isinstance(lineno, int) else 0


def _qualname_for(
    tree: ast.Module, target: ast.FunctionDef | ast.AsyncFunctionDef
) -> str:
    """Module-relative qualname for *target* (class nesting preserved)."""
    best: tuple[int, str] = (10**9, target.name)

    def walk(body: list[ast.stmt], prefix: str) -> None:
        nonlocal best
        best = _walk_qualname_nodes(
            body, prefix, target, best, end_lineno
        )

    def end_lineno(node: ast.AST) -> int:
        return max(
            (_node_lineno(child) for child in ast.walk(node)),
            default=_node_lineno(node),
        )

    walk(tree.body, "")
    return best[1]


def test_no_callable_only_tests() -> None:
    found = scan().callable_only

    assert not found, (
        "these test functions assert only that an object is callable, so they "
        "cannot fail when the code is emptied. Assert on behaviour (output, "
        "returned payload, raised error) instead, or delete the test:\n  "
        + "\n  ".join(f"{test_id} ({count} assertions)" for test_id, count in sorted(found.items()))
    )


def test_no_always_true_assertions() -> None:
    found = scan().constants

    assert not found, (
        "these assertions are true by construction, so they can never fail:\n  "
        + "\n  ".join(f"{test_id}: {'; '.join(reasons)}" for test_id, reasons in sorted(found.items()))
    )


def test_no_unfalsifiable_tautologies() -> None:
    found = scan().tautologies

    assert not found, (
        "unfalsifiable assertions (import_module raises, so `is not None` and "
        "`__name__.endswith` can never fail):\n  "
        + "\n  ".join(f"{test_id}: {'; '.join(reasons)}" for test_id, reasons in sorted(found.items()))
    )


def test_no_callable_assertions() -> None:
    """No test may assert that a name is callable — not even inside a real test.

    ``assert callable(x)`` cannot fail for any object the module could
    plausibly export (a class, a function, a partial, a builtin), so it never
    catches a consumer-visible bug.  It is a rubber stamp whether it is the
    only assertion in a test or the sixteenth of seventeen: the whole-function
    rule above is disabled by a single unrelated assertion, which is how 49 of
    these survived the first pass.  Assert the behaviour instead, or delete the
    line if the surrounding assertions already cover it.
    """
    found = scan().callable_asserts

    assert not found, (
        "these assertions only check that a name is callable, so they cannot "
        "fail when the code is emptied. Assert on behaviour (output, returned "
        "payload, raised error, identity of the wired function) instead:\n  "
        + "\n  ".join(
            f"{test_id}: {'; '.join(reasons)}"
            for test_id, reasons in sorted(found.items())
        )
    )


def test_every_test_function_can_run() -> None:
    found = scan().uncollectable

    assert not found, (
        "the gate cannot prove pytest will collect these test functions, so "
        "their assertions may never run (a definition in an executed branch "
        "can be collected; one in an unexecuted branch cannot). Move each one "
        "to module level (or into a Test* class), or delete it:\n  "
        + "\n  ".join(f"{test_id}: {reason}" for test_id, reason in sorted(found.items()))
    )


def test_no_orphaned_test_modules() -> None:
    """A module that defines tests must be reachable from a collected module.

    pytest imports only ``test_*.py``.  A ``*_cases.py`` module with no
    ``test_*.py`` wrapper defines tests that never run, which reads as coverage
    while proving nothing.  Five such modules (74 tests) were sitting in
    ``amussis/tests/review`` before this rule existed.
    """
    found = scan().orphaned

    assert not found, (
        "these modules define tests that pytest will never import, because no "
        "test_*.py module imports them. Add a wrapper that re-exports the "
        "tests, or delete the module:\n  "
        + "\n  ".join(
            f"{module} ({count} tests)" for module, count in sorted(found.items())
        )
    )

def test_no_zero_assertion_tests() -> None:
    found = scan().no_assertion or {}

    assert not found, (
        "these tests assert nothing (no assert, pytest.raises/warns, assert* "
        "call, or assertion-bearing helper call), so they cannot fail when "
        "the code under test is emptied. Add a behavioural assertion or "
        "delete the test:\n  "
        + "\n  ".join(f"{test_id}: {reason}" for test_id, reason in sorted(found.items()))
    )


def test_no_scan_failures() -> None:
    """An unparseable module fails the gate by name, never a scanner crash."""
    found = scan().scan_failures or {}

    assert not found, (
        "these modules could not be parsed by this interpreter, so none of "
        "the rules above scanned them:\n  "
        + "\n  ".join(f"{path}: {reason}" for path, reason in sorted(found.items()))
    )


def test_every_module_entry_is_actually_a_module_skip() -> None:
    """Reverse of registration: a module entry must name a real module skip.

    A ``module =`` entry whose static skip is actually per-test (e.g. an
    ``importorskip`` inside a test body) blankets every present and future
    skip in that module without review.  This direction asserts registered
    module entries each correspond to a scanned module-scope construct.
    """
    from amussis.tests.ci import skip_manifest as sm

    registered = {
        entry.key
        for entry in sm.load_manifest(REPO_ROOT / "tools" / "ci" / "expected_skips.toml")
        if entry.is_module
    }
    found = set(scan().module_entry_skips)
    stale = sorted(registered - found)
    assert not stale, (
        "these module entries in tools/ci/expected_skips.toml have no module-scope "
        "skip construct in the tree, so they pre-approve every future skip "
        "in the module:\n  " + "\n  ".join(stale)
    )


def test_every_module_entry_skip_is_registered() -> None:
    """A module-level skip must be a reviewed manifest entry, not a silent one.

    The JUnit gate only sees a module-scope skip when its guard fires on that
    host: ``test_ci_contracts`` skips via ``pytest.importorskip("yaml")`` and
    on CI PyYAML is installed, so the guard is silent there and an
    unregistered one would merge unreviewed.  Registration is the review
    surface; this static check enforces it without needing a deficient host.
    """
    from amussis.tests.ci import skip_manifest as sm

    registered = {
        entry.key
        for entry in sm.load_manifest(REPO_ROOT / "tools" / "ci" / "expected_skips.toml")
        if entry.is_module
    }
    found = scan().module_entry_skips
    unregistered = sorted(set(found) - registered)
    assert not unregistered, (
        "these modules skip at module scope but are not registered in "
        "tools/ci/expected_skips.toml, so on a host whose dependencies are missing "
        "the whole module deselects itself in silence (the JUnit gate cannot "
        "see a collection abort). Add a module = entry with the matching "
        "condition:\n  "
        + "\n  ".join(
            f"{module}: {'; '.join(found[module])}" for module in unregistered
        )
    )


def test_the_gate_flags_a_vacuous_test_it_has_never_seen(tmp_path: Path) -> None:
    """Proof the scanner works: a fresh callable-only test is caught."""
    probe = tmp_path / "test_probe_vacuous.py"
    probe.write_text(
        "import os\n"
        "\n"
        "def test_thing_is_callable():\n"
        "    assert callable(os.path.join)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.callable_only == {"test_probe_vacuous.test_thing_is_callable": 1}


def test_the_gate_flags_a_vacuous_assertion_hidden_by_a_real_one(tmp_path: Path) -> None:
    """One real assertion must not buy amnesty for the vacuous ones.

    This is the hole the whole-function verdict left open: a single
    `isinstance` made sixteen `assert callable(...)` lines invisible.
    """
    probe = tmp_path / "test_probe_mixed.py"
    probe.write_text(
        "import os\n"
        "\n"
        "def test_mixed():\n"
        "    assert isinstance(os.sep, str)\n"
        "    assert callable(os.path.join)\n"
        "    assert callable(os.path.exists)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.callable_only == {}
    assert result.callable_asserts == {
        "test_probe_mixed.test_mixed": [
            "line 5: callable(os.path.join)",
            "line 6: callable(os.path.exists)",
        ]
    }


def test_the_gate_flags_an_always_true_assertion(tmp_path: Path) -> None:
    probe = tmp_path / "test_probe_constant.py"
    probe.write_text(
        "def test_smoke():\n"
        "    print('nothing is verified')\n"
        "    assert True\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.constants == {"test_probe_constant.test_smoke": ["line 3: assert True"]}


def test_the_gate_flags_a_test_pytest_would_never_run(tmp_path: Path) -> None:
    probe = tmp_path / "test_probe_uncollectable.py"
    probe.write_text(
        "def test_outer():\n"
        "    def test_nested():\n"
        "        assert 1 == 1\n"
        "\n"
        "class NotATest:\n"
        "    def test_in_plain_class(self):\n"
        "        assert 1 == 1\n"
        "\n"
        "class TestWithInit:\n"
        "    def __init__(self):\n"
        "        pass\n"
        "\n"
        "    def test_in_init_class(self):\n"
        "        assert 1 == 1\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert set(result.uncollectable) == {
        "test_probe_uncollectable.test_outer.test_nested",
        "test_probe_uncollectable.NotATest.test_in_plain_class",
        "test_probe_uncollectable.TestWithInit.test_in_init_class",
    }


def test_the_gate_accepts_a_cases_module_that_a_wrapper_imports(tmp_path: Path) -> None:
    """A wrapper that re-exports the tests makes the module reachable."""
    (tmp_path / "helpers_cases.py").write_text(
        "class TestHidden:\n"
        "    def test_never_runs(self):\n"
        "        assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_wrapper.py").write_text(
        "from . import helpers_cases as _cases\n"
        "\n"
        "for _name in dir(_cases):\n"
        "    if not (_name.startswith('Test') or _name.startswith('test_')):\n"
        "        continue\n"
        "    globals()[_name] = getattr(_cases, _name)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.orphaned == {}

def test_the_gate_flags_a_cases_module_a_wrapper_only_imports(tmp_path: Path) -> None:
    """Proof import alone is not collection.

    ``from . import helpers_cases as _cases`` binds ``_cases`` and nothing
    else: pytest collects none of ``TestHidden``'s methods.  A reachability
    rule that followed plain imports would call this module covered.
    """
    (tmp_path / "helpers_cases.py").write_text(
        "class TestHidden:\n"
        "    def test_never_runs(self):\n"
        "        assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_wrapper.py").write_text(
        "from . import helpers_cases as _cases\n"
        "\n"
        "__all__ = [name for name in dir(_cases) if name.startswith('Test')]\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.orphaned == {"helpers_cases.py": 1}

def test_the_gate_scans_modules_that_are_not_named_test(tmp_path: Path) -> None:
    """Proof the scan is not narrowed back to ``test_*.py``.

    The review suite re-exports ~320 tests from ``*_cases.py`` modules.  A
    ``rglob('test_*.py')`` would leave every rule green while those assertions
    — the largest test modules in the tree — went unread.
    """
    (tmp_path / "probe_cases.py").write_text(
        "import os\n"
        "\n"
        "class TestHidden:\n"
        "    def test_thing_is_callable(self):\n"
        "        assert callable(os.path.join)\n",
        encoding="utf-8",
    )
    (tmp_path / "test_wrapper.py").write_text(
        "from . import probe_cases as _cases\n"
        "\n"
        "for _name in dir(_cases):\n"
        "    if _name.startswith('Test') or _name.startswith('test_'):\n"
        "        globals()[_name] = getattr(_cases, _name)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.callable_asserts == {
        "probe_cases.TestHidden.test_thing_is_callable": [
            "line 5: callable(os.path.join)",
        ]
    }
    assert result.orphaned == {}


def test_the_gate_flags_a_cases_module_no_wrapper_imports(tmp_path: Path) -> None:
    """Proof the orphan rule bites: tests in a module nothing imports."""
    (tmp_path / "orphan_cases.py").write_text(
        "class TestHidden:\n"
        "    def test_never_runs(self):\n"
        "        assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_unrelated.py").write_text(
        "def test_real():\n"
        "    assert 'abc'.upper() == 'ABC'\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.orphaned == {"orphan_cases.py": 1}


def test_the_gate_accepts_tests_pytest_does_collect(tmp_path: Path) -> None:
    """The negative control: behavioural tests and unittest classes are clean."""
    probe = tmp_path / "test_probe_collected.py"
    probe.write_text(
        "import unittest\n"
        "\n"
        "def testmodule_level_function():\n"
        "    assert 'abc'.upper() == 'ABC'\n"
        "\n"
        "class TestNested:\n"
        "    class TestInner:\n"
        "        def test_nested_class_method(self):\n"
        "            assert sorted([2, 1]) == [1, 2]\n"
        "\n"
        "class CaseSubclass(unittest.TestCase):\n"
        "    def test_unittest_style(self):\n"
        "        self.assertEqual(1 + 1, 2)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result == ScanResult({}, {}, {}, {}, {}, {}, {}, {}, {})


def test_the_gate_flags_the_tautologies_removed_in_batch_f(tmp_path: Path) -> None:
    probe = tmp_path / "test_probe_tautology.py"
    probe.write_text(
        "import importlib\n"
        "\n"
        "def test_module_imports():\n"
        "    mod = importlib.import_module('os')\n"
        "    assert mod is not None\n"
        "    assert mod.__name__.endswith('os')\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    reasons = result.tautologies["test_probe_tautology.test_module_imports"]
    assert any("is not None" in reason for reason in reasons)
    assert any("endswith" in reason for reason in reasons)


def test_the_gate_flags_every_module_entry_skip_form(tmp_path: Path) -> None:
    """Proof the detector bites on each module-scope skip spelling."""
    (tmp_path / "test_probe_pytestmark.py").write_text(
        "import pytest\n"
        "\n"
        "pytestmark = pytest.mark.skipif(False, reason='probe')\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_importorskip.py").write_text(
        "import pytest\n"
        "\n"
        "pytest.importorskip('probe_missing_dependency')\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_skip_call.py").write_text(
        "import pytest\n"
        "\n"
        "if True:\n"
        "    pytest.skip('probe', allow_module_level=True)\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_clean.py").write_text(
        "import pytest\n"
        "\n"
        "@pytest.mark.skipif(True, reason='function-level, not module-level')\n"
        "def test_decorated():\n"
        "    assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert set(result.module_entry_skips) == {
        "test_probe_pytestmark",
        "test_probe_importorskip",
        "test_probe_skip_call",
    }
    assert any(
        "pytestmark" in reason
        for reason in result.module_entry_skips["test_probe_pytestmark"]
    )
    assert any(
        "importorskip" in reason
        for reason in result.module_entry_skips["test_probe_importorskip"]
    )
    assert any(
        "pytest.skip" in reason
        for reason in result.module_entry_skips["test_probe_skip_call"]
    )


def test_the_gate_ignores_function_scope_skips(tmp_path: Path) -> None:
    """A skip inside a test body is ordinary coverage, not a collection abort."""
    probe = tmp_path / "test_probe_inner_skip.py"
    probe.write_text(
        "import pytest\n"
        "\n"
        "def test_inner():\n"
        "    pytest.skip('inner probe')\n"
        "\n"
        "def test_uses_importorskip():\n"
        "    pytest.importorskip('probe_missing')\n"
        "    assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.module_entry_skips == {}


def test_the_gate_sees_tests_defined_in_else_except_and_match(tmp_path: Path) -> None:
    """Proof the traversal blind spot is closed: else/except/case branches scan."""
    probe = tmp_path / "test_probe_branches.py"
    probe.write_text(
        "if True:\n"
        "    pass\n"
        "else:\n"
        "    def test_in_else():\n"
        "        assert sorted([2, 1]) == [1, 2]\n"
        "\n"
        "try:\n"
        "    pass\n"
        "except Exception:\n"
        "    def test_in_except():\n"
        "        assert sorted([2, 1]) == [1, 2]\n"
        "\n"
        "match 0:\n"
        "    case 1:\n"
        "        def test_in_case():\n"
        "            assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert set(result.uncollectable) == {
        "test_probe_branches.test_in_else",
        "test_probe_branches.test_in_except",
        "test_probe_branches.test_in_case",
    }


def test_the_gate_scans_assertions_inside_control_flow_branches(tmp_path: Path) -> None:
    """A vacuous assertion inside a branch-defined test must not escape either.

    Before the traversal fix, a test defined in an ``else``/``except``/``case``
    branch was never yielded, so none of its assertions were scanned: the
    whole vacuous-test ruleset was blind to it, not just the uncollectable
    rule.
    """
    probe = tmp_path / "test_probe_branch_asserts.py"
    probe.write_text(
        "import os\n"
        "\n"
        "if os.sep != '/':\n"
        "    pass\n"
        "else:\n"
        "    def test_in_else():\n"
        "        assert callable(os.path.join)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.callable_asserts == {
        "test_probe_branch_asserts.test_in_else": ["line 7: callable(os.path.join)"]
    }
    assert set(result.uncollectable) == {"test_probe_branch_asserts.test_in_else"}


def test_the_gate_flags_a_callable_assertion_in_a_helper(tmp_path: Path) -> None:
    """An assertion extracted into a helper must not leave the gate."""
    probe = tmp_path / "test_probe_helper.py"
    probe.write_text(
        "def check(x):\n"
        "    assert callable(x)\n"
        "\n"
        "def test_a():\n"
        "    check(len)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.callable_asserts == {
        "test_probe_helper.check": ["line 2: callable(x)"]
    }


def test_the_gate_flags_aliased_and_globals_module_skips(tmp_path: Path) -> None:
    """Aliased ``pytest`` bindings and globals() writes are module skips."""
    (tmp_path / "test_probe_alias.py").write_text(
        "import pytest as pt\n"
        "pytestmark = pt.mark.skipif(True, reason='probe')\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_alias_skip.py").write_text(
        "import pytest as p\n"
        "p.skip('probe', allow_module_level=True)\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_globals.py").write_text(
        "import pytest\n"
        "globals()['pytestmark'] = pytest.mark.skipif(True, reason='probe')\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_from_mark.py").write_text(
        "from pytest import mark\n"
        "pytestmark = mark.skipif(True, reason='probe')\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert set(result.module_entry_skips) == {
        "test_probe_alias",
        "test_probe_alias_skip",
        "test_probe_globals",
        "test_probe_from_mark",
    }


def test_the_gate_flags_vacuous_spellings_and_zero_assertion_tests(
    tmp_path: Path,
) -> None:
    """Attribute callable, constant comparisons, unittest vacuity, zero-assert."""
    (tmp_path / "test_probe_attr.py").write_text(
        "import builtins\n"
        "\n"
        "def test_a():\n"
        "    assert builtins.callable(len)\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_constcmp.py").write_text(
        "def test_a():\n"
        "    assert 1 == 1\n"
        "    x = 1\n"
        "    assert x == x\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_unittest.py").write_text(
        "import unittest\n"
        "\n"
        "class TestX(unittest.TestCase):\n"
        "    def test_a(self):\n"
        "        self.assertTrue(callable(len))\n"
        "        self.assertTrue(True)\n"
        "\n"
        "    def test_with_assert_raises(self):\n"
        "        with self.assertRaises(ValueError):\n"
        "            raise ValueError\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe_zero.py").write_text(
        "def boom():\n"
        "    raise RuntimeError('x')\n"
        "\n"
        "def test_swallows():\n"
        "    try:\n"
        "        boom()\n"
        "    except Exception:\n"
        "        pass\n",
        encoding="utf-8",
    )
    # A raises/warns call only asserts as a ``with`` context manager, and an
    # ``assert*`` name only asserts when its callee does.  Both vacuous
    # spellings must be flagged while the genuine spellings stay clean.
    (tmp_path / "test_probe_assert_calls.py").write_text(
        "import pytest\n"
        "\n"
        "def assert_ok(value):\n"
        "    return value\n"
        "\n"
        "def assert_really(value):\n"
        "    assert value == 1\n"
        "\n"
        "def test_bare_raises():\n"
        "    pytest.raises(ValueError)\n"
        "\n"
        "def test_noop_assert_name():\n"
        "    assert_ok(1)\n"
        "\n"
        "def test_with_raises():\n"
        "    with pytest.raises(ValueError):\n"
        "        raise ValueError\n"
        "\n"
        "def test_real_assert_helper():\n"
        "    assert_really(1)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.callable_asserts == {
        "test_probe_attr.test_a": ["line 4: builtins.callable(len)"]
    }
    assert set(result.constants) == {
        "test_probe_constcmp.test_a",
        "test_probe_unittest.TestX.test_a",
    }
    assert set(result.no_assertion or {}) == {
        "test_probe_zero.test_swallows",
        "test_probe_assert_calls.test_bare_raises",
        "test_probe_assert_calls.test_noop_assert_name",
    }


def test_the_gate_flags_bare_unittest_context_managers(tmp_path: Path) -> None:
    """Bare assertRaises/Warns/Logs calls only build context managers.

    unittest's assertRaises/assertRaisesRegex/assertWarns/assertWarnsRegex
    assert only when given a callable positional argument or entered via
    ``with``; calling one bare is as vacuous as ``pytest.raises(...)``
    without ``with``.  assertLogs/assertNoLogs are context-manager-only
    whatever their arguments, while a splatted positional callable (such as
    ``assertRaises(ValueError, *facts)`` or ``assertRaises(*facts)``) may
    supply one and stays clean.  The callable, splatted and ``with``
    spellings stay clean.
    """
    probe = tmp_path / "test_probe_unittest_contexts.py"
    probe.write_text(
        "import unittest\n"
        "\n"
        "def boom():\n"
        "    raise ValueError('boom')\n"
        "\n"
        "class TestContextManagers(unittest.TestCase):\n"
        "    def test_bare_assert_raises(self):\n"
        "        self.assertRaises(ValueError)\n"
        "\n"
        "    def test_bare_assert_raises_regex(self):\n"
        "        self.assertRaisesRegex(ValueError, 'boom')\n"
        "\n"
        "    def test_bare_assert_warns(self):\n"
        "        self.assertWarns(UserWarning)\n"
        "\n"
        "    def test_bare_assert_warns_regex(self):\n"
        "        self.assertWarnsRegex(UserWarning, 'boom')\n"
        "\n"
        "    def test_bare_assert_logs(self):\n"
        "        self.assertLogs('pkg')\n"
        "\n"
        "    def test_bare_assert_no_logs(self):\n"
        "        self.assertNoLogs('pkg')\n"
        "\n"
        "    def test_callable_assert_raises(self):\n"
        "        self.assertRaises(ValueError, boom)\n"
        "\n"
        "    def test_callable_assert_raises_regex(self):\n"
        "        self.assertRaisesRegex(ValueError, 'boom', boom)\n"
        "\n"
        "    def test_callable_assert_warns(self):\n"
        "        self.assertWarns(UserWarning, boom)\n"
        "\n"
        "    def test_callable_assert_warns_regex(self):\n"
        "        self.assertWarnsRegex(UserWarning, 'boom', boom)\n"
        "\n"
        "    def test_splatted_assert_raises(self):\n"
        "        facts = (boom,)\n"
        "        self.assertRaises(ValueError, *facts)\n"
        "\n"
        "    def test_splatted_assert_raises_regex(self):\n"
        "        facts = (boom,)\n"
        "        self.assertRaisesRegex(ValueError, 'boom', *facts)\n"
        "\n"
        "    def test_full_splatted_assert_raises(self):\n"
        "        facts = (ValueError, boom)\n"
        "        self.assertRaises(*facts)\n"
        "\n"
        "    def test_full_splatted_assert_raises_regex(self):\n"
        "        facts = (ValueError, 'boom', boom)\n"
        "        self.assertRaisesRegex(*facts)\n"
        "\n"
        "    def test_short_full_splatted_assert_raises(self):\n"
        "        facts = (ValueError,)\n"
        "        self.assertRaises(*facts)\n"
        "\n"
        "    def test_short_full_splatted_assert_raises_regex(self):\n"
        "        facts = (ValueError, 'boom')\n"
        "        self.assertRaisesRegex(*facts)\n"
        "\n"
        "    def test_with_assert_raises(self):\n"
        "        with self.assertRaises(ValueError):\n"
        "            boom()\n"
        "\n"
        "    def test_with_assert_warns(self):\n"
        "        with self.assertWarns(UserWarning):\n"
        "            raise UserWarning('boom')\n"
        "\n"
        "    def test_with_assert_raises_regex(self):\n"
        "        with self.assertRaisesRegex(ValueError, 'boom'):\n"
        "            boom()\n"
        "\n"
        "    def test_with_assert_warns_regex(self):\n"
        "        with self.assertWarnsRegex(UserWarning, 'boom'):\n"
        "            raise UserWarning('boom')\n"
        "\n"
        "    def test_with_assert_logs(self):\n"
        "        with self.assertLogs('pkg'):\n"
        "            pass\n"
        "\n"
        "    def test_with_assert_no_logs(self):\n"
        "        with self.assertNoLogs('pkg'):\n"
        "            pass\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    prefix = "test_probe_unittest_contexts.TestContextManagers."
    assert set(result.no_assertion or {}) == {
        f"{prefix}test_bare_assert_raises",
        f"{prefix}test_bare_assert_raises_regex",
        f"{prefix}test_bare_assert_warns",
        f"{prefix}test_bare_assert_warns_regex",
        f"{prefix}test_bare_assert_logs",
        f"{prefix}test_bare_assert_no_logs",
        f"{prefix}test_short_full_splatted_assert_raises",
        f"{prefix}test_short_full_splatted_assert_raises_regex",
    }
    assert result.tautologies == {}
    assert result.constants == {}
    assert result.uncollectable == {}


def test_the_gate_records_an_unparseable_module_instead_of_crashing(
    tmp_path: Path,
) -> None:
    """A syntax error is a named scan failure, not a scanner traceback."""
    (tmp_path / "test_probe_broken.py").write_text(
        "def test_a(:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "test_probe_ok.py").write_text(
        "def test_ok():\n    assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert set(result.scan_failures or {}) == {"test_probe_broken.py"}
    assert "SyntaxError" in (result.scan_failures or {})["test_probe_broken.py"]


def test_the_gate_accepts_the_shared_case_wrapper_reexport(tmp_path: Path) -> None:
    """The shared ``export_cases(globals(), cases)`` wrapper is a real re-export."""
    (tmp_path / "_case_wrapper.py").write_text(
        "def export_cases(namespace, cases):\n"
        "    for name in dir(cases):\n"
        "        if name.startswith(('Test', 'test_')):\n"
        "            namespace[name] = getattr(cases, name)\n",
        encoding="utf-8",
    )
    (tmp_path / "helpers_cases.py").write_text(
        "class TestHelper:\n"
        "    def test_it(self):\n"
        "        assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_wrapper.py").write_text(
        "from ._case_wrapper import export_cases\n"
        "from . import helpers_cases as _cases\n"
        "export_cases(globals(), _cases)\n",
        encoding="utf-8",
    )

    result = scan(tmp_path)

    assert result.orphaned == {}


def test_the_gate_keys_orphan_reachability_by_dotted_path(tmp_path: Path) -> None:
    """A wrapper re-exporting one same-stem module must not vouch for both."""
    (tmp_path / "pkg1").mkdir()
    (tmp_path / "pkg2").mkdir()
    (tmp_path / "pkg1" / "helpers_cases.py").write_text(
        "class TestA:\n"
        "    def test_a(self):\n"
        "        assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg2" / "helpers_cases.py").write_text(
        "class TestB:\n"
        "    def test_b(self):\n"
        "        assert sorted([2, 1]) == [1, 2]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_wrapper.py").write_text(
        "from pkg1.helpers_cases import TestA\n", encoding="utf-8"
    )

    result = scan(tmp_path)

    assert result.orphaned == {"pkg2/helpers_cases.py": 1}
