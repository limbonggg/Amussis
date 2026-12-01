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
    """Best-effort module-spec to source-file resolution for direct imports."""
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

        script_name = normalized_spec.rsplit("/", 1)[-1]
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


def parse_test_import_specs(content: str) -> list[str]:
    """Extract import specs from Python test content.

    For ``from package import name``, emits both ``package`` and
    ``package.name`` so that submodule imports (e.g.
    ``from amussis.engine._state import filtering``) resolve to
    the submodule file rather than just the package ``__init__.py``.
    """
    specs: list[str] = []
    for m in PY_IMPORT_RE.finditer(content):
        if m.group(3):
            specs.append(m.group(3))
        elif m.group(1):
            package = m.group(1)
            imported_name = m.group(2)
            specs.append(package)
            if imported_name:
                specs.append(f"{package}.{imported_name}")
    if any(loader in content for loader in PY_DYNAMIC_TEST_LOADERS):
        specs.extend(_parse_dynamic_script_specs(content))
    return specs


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
        for spec in parse_test_import_specs(content):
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
