"""Python-specific test coverage heuristics and mappings."""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Callable
from pathlib import Path

from amussis.languages._framework.base.test_source_mapping import (
    match_production_by_basename,
)

_PY_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+", re.MULTILINE)

PY_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+([\w.]+)\s+import\s+\(?\s*(\w+)|import\s+([\w.]+))",
    re.MULTILINE,
)
PY_SCRIPT_LITERAL_RE = re.compile(
    r"""(?P<quote>["'])(?P<path>[^"' \t\r\n]+\.py)(?P=quote)"""
)
PY_DYNAMIC_TEST_LOADERS = (
    "spec_from_file_location(",
    "runpy.run_path(",
    "run_path(",
)

ASSERT_PATTERNS = [
    re.compile(p)
    for p in [
        r"^\s*assert\s+",
        r"self\.assert\w+\(",
        r"pytest\.raises\(",
        r"\b(?:np|numpy)\.testing\.assert_\w+\s*\(",
        r"\.assert_called",
        r"\.assert_not_called",
    ]
]
MOCK_PATTERNS = [
    re.compile(p)
    for p in [
        r"@(?:mock\.)?patch",
        r"Mock\(\)",
        r"MagicMock\(\)",
        r"mocker\.",
        r"monkeypatch\.",
    ]
]
SNAPSHOT_PATTERNS: list[re.Pattern[str]] = []
TEST_FUNCTION_RE = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(", re.MULTILINE)

BARREL_BASENAMES: set[str] = {"__init__.py"}

PY_IMPORT_MODULE_RE = re.compile(
    r"(?P<name>\w+)\s*=\s*import_module\(\s*['\"](?P<spec>[\w.]+)['\"]\s*\)"
)
PY_SYS_MODULES_ALIAS_RE = re.compile(
    r"sys\.modules\[\s*__name__\s*\]\s*=\s*"
    r"(?:import_module\(\s*['\"](?P<spec>[\w.]+)['\"]\s*\)|(?P<name>\w+))"
)
PY_LOCAL_IMPORT_RE = re.compile(
    r"^\s*from\s+\.\s+import\s+(?P<names>[\w \t,]+)|"
    r"^\s*from\s+\.(?P<module>[\w.]+)\s+import\s+(?:\*|\(?\s*[\w \t,]+)",
    re.MULTILINE,
)

_SRC_PREFIXES = ("src/",)


def _normalized_path(path: str) -> str:
    return path.replace("\\", "/")


def _match_production_candidate(candidate: str, production_files: set[str]) -> str | None:
    normalized_candidate = _normalized_path(candidate).lstrip("/")
    exact_matches = [
        prod
        for prod in production_files
        if _normalized_path(prod).lstrip("/") == normalized_candidate
    ]
    if len(exact_matches) == 1:
        return exact_matches[0]

    suffix = f"/{normalized_candidate}"
    suffix_matches = [
        prod
        for prod in production_files
        if _normalized_path(prod).endswith(suffix)
    ]
    if len(suffix_matches) == 1:
        return suffix_matches[0]
    return None


def _module_path_candidates(module_path: str) -> tuple[str, str]:
    return (
        f"{module_path}.py",
        f"{module_path}/__init__.py",
    )


def has_testable_logic(filepath: str, content: str) -> bool:
    """Return True if the file contains runtime logic worth testing."""
    del filepath
    return bool(_PY_DEF_RE.search(content))


def resolve_import_spec(
    spec: str, test_path: str, production_files: set[str]
) -> str | None:
    """Best-effort module-spec to source-file resolution for direct imports.

    ``*.py`` specs resolve by exact match first, then by suffix for specs
    carrying directories. The bare-basename fallback applies only to specs
    without a directory component: a directory-bearing spec that matches
    nothing returns None rather than crediting a same-named file under an
    unrelated directory.
    """
    normalized_spec = spec.strip().replace("\\", "/")
    if normalized_spec.endswith(".py"):
        relative_spec = normalized_spec.lstrip("./")
        exact_matches = {
            source
            for source in production_files
            if source.replace("\\", "/") == relative_spec
        }
        if len(exact_matches) == 1:
            return next(iter(exact_matches))

        if "/" in relative_spec:
            suffix_matches = {
                source
                for source in production_files
                if source.replace("\\", "/").endswith(f"/{relative_spec}")
            }
            if len(suffix_matches) == 1:
                return next(iter(suffix_matches))
            return None

        script_name = relative_spec
        script_matches = {
            source
            for source in production_files
            if source.replace("\\", "/").rsplit("/", 1)[-1] == script_name
        }
        if len(script_matches) == 1:
            return next(iter(script_matches))
        return None

    module_path = spec.strip().replace(".", "/")
    if not module_path or module_path.startswith("/"):
        return None

    candidates = _module_path_candidates(module_path)
    for candidate in candidates:
        matched = _match_production_candidate(candidate, production_files)
        if matched:
            return matched
        for prefix in _SRC_PREFIXES:
            prefixed = f"{prefix}{candidate}"
            matched = _match_production_candidate(prefixed, production_files)
            if matched:
                return matched
        if test_path:
            sibling = os.path.join(os.path.dirname(test_path), candidate)
            if sibling in production_files:
                return sibling

    normalized_candidates = tuple(f"/{candidate}" for candidate in candidates)
    suffix_matches = {
        source
        for source in production_files
        if source.replace("\\", "/").endswith(normalized_candidates)
    }
    if len(suffix_matches) == 1:
        return next(iter(suffix_matches))
    return None


def _identity_alias_targets(content: str) -> list[str]:
    import_module_aliases = {
        match.group("name"): match.group("spec")
        for match in PY_IMPORT_MODULE_RE.finditer(content)
    }

    targets: list[str] = []
    for match in PY_SYS_MODULES_ALIAS_RE.finditer(content):
        spec = match.group("spec")
        if spec:
            targets.append(spec)
            continue
        alias_name = match.group("name")
        if alias_name and alias_name in import_module_aliases:
            targets.append(import_module_aliases[alias_name])
    return targets


def _local_module_path(filepath: str, imported_module: str) -> str:
    base = Path(filepath).parent
    for part in imported_module.split("."):
        base /= part
    return _normalized_path(str(base))


def _local_import_targets(content: str, filepath: str) -> list[str]:
    targets: list[str] = []
    for match in PY_LOCAL_IMPORT_RE.finditer(content):
        module_name = match.group("module")
        if module_name:
            targets.append(_local_module_path(filepath, module_name))
            continue

        raw_names = match.group("names") or ""
        for raw_name in raw_names.split(","):
            name = raw_name.strip()
            if not name or not _looks_reexported(content, name):
                continue
            targets.append(_local_module_path(filepath, name))
    return targets


def _looks_reexported(content: str, name: str) -> bool:
    return any(
        pattern in content
        for pattern in (
            f"{name}.__dict__",
            f"getattr({name},",
            f"dir({name})",
            f"{name}.__all__",
        )
    )


def _resolve_local_target(target: str, production_files: set[str]) -> str | None:
    for candidate in _module_path_candidates(target):
        matched = _match_production_candidate(candidate, production_files)
        if matched:
            return matched
    return None


def resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Resolve explicit Python identity aliases and package re-export modules."""
    if read_text_fn is not None:
        content = read_text_fn(filepath)
        if content is None:
            return set()
    else:
        try:
            content = Path(filepath).read_text()
        except (OSError, UnicodeDecodeError):
            return set()

    results: set[str] = set()
    for spec in _identity_alias_targets(content):
        resolved = resolve_import_spec(spec, filepath, production_files)
        if resolved:
            results.add(resolved)

    for target in _local_import_targets(content, filepath):
        resolved = _resolve_local_target(target, production_files)
        if resolved:
            results.add(resolved)
    return results


def parse_test_import_specs(content: str, test_path: str = "") -> list[str]:
    """Extract import specs from Python test content.

    For ``from package import name``, emits both ``package`` and
    ``package.name`` so that submodule imports (e.g.
    ``from amussis.engine._state import filtering``) resolve to
    the submodule file rather than just the package ``__init__.py``.

    Relative imports (``from . import helper``, ``from .sub import mod``)
    resolve against the importing test file's location: one dot is the
    test file's own directory, each further dot walks one directory up,
    and the walked prefix is emitted dotted. Without a usable
    ``test_path`` — or when the dots walk past the path top — a relative
    import emits nothing instead of guessing a package.
    """
    specs: list[str] = []
    for m in PY_IMPORT_RE.finditer(content):
        if m.group(3):
            specs.append(m.group(3))
        elif m.group(1):
            package = m.group(1)
            imported_name = m.group(2)
            level = len(package) - len(package.lstrip("."))
            if level:
                base = _relative_import_base(test_path, level)
                if base is None:
                    continue
                module = package[level:]
                package = f"{base}.{module}" if module else base
            specs.append(package)
            if imported_name:
                specs.append(f"{package}.{imported_name}")
    if any(loader in content for loader in PY_DYNAMIC_TEST_LOADERS):
        specs.extend(_parse_dynamic_script_specs(content))
    return specs


def _relative_import_base(test_path: str, level: int) -> str | None:
    """Dotted package prefix for a relative import, or None when unresolvable.

    ``test_path``'s directory is the level-1 package and each further level
    walks one directory up. An empty ``test_path`` or a walk past the path
    top leaves nothing to resolve against.
    """
    if not test_path:
        return None
    normalized = _normalized_path(test_path).rstrip("/")
    base = normalized.rsplit("/", 1)[0] if "/" in normalized else ""
    for _ in range(level - 1):
        if "/" not in base:
            return None
        base = base.rsplit("/", 1)[0]
    if not base:
        return None
    return base.lstrip("/").replace("/", ".")

def _parse_dynamic_script_specs(content: str) -> list[str]:
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return [
            match.group("path") for match in PY_SCRIPT_LITERAL_RE.finditer(content)
        ]

    specs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.endswith(".py"):
                specs.add(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts = _path_literal_parts(node)
            if parts and parts[-1].endswith(".py"):
                specs.add("/".join(parts))
    return sorted(specs)


def _path_literal_parts(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _path_literal_parts(node.left) + _path_literal_parts(node.right)
    return []


_PY_DYNAMIC_LOAD_CALLS = frozenset({"import_module", "__import__"})
_PY_PATH_LOAD_CALLS = frozenset({"spec_from_file_location"})

_PATH_TRACE_DEPTH_LIMIT = 8


def _table_rows(
    node: ast.AST | None, assigned: dict[str, list[ast.expr]], depth: int = 0
) -> ast.List | ast.Tuple | None:
    """Resolve a table expression to its list/tuple of rows.

    Follows same-file name bindings and ``+`` concatenations of table
    literals, so ``ROWS = A + B`` decorating a parametrize stays visible.
    Everything beyond that (computed rows) stays blind.
    """
    if depth > _PATH_TRACE_DEPTH_LIMIT:
        return None
    if isinstance(node, (ast.List, ast.Tuple)):
        return node
    if isinstance(node, ast.Name):
        return _sole_table_binding(assigned, node.id, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _table_rows(node.left, assigned, depth + 1)
        right = _table_rows(node.right, assigned, depth + 1)
        if left is None:
            return right
        if right is None:
            return left
        return ast.Tuple(elts=list(left.elts) + list(right.elts), ctx=ast.Load())
    return None


def _sole_table_binding(
    assigned: dict[str, list[ast.expr]], name: str, depth: int
) -> ast.List | ast.Tuple | None:
    """The one table every binding of a name resolves to, else None.

    Unanimous-literal semantics for parametrize tables: a name bound
    anywhere to a non-table (or to differing tables) stays blind, so a
    decorator can never credit rows from a binding it did not run with.
    """
    values = assigned.get(name)
    if not values:
        return None
    tables: list[ast.List | ast.Tuple] = []
    for value in values:
        table = _table_rows(value, assigned, depth)
        if table is None:
            return None
        tables.append(table)
    if len({ast.dump(table) for table in tables}) != 1:
        return None
    return tables[0]

def _string_constant(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _assignments(tree: ast.AST) -> dict[str, list[ast.expr]]:
    """All simple ``name = <expr>`` bindings in one file, in walk order."""
    assignments: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments.setdefault(target.id, []).append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name):
                assignments.setdefault(node.target.id, []).append(node.value)
    return assignments


def _sole_expr_binding(values: list[ast.expr] | None) -> ast.expr | None:
    """The row value every binding of a name shares, else None.

    Unanimous-literal semantics for parametrize rows: a name rebound to a
    different row (or partly bound to computed values) has no single
    meaning, so the row stays blind instead of crediting a later binding.
    """
    if not values:
        return None
    if len({ast.dump(value) for value in values}) != 1:
        return None
    return values[0]

def _sole_path_parts(
    assigned: dict[str, list[ast.expr]], name: str, depth: int
) -> list[str] | None:
    """The one literal path suffix every binding of a name traces to, else None.

    Unanimous-literal semantics for by-path script loads: a path name
    rebound after its use makes the traced suffix ambiguous, so it goes
    blind instead of crediting the file a later binding names.
    """
    values = assigned.get(name)
    if not values:
        return None
    traced: list[list[str]] = []
    for value in values:
        parts = _traced_path_literal_parts(value, assigned, depth)
        if parts is None:
            return None
        traced.append(parts)
    if len({tuple(parts) for parts in traced}) != 1:
        return None
    return traced[0]


def _sole_literal_binding(values: list[ast.expr] | None) -> str | None:
    """The one string literal every binding of a name shares, else None.

    A name bound anywhere to a computed value stays blind even when another
    binding of the same name holds a plausible module name: crediting that
    literal would mint a false credit for a genuinely dynamic load.
    """
    if not values:
        return None
    constants = {_string_constant(value) for value in values}
    if None in constants or len(constants) != 1:
        return None
    return next(iter(constants))


def _traced_path_literal_parts(
    node: ast.AST, assigned: dict[str, list[ast.expr]], depth: int = 0
) -> list[str] | None:
    """Collect the literal ``/``-joined suffix of a Path-building expression.

    Traces string constants, ``/`` concatenations, and single-assignment
    variable chains. When a computed root (e.g. ``Path(__file__)``) breaks the
    chain, the literal remainder is still returned so crediting degrades to a
    suffix instead of failing outright.
    """
    if depth > _PATH_TRACE_DEPTH_LIMIT:
        return None
    value = _string_constant(node)
    if value is not None:
        return [value]
    if isinstance(node, ast.Name):
        return _sole_path_parts(assigned, node.id, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _traced_path_literal_parts(node.left, assigned, depth + 1)
        right = _traced_path_literal_parts(node.right, assigned, depth + 1)
        if right is None:
            return left
        if left is None:
            return right
        return left + right
    if isinstance(node, ast.Call):
        for arg in node.args:
            parts = _traced_path_literal_parts(arg, assigned, depth + 1)
            if parts is not None:
                return parts
    return None


def _literal_truth(node: ast.AST) -> bool | None:
    """Return truth for a constant or its direct negation, otherwise None."""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        if isinstance(node.operand, ast.Constant):
            return not bool(node.operand.value)
    return None


def _is_proven_dead_branch(
    node: ast.AST, parents: dict[ast.AST, ast.AST]
) -> bool:
    """Whether a literal ``if`` condition makes this AST node unreachable."""
    parent = parents.get(node)
    while parent is not None:
        if isinstance(parent, ast.If):
            truth = _literal_truth(parent.test)
            if (truth is False and node in parent.body) or (
                truth is True and node in parent.orelse
            ):
                return True
        node = parent
        parent = parents.get(node)
    return False


def _emit_parametrize_dynamic_specs(
    tree: ast.AST,
    call_names: frozenset[str],
    assigned: dict[str, list[ast.expr]],
    emit: Callable[[str | None], None],
    parents: dict[ast.AST, ast.AST],
) -> None:
    """Credit parametrize rows whose values flow into a dynamic-load call.

    Bounded same-file dataflow: only strings a ``parametrize`` decorator binds
    to a parameter that is passed as the *direct argument* of a dynamic-load
    call in the same function are emitted. Anything else (messages, fixture
    names, computed rows) stays blind.
    """
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or _is_proven_dead_branch(
            node, parents
        ):
            continue
        rows_by_name: dict[str, list[str]] = {}
        for deco in node.decorator_list:
            if not isinstance(deco, ast.Call):
                continue
            dfunc = deco.func
            dname = (
                dfunc.attr if isinstance(dfunc, ast.Attribute) else getattr(dfunc, "id", None)
            )
            if dname != "parametrize" or len(deco.args) < 2:
                continue
            argnames = _string_constant(deco.args[0])
            if not argnames:
                continue
            values = _table_rows(deco.args[1], assigned)
            if values is None:
                continue
            names = [name.strip() for name in argnames.split(",")]
            for raw_row in values.elts:
                row: ast.expr | None = raw_row
                if isinstance(row, ast.Name):
                    # Rows may be grouped through same-file constants.
                    row = _sole_expr_binding(assigned.get(row.id))
                    if row is None:
                        continue
                if len(names) == 1:
                    value = _string_constant(row)
                    if value is None and isinstance(row, (ast.Tuple, ast.List)) and row.elts:
                        value = _string_constant(row.elts[0])
                    if value is not None:
                        rows_by_name.setdefault(names[0], []).append(value)
                elif isinstance(row, (ast.Tuple, ast.List)):
                    for name, elt in zip(names, row.elts):
                        value = _string_constant(elt)
                        if value is not None:
                            rows_by_name.setdefault(name, []).append(value)
        if not rows_by_name:
            continue
        for call in ast.walk(node):
            if not isinstance(call, ast.Call) or _is_proven_dead_branch(call, parents):
                continue
            cfunc = call.func
            cname = (
                cfunc.attr if isinstance(cfunc, ast.Attribute) else getattr(cfunc, "id", None)
            )
            if cname not in call_names or not call.args:
                continue
            arg = call.args[0]
            if isinstance(arg, ast.Name) and arg.id in rows_by_name:
                for spec in rows_by_name[arg.id]:
                    emit(spec)


def extract_dynamic_import_specs(content: str) -> list[str]:
    """Bounded static crediting for dynamically imported modules.

    The import-based mapper cannot see modules loaded at runtime, so tests
    that genuinely exercise them produce false-positive untested/transitive
    findings. This closes the *literal* slice of that blind spot and only
    that slice:

    * ``import_module("pkg.mod")`` / ``__import__("pkg.mod")`` with a string
      literal (directly, or via a same-file name bound — everywhere it is
      assigned — to that one literal);
    * ``spec_from_file_location(name, path)`` where ``path`` is a literal or
      a same-file ``Path``-chain of string constants (multi-statement chains
      included; a computed root degrades the trace to its literal suffix);
    * ``pytest.mark.parametrize`` rows whose parameter feeds a dynamic-load
      call in the same function — including rows bound to a same-file table
      constant (``ROWS = A + B`` and grouped row constants included).

    Calls and test definitions inside an ``if`` branch with a provably false
    literal condition receive no credit; the opposite branch still counts.
    No call-graph inference is attempted: a function with no call in this
    file may be invoked by a test harness, fixture registration, or export.

    ``spec_from_file_location`` is a by-path loader: its credited argument
    is a file path (arg 2), not a module name, so parametrize crediting
    does not apply to it. Computed names (f-strings, concatenation, config
    lookups) remain blind — resolving them statically is impossible, and
    pretending otherwise would mint false credits. Emitted specs resolve
    through the ordinary import pipeline, so strings that match no
    production file credit nothing.
    """
    call_names = _PY_DYNAMIC_LOAD_CALLS
    path_calls = _PY_PATH_LOAD_CALLS
    if not any(marker in content for marker in call_names | path_calls):
        return []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []

    assigned = _assignments(tree)
    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    specs: dict[str, None] = {}

    def emit(spec: str | None) -> None:
        if spec:
            specs.setdefault(spec)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _is_proven_dead_branch(node, parents):
            continue
        func = node.func
        name = (
            func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        )
        if name in call_names and node.args:
            emit(_string_constant(node.args[0]))
            if isinstance(node.args[0], ast.Name):
                emit(_sole_literal_binding(assigned.get(node.args[0].id)))
        elif name in path_calls and len(node.args) >= 2:
            parts = _traced_path_literal_parts(node.args[1], assigned)
            if parts and parts[-1].endswith(".py"):
                emit("/".join(parts))
                emit(parts[-1])

    _emit_parametrize_dynamic_specs(tree, call_names, assigned, emit, parents)
    return list(specs)


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map a Python test file path to a production file by naming convention.

    Candidates are built with forward slashes because ``production_set`` holds
    project-relative POSIX spellings (the scan reports them that way). Native
    ``os.path.join`` on Windows produced ``languages/cxx/tests\\commands.py``,
    which never matched the set; normalizing the host separator first keeps
    the lookup identical on every platform.
    """
    if os.sep != "/":
        test_path = test_path.replace(os.sep, "/")
    dirname, _, basename = test_path.rpartition("/")
    parent = dirname.rpartition("/")[0]

    candidates: list[str] = []

    if basename.startswith("test_"):
        src = basename[5:]
        candidates.append(f"{dirname}/{src}" if dirname else src)
        if parent:
            candidates.append(f"{parent}/{src}")

    if basename.endswith("_test.py"):
        src = basename[:-8] + ".py"
        candidates.append(f"{dirname}/{src}" if dirname else src)
        if parent:
            candidates.append(f"{parent}/{src}")

    for c in candidates:
        if c in production_set:
            return c

    return match_production_by_basename(
        test_path,
        production_set,
        {os.path.basename(c) for c in candidates},
    )


def strip_test_markers(basename: str) -> str | None:
    """Strip Python test naming markers to derive a source basename."""
    if basename.startswith("test_"):
        return basename[5:]
    suffix = "_test.py"
    if basename.endswith(suffix):
        stem = basename[: -len(suffix)]
        return f"{stem}.py"
    return None


def strip_comments(content: str) -> str:
    """Strip Python comments while respecting string literals."""
    return "\n".join(_strip_py_comment(line) for line in content.splitlines())

def promote_owner_covered_files(
    directly_tested: set[str],
    transitively_tested: set[str],
    production_files: set[str] | None = None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Credit Python split/package children exercised through a tested owner.

    Behavioral tests routinely target the owner module (a facade like a deps
    builder or a package ``__init__.py``) while its implementation lives in
    split sibling modules or a subpackage. Requiring a per-child test rewards
    file locality, not coverage. Only candidates already reachable
    transitively from a directly tested owner are promoted, and only under
    Python's own split conventions: a package owner covers its descendants, a
    module owner covers ``<owner-stem>_*.py`` siblings it imports. Unrelated
    dependencies stay transitive coverage gaps.
    """

    def _read(source: str) -> str | None:
        if read_text_fn is not None:
            try:
                return read_text_fn(source)
            except OSError:
                return None
        try:
            return Path(source).read_text()
        except (OSError, UnicodeDecodeError):
            return None

    promoted: set[str] = set()
    for owner in directly_tested:
        owner_path = Path(owner.replace(os.sep, "/"))
        content = _read(owner)
        if not content:
            continue
        for spec in parse_test_import_specs(content, owner):
            resolved = resolve_import_spec(spec, owner, production_files or set())
            if resolved is None or resolved not in transitively_tested:
                continue
            if resolved in promoted:
                continue
            resolved_path = Path(resolved.replace(os.sep, "/"))
            if owner_path.name == "__init__.py":
                if owner_path.parent in resolved_path.parents:
                    promoted.add(resolved)
            elif (
                resolved_path.parent == owner_path.parent
                and resolved_path.name.startswith(f"{owner_path.stem}_")
            ):
                promoted.add(resolved)
    return promoted


def _strip_py_comment(line: str) -> str:
    """Strip Python # comments while respecting string literals."""
    in_str = None
    for i, ch in enumerate(line):
        if in_str:
            if ch == "\\" and i + 1 < len(line):
                continue
            if ch == in_str:
                in_str = None
        elif ch in ('"', "'"):
            in_str = ch
        elif ch == "#" and not in_str:
            return line[:i]
    return line
