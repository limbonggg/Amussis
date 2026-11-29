"""Meta-gate: no test may be vacuous by construction, and every test must run.

A test that cannot fail is not evidence, and a test that cannot run is worse:
it reads as coverage while proving nothing. This gate enforces six rules over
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
   ``unittest.TestCase`` subclass — never nested inside another function, a
   plain class, or a conditional block.  A test that sits outside those rules
   is dead code wearing a test's name.

6. **No orphaned test modules.**  pytest only imports a module whose filename
   matches ``python_files`` (``test_*.py``).  A module that defines tests under
   any other name runs only if a ``test_*.py`` module re-exports its tests into
   its own namespace — importing it is not enough, because ``from . import
   cases as _cases`` binds one name and collects nothing.  Five such modules
   (74 tests) sat in the tree unimported: they read as coverage while never
   executing.  This rule walks the re-export graph from the ``test_*.py``
   entry points and reports every module that defines tests but is not
   reachable from one.

Scanning covers every module pytest is configured to run (``testpaths`` in
``pyproject.toml``, including the arch instruments), not only ``test_*.py``:
a ``*_cases.py`` module re-exported by a wrapper runs its tests, so its
assertions are scanned too.

The self-probes at the bottom run each rule against a throwaway module and
prove the scanner bites, so the gate cannot silently stop detecting anything.
"""

from __future__ import annotations

import ast
import functools
import tomllib
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[3]
EXCLUDED_DIRS = frozenset({"fixtures", "__pycache__"})
# A checkout whose scan roots resolve to almost nothing would make every rule
# below pass vacuously.  The floor turns that into a loud failure instead.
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

# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------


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
    """

    callable_only: dict[str, int]
    tautologies: dict[str, list[str]]
    constants: dict[str, list[str]]
    uncollectable: dict[str, str]
    callable_asserts: dict[str, list[str]]
    orphaned: dict[str, int]


def _is_callable_assert(node: ast.Assert) -> bool:
    test = node.test
    return (
        isinstance(test, ast.Call)
        and isinstance(test.func, ast.Name)
        and test.func.id == "callable"
        and len(test.args) == 1
        and not test.keywords
    )


def _is_import_module_call(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "import_module"
    return isinstance(func, ast.Attribute) and func.attr == "import_module"


def _is_always_true(expr: ast.expr) -> bool:
    """Return whether ``expr`` is a literal that is true by construction."""
    if isinstance(expr, ast.Constant):
        return bool(expr.value)
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        operand = expr.operand
        return isinstance(operand, ast.Constant) and not operand.value
    return False


def _tautology_reasons(body: ast.AST) -> list[str]:
    """Return the unfalsifiable import assertions found in one test function."""
    imported_names: set[str] = set()
    for node in ast.walk(body):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            if _is_import_module_call(node.value):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        imported_names.add(target.id)

    reasons: list[str] = []
    for node in ast.walk(body):
        if not isinstance(node, ast.Assert):
            continue
        test = node.test
        # `assert mod is not None` where mod came from import_module().
        if (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.IsNot)
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None
            and isinstance(test.left, ast.Name)
            and test.left.id in imported_names
        ):
            reasons.append(f"assert {test.left.id} is not None after import_module()")
        # `assert module.__name__.endswith(...)`.
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute):
            if test.func.attr == "endswith" and isinstance(test.func.value, ast.Attribute):
                if test.func.value.attr == "__name__":
                    reasons.append("assert <module>.__name__.endswith(...)")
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
    """Return why pytest would never collect a function, or ``None``.

    Mirrors pytest's own rules: module-level ``test*`` functions, ``Test*``
    classes without ``__init__``, and any ``unittest.TestCase`` subclass.
    """
    if inside_function:
        return "defined inside a function, so pytest never reaches it"
    if inside_conditional:
        return "defined inside a conditional/with/try block, so it is not a module attribute"
    for cls in classes:
        unittest_style = _is_unittest_case(cls, classmap)
        if unittest_style is not False:
            # True: pytest collects TestCase methods by inheritance.
            # None: a base class outside this module — do not guess.
            continue
        if not cls.name.startswith("Test"):
            return f"class {cls.name!r} is not a pytest test class (name must start with 'Test')"
        if _defines_init(cls):
            return f"class {cls.name!r} defines __init__, so pytest cannot instantiate it"
    return None


def _iter_test_functions(path: Path):
    """Yield ``(qualname, node, uncollectable_reason)`` for test-prefixed functions.

    Every function whose name starts with ``test`` is yielded, whether or not
    pytest would collect it, so the gate can report the ones that would never
    run.  ``qualname`` is module-relative and stable across class nesting.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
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
            elif isinstance(item, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                yield from walk(
                    item.body,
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


def _reexported_stems(tree: ast.Module) -> set[str]:
    """Return the module stems whose tests this module actually re-exports.

    Importing a module is not enough: pytest collects the ``Test*``/``test_*``
    names bound in *this* module's namespace.  ``from . import cases as
    _cases`` alone binds ``_cases`` and collects nothing, which is why the
    reachability edge must be a re-export — either ``from .cases import
    TestThing`` or the ``globals()[_name] = getattr(_cases, _name)`` loop every
    wrapper in this tree uses.
    """
    aliases: dict[str, str] = {}
    stems: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module_stem = (node.module or "").split(".")[-1]
            for alias in node.names:
                if module_stem:
                    aliases[alias.asname or alias.name] = module_stem
                    if alias.name.startswith(("Test", "test")):
                        stems.add(module_stem)
                elif alias.asname:
                    aliases[alias.asname] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name.split(".")[-1]

    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(_is_globals_write(target) for target in node.targets):
            continue
        value = node.value
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "getattr"
            and value.args
            and isinstance(value.args[0], ast.Name)
        ):
            stem = aliases.get(value.args[0].id)
            if stem:
                stems.add(stem)
    return stems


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


def _orphaned_test_modules(root: Path) -> dict[str, int]:
    """Modules that define tests but that pytest will never import."""
    trees: dict[Path, ast.Module] = {}
    for path in _iter_modules(root):
        try:
            trees[path] = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue

    # Reachability closure over re-export edges, seeded with the entry points
    # pytest imports directly.  Only a module whose tests land in a collected
    # namespace actually runs them.
    known_stems = {path.stem for path in trees}
    reachable = {path.stem for path in trees if path.name.startswith("test_")}
    frontier = set(reachable)
    while frontier:
        discovered: set[str] = set()
        for path, tree in trees.items():
            if path.stem not in frontier:
                continue
            discovered |= _reexported_stems(tree) & known_stems
        discovered -= reachable
        reachable |= discovered
        frontier = discovered

    orphaned: dict[str, int] = {}
    for path, tree in trees.items():
        if path.name.startswith("test_") or path.stem in reachable:
            continue
        defined = _defines_tests(tree)
        if defined:
            orphaned[path.relative_to(root).as_posix()] = defined
    return orphaned


def scan(root: Path = REPO_ROOT) -> ScanResult:
    """Return what the gate knows about the tree rooted at ``root``."""
    cached = _scan_cached(root)
    # Hand out copies: callers must not be able to poison the cache.
    return ScanResult(
        dict(cached.callable_only),
        {key: list(value) for key, value in cached.tautologies.items()},
        {key: list(value) for key, value in cached.constants.items()},
        dict(cached.uncollectable),
        {key: list(value) for key, value in cached.callable_asserts.items()},
        dict(cached.orphaned),
    )


@functools.lru_cache(maxsize=8)
def _scan_cached(root: Path) -> ScanResult:
    callable_only: dict[str, int] = {}
    tautologies: dict[str, list[str]] = {}
    constants: dict[str, list[str]] = {}
    uncollectable: dict[str, str] = {}
    callable_asserts: dict[str, list[str]] = {}
    paths = list(_iter_modules(root))
    if root == REPO_ROOT:
        assert len(paths) >= MIN_SCANNED_MODULES, (
            f"the gate found only {len(paths)} test modules under {REPO_ROOT}; "
            "its scan roots or exclusions no longer match the suite, so every "
            "rule below would pass without scanning anything"
        )
    for path in paths:
        module = path.relative_to(root).as_posix().removesuffix(".py").replace("/", ".")
        for qualname, func, uncollectable_reason in _iter_test_functions(path):
            test_id = f"{module}.{qualname}"
            if uncollectable_reason is not None:
                uncollectable[test_id] = uncollectable_reason
            asserts = [node for node in ast.walk(func) if isinstance(node, ast.Assert)]
            if asserts and all(_is_callable_assert(node) for node in asserts):
                callable_only[test_id] = len(asserts)
            per_assert = [
                f"line {node.lineno}: {ast.unparse(node.test)}"
                for node in asserts
                if _is_callable_assert(node)
            ]
            if per_assert:
                callable_asserts[test_id] = per_assert
            reasons = _tautology_reasons(func)
            if reasons:
                tautologies[test_id] = reasons
            constant_reasons = _constant_assert_reasons(func)
            if constant_reasons:
                constants[test_id] = constant_reasons
    return ScanResult(
        callable_only,
        tautologies,
        constants,
        uncollectable,
        callable_asserts,
        _orphaned_test_modules(root),
    )


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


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
        "pytest will never collect these test functions, so their assertions "
        "never run. Move each one to module level (or into a Test* class), or "
        "delete it:\n  "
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


# ---------------------------------------------------------------------------
# Self-probes: proof each rule still bites
# ---------------------------------------------------------------------------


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

    # The whole-function rule stays quiet: this function is not purely vacuous.
    assert result.callable_only == {}
    # The per-assert rule must still name both vacuous lines.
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

    # The wrapper binds the tests into its own namespace, so they run.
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
    # ...and the wrapper that re-exports it is not an orphan.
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

    assert result == ScanResult({}, {}, {}, {}, {}, {})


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
