"""TypeScript-specific test coverage heuristics and mappings."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.paths import get_project_root, get_src_path
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.text_utils import strip_c_style_comments
from amussis.languages._framework.base.test_source_mapping import (
    match_production_by_basename,
)
from amussis.languages.typescript.detectors.deps.resolve import (
    find_tsconfig_root,
    load_tsconfig_paths,
    resolve_alias,
)

TS_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s+|\bimport\s*\(\s*|\brequire\s*\(\s*|\bimport\s+)(?:type\s+)?['\"]([^'\"]+)['\"]""",
    re.MULTILINE,
)
TS_REEXPORT_RE = re.compile(
    r"""^\s*export\s+(?:\*(?:\s+as\s+[\w$]+)?|\{[^}]*\})\s+from\s+['\"]([^'\"]+)['\"]""",
    re.MULTILINE,
)

ASSERT_PATTERNS = [
    re.compile(p)
    for p in [
        r"expect\(",
        r"\bexpectTypeOf(?:\s*<[^;()]+>)?\s*\(",
        r"assert\.",
        r"\bassert(?:[A-Z]\w*)?\(",
        r"\.should\.",
        r"\b(?:getBy|findBy|getAllBy|findAllBy)\w+\(",
        r"\bwaitFor\(",
        r"\.toBeInTheDocument\(",
        r"\.toBeVisible\(",
        r"\.toHaveTextContent\(",
        r"\.toHaveAttribute\(",
    ]
]
MOCK_PATTERNS = [
    re.compile(p)
    for p in [
        r"jest\.mock\(",
        r"jest\.spyOn\(",
        r"vi\.mock\(",
        r"vi\.spyOn\(",
        r"sinon\.",
    ]
]
SNAPSHOT_PATTERNS = [
    re.compile(p)
    for p in [
        r"toMatchSnapshot",
        r"toMatchInlineSnapshot",
    ]
]
TEST_FUNCTION_RE = re.compile(r"""(?:it|test)\s*\(\s*['\"]""")
PLACEHOLDER_LABEL_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bcoverage smoke\b",
        r"\bdirect test coverage entry\b",
        r"\bplaceholder\b",
    ]
]
EXPECT_COMPARISON_RE = re.compile(
    r"""expect\(\s*(?P<left>[^)]+?)\s*\)\s*\.(?:toBe|toEqual|toStrictEqual)\(\s*(?P<right>[^)]+?)\s*\)"""
)
EXPECT_TO_BE_DEFINED_RE = re.compile(r"""\.toBeDefined\s*\(""")

BARREL_BASENAMES = {"index.ts", "index.tsx"}
_TS_EXTENSIONS = ["", ".ts", ".tsx", "/index.ts", "/index.tsx"]
logger = logging.getLogger(__name__)


def _relative_if_under_root(path_str: str) -> str:
    """Return project-relative path when possible; else return original."""
    try:
        return str(Path(path_str).resolve().relative_to(get_project_root())).replace(
            "\\", "/"
        )
    except (OSError, ValueError):
        return path_str


def has_testable_logic(filepath: str, content: str) -> bool:
    """Return True if a TypeScript file has runtime logic worth testing."""
    if filepath.endswith(".d.ts"):
        return False

    in_block_comment = False
    brace_context = False
    brace_depth = 0

    for line in content.splitlines():
        stripped = line.strip()

        if in_block_comment:
            if "*/" in stripped:
                in_block_comment = False
            continue
        if stripped.startswith("/*"):
            if "*/" not in stripped:
                in_block_comment = True
            continue

        if not stripped or stripped.startswith("//"):
            continue

        if brace_context:
            brace_depth += stripped.count("{") - stripped.count("}")
            if brace_depth <= 0:
                brace_context = False
                brace_depth = 0
            continue

        if re.match(r"(?:export\s+)?(?:type|interface)\s+\w+", stripped):
            opens = stripped.count("{")
            closes = stripped.count("}")
            if opens > closes:
                brace_context = True
                brace_depth = opens - closes
            continue

        if re.match(r"import\s+", stripped):
            if "{" in stripped and "}" not in stripped:
                brace_context = True
                brace_depth = stripped.count("{") - stripped.count("}")
            continue

        if re.match(r"export\s+(?:type\s+)?\{", stripped):
            if "}" not in stripped:
                brace_context = True
                brace_depth = stripped.count("{") - stripped.count("}")
            continue
        if re.match(r"export\s+\*\s*(?:as\s+\w+\s+)?from\s+", stripped):
            continue

        if re.match(r"export\s+default\s+(?:type|interface)\s+", stripped):
            opens = stripped.count("{")
            closes = stripped.count("}")
            if opens > closes:
                brace_context = True
                brace_depth = opens - closes
            continue

        if re.match(r"declare\s+", stripped):
            opens = stripped.count("{")
            closes = stripped.count("}")
            if opens > closes:
                brace_context = True
                brace_depth = opens - closes
            continue

        if re.match(r"^[}\])\s;,]*$", stripped):
            continue

        return True

    return False


def resolve_import_spec(
    spec: str, test_path: str, production_files: set[str]
) -> str | None:
    """Resolve a TypeScript import specifier to a production file path."""
    project_root = get_project_root()
    importer = Path(test_path)
    if not importer.is_absolute():
        importer = project_root / importer
    if spec.startswith("."):
        base = (importer.parent / spec).resolve()
    else:
        config_root = find_tsconfig_root(importer.parent, project_root)
        if any(
            (config_root / name).is_file()
            for name in ("tsconfig.json", "tsconfig.app.json", "jsconfig.json")
        ):
            base = resolve_alias(spec, load_tsconfig_paths(config_root), config_root)
        elif spec.startswith(("@/", "~/")):
            base = get_src_path() / spec[2:]
        else:
            base = None
        if base is None:
            return None

    for ext in _TS_EXTENSIONS:
        candidate = str(Path(str(base) + ext))
        if candidate in production_files:
            return candidate
        rel_candidate = _relative_if_under_root(candidate)
        if rel_candidate in production_files:
            return rel_candidate
        try:
            resolved = str(Path(str(base) + ext).resolve())
            if resolved in production_files:
                return resolved
            rel_resolved = _relative_if_under_root(resolved)
            if rel_resolved in production_files:
                return rel_resolved
        except OSError as exc:
            log_best_effort_failure(
                logger,
                f"resolve TypeScript import specifier {spec} from {test_path}",
                exc,
            )
    return None


def parse_test_import_specs(content: str, test_path: str = "") -> list[str]:
    """Extract import specs from TypeScript test content."""
    return [m.group(1) for m in TS_IMPORT_RE.finditer(content) if m.group(1)]


def resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Resolve TypeScript barrel re-export chains to concrete production files.

    Monorepo barrels chain (``index.ts`` -> ``feature/index.ts`` ->
    implementation), and the engine expands barrels from a single scan, so a
    one-hop resolver credits only the intermediate barrel and leaves the
    implementation modules behind it flagged ``transitive_only``. Every hop
    here follows an explicit ``export ... from`` statement, so the closure
    stays limited to modules the importing test genuinely reaches.
    """

    def _read(source: str) -> str | None:
        if read_text_fn is not None:
            return read_text_fn(source)
        try:
            return Path(source).read_text()
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(
                logger, f"read barrel re-export source {source}", exc
            )
            return None

    results: set[str] = set()
    visited = {filepath}
    pending = [filepath]
    while pending:
        current = pending.pop()
        content = _read(current)
        if content is None:
            continue
        for match in TS_REEXPORT_RE.finditer(strip_c_style_comments(content)):
            resolved = resolve_import_spec(match.group(1), current, production_files)
            if not resolved:
                continue
            results.add(resolved)
            if os.path.basename(resolved) in BARREL_BASENAMES and resolved not in visited:
                visited.add(resolved)
                pending.append(resolved)
    return results


_TS_SOURCE_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")


def _cross_extension_candidates(src_basename: str) -> list[str]:
    """Yield the basename with each TS/JS extension swapped in."""
    stem, ext = os.path.splitext(src_basename)
    if ext not in _TS_SOURCE_EXTENSIONS:
        return [src_basename]
    return [stem + alt for alt in _TS_SOURCE_EXTENSIONS]


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map a TypeScript test file path to a production file by naming convention."""
    basename = os.path.basename(test_path)
    dirname = os.path.dirname(test_path)
    parent = os.path.dirname(dirname)

    candidates: list[str] = []

    for pattern in (".test.", ".spec."):
        if pattern in basename:
            src = basename.replace(pattern, ".")
            for alt in _cross_extension_candidates(src):
                candidates.append(os.path.join(dirname, alt))
                if parent:
                    candidates.append(os.path.join(parent, alt))

    dir_basename = os.path.basename(dirname)
    if dir_basename == "__tests__" and parent:
        candidates.append(os.path.join(parent, basename))

    for c in candidates:
        if c in production_set:
            return c

    return match_production_by_basename(
        test_path,
        production_set,
        {os.path.basename(c) for c in candidates},
    )


def strip_test_markers(basename: str) -> str | None:
    """Strip TypeScript test naming markers to derive a source basename.

    Returns the direct replacement (e.g. ``Foo.test.ts`` → ``Foo.ts``).
    Cross-extension matching (``Foo.test.ts`` → ``Foo.tsx``) is handled by
    ``map_test_to_source`` which tries all TS/JS extensions.
    """
    for marker in (".test.", ".spec."):
        if marker in basename:
            return basename.replace(marker, ".")
    return None


def strip_comments(content: str) -> str:
    """Strip C-style comments for test quality analysis."""
    return strip_c_style_comments(content)


def _normalize_tautology_token(token: str) -> str | None:
    value = token.strip().rstrip(";")
    if not value:
        return None
    if value in {"true", "false", "null", "undefined"}:
        return value
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
        return str(float(value)) if "." in value else str(int(value))
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'", "`"}:
        return f"str:{value[1:-1]}"
    return None


def is_placeholder_test(content: str, *, assertions: int, test_functions: int) -> bool:
    """Heuristic for synthetic coverage-smoke tests with tautological assertions."""
    if assertions <= 0 or test_functions <= 0:
        return False

    tautological = 0
    weak_to_be_defined = 0
    for line in content.splitlines():
        match = EXPECT_COMPARISON_RE.search(line)
        if not match:
            if EXPECT_TO_BE_DEFINED_RE.search(line):
                weak_to_be_defined += 1
            continue
        left = _normalize_tautology_token(match.group("left"))
        right = _normalize_tautology_token(match.group("right"))
        if left is not None and left == right:
            tautological += 1

    if tautological == 0 and weak_to_be_defined == 0:
        return False

    has_placeholder_label = any(p.search(content) for p in PLACEHOLDER_LABEL_PATTERNS)
    if tautological > 0:
        if tautological >= assertions and (
            has_placeholder_label or assertions <= test_functions
        ):
            return True
        if has_placeholder_label and (tautological / max(assertions, 1)) >= 0.5:
            return True
    if weak_to_be_defined >= assertions:
        dynamic_import_calls = len(re.findall(r"\bimport\s*\(", content))
        if has_placeholder_label or dynamic_import_calls >= 3:
            return True
    return False
