"""TypeScript-specific test coverage heuristics and mappings."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.paths import get_project_root, get_src_path
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.text_utils import strip_c_style_comments as strip_comments
from amussis.languages._framework.base.test_coverage_support import (
    MOCK_PATTERN_SOURCES,
    SNAPSHOT_PATTERN_SOURCES,
    TS_ASSERT_PATTERN_SOURCES,
    ReadTextFn,
    compile_patterns,
    first_resolved_candidate,
    make_import_spec_parser,
    match_resolved_source,
    match_source_candidate,
    relative_if_under_root,
    strip_js_test_markers as strip_test_markers,
)
from amussis.languages._framework.base.test_quality import (
    is_placeholder_test as is_placeholder_test,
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

ASSERT_PATTERNS = compile_patterns(TS_ASSERT_PATTERN_SOURCES)
MOCK_PATTERNS = compile_patterns(MOCK_PATTERN_SOURCES)
SNAPSHOT_PATTERNS = compile_patterns(SNAPSHOT_PATTERN_SOURCES)
TEST_FUNCTION_RE = re.compile(r"""(?:it|test)\s*\(\s*['\"]""")
BARREL_BASENAMES = {"index.ts", "index.tsx"}
_TS_EXTENSIONS = ["", ".ts", ".tsx", "/index.ts", "/index.tsx"]
logger = logging.getLogger(__name__)


def _consume_comment_line(
    stripped: str, in_block_comment: bool
) -> tuple[bool, bool]:
    if in_block_comment:
        if "*/" in stripped:
            return False, True
        return True, True
    if stripped.startswith("/*"):
        return "*/" not in stripped, True
    return False, False


def _multi_line_brace_depth(stripped: str) -> int | None:
    opens = stripped.count("{")
    closes = stripped.count("}")
    if opens > closes:
        return opens - closes
    return None


def _is_type_declaration_line(stripped: str) -> bool:
    return bool(
        re.match(r"(?:export\s+)?(?:type|interface)\s+\w+", stripped)
        or re.match(r"export\s+default\s+(?:type|interface)\s+", stripped)
        or re.match(r"declare\s+", stripped)
    )


def _is_skipped_header_line(stripped: str) -> bool:
    return bool(
        _is_type_declaration_line(stripped)
        or re.match(r"import\s+", stripped)
        or re.match(r"export\s+(?:type\s+)?\{", stripped)
        or re.match(r"export\s+\*\s*(?:as\s+\w+\s+)?from\s+", stripped)
        or re.match(r"^[}\])\s;,]*$", stripped)
    )


def _header_brace_depth(stripped: str) -> int | None:
    if _is_type_declaration_line(stripped):
        return _multi_line_brace_depth(stripped)
    if re.match(r"import\s+", stripped):
        if "{" in stripped and "}" not in stripped:
            return stripped.count("{") - stripped.count("}")
        return None
    if re.match(r"export\s+(?:type\s+)?\{", stripped):
        if "}" not in stripped:
            return stripped.count("{") - stripped.count("}")
        return None
    return None


def _consume_brace_or_header_line(
    stripped: str, brace_context: bool, brace_depth: int
) -> tuple[bool, bool, int]:
    if brace_context:
        brace_depth += stripped.count("{") - stripped.count("}")
        if brace_depth <= 0:
            return True, False, 0
        return True, True, brace_depth
    if not _is_skipped_header_line(stripped):
        return False, brace_context, brace_depth
    depth = _header_brace_depth(stripped)
    if depth is None:
        return True, brace_context, brace_depth
    return True, True, depth


def has_testable_logic(filepath: str, content: str) -> bool:
    """Return True if a TypeScript file has runtime logic worth testing."""
    if filepath.endswith(".d.ts"):
        return False

    in_block_comment = False
    brace_context = False
    brace_depth = 0

    for line in content.splitlines():
        stripped = line.strip()

        in_block_comment, consumed = _consume_comment_line(
            stripped, in_block_comment
        )
        if consumed:
            continue

        if not stripped or stripped.startswith("//"):
            continue

        consumed, brace_context, brace_depth = _consume_brace_or_header_line(
            stripped, brace_context, brace_depth
        )
        if consumed:
            continue

        return True

    return False


def _resolve_alias_base(
    spec: str, importer_parent: Path, project_root: Path
) -> Path | None:
    config_root = find_tsconfig_root(importer_parent, project_root)
    if any(
        (config_root / name).is_file()
        for name in ("tsconfig.json", "tsconfig.app.json", "jsconfig.json")
    ):
        return resolve_alias(spec, load_tsconfig_paths(config_root), config_root)
    if spec.startswith(("@/", "~/")):
        return get_src_path() / spec[2:]
    return None


def _resolve_spec_base(
    spec: str, importer: Path, project_root: Path
) -> Path | None:
    if spec.startswith("."):
        return (importer.parent / spec).resolve()
    return _resolve_alias_base(spec, importer.parent, project_root)


def _matching_import_candidate(
    base: Path, ext: str, production_files: set[str]
) -> str | None:
    candidate = str(Path(str(base) + ext))
    if candidate in production_files:
        return candidate
    rel_candidate = relative_if_under_root(candidate, get_project_root)
    if rel_candidate in production_files:
        return rel_candidate
    return None


@dataclass(frozen=True)
class _ImportSpecContext:
    """Identity of one import-resolution request for failure diagnostics."""

    spec: str
    test_path: str

    def failure_message(self) -> str:
        return f"resolve TypeScript import specifier {self.spec} from {self.test_path}"


def _resolved_import_candidate(
    base: Path,
    ext: str,
    production_files: set[str],
    context: _ImportSpecContext,
) -> str | None:
    try:
        resolved = str(Path(str(base) + ext).resolve())
    except OSError as exc:
        log_best_effort_failure(logger, context.failure_message(), exc)
        return None
    return match_resolved_source(resolved, production_files, get_project_root)


def _resolve_extension_candidate(
    base: Path,
    ext: str,
    production_files: set[str],
    context: _ImportSpecContext,
) -> str | None:
    candidate = _matching_import_candidate(base, ext, production_files)
    if candidate is not None:
        return candidate
    return _resolved_import_candidate(base, ext, production_files, context)


def resolve_import_spec(
    spec: str, test_path: str, production_files: set[str]
) -> str | None:
    """Resolve a TypeScript import specifier to a production file path."""
    project_root = get_project_root()
    importer = Path(test_path)
    if not importer.is_absolute():
        importer = project_root / importer
    base = _resolve_spec_base(spec, importer, project_root)
    if base is None:
        return None

    context = _ImportSpecContext(spec=spec, test_path=test_path)
    return first_resolved_candidate(
        _TS_EXTENSIONS,
        lambda ext: _resolve_extension_candidate(base, ext, production_files, context),
    )


parse_test_import_specs = make_import_spec_parser(TS_IMPORT_RE)


def resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    *,
    read_text_fn: ReadTextFn | None = None,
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
        for match in TS_REEXPORT_RE.finditer(strip_comments(content)):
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


def _test_name_candidates(
    basename: str, dirname: str, parent: str
) -> list[str]:
    candidates: list[str] = []
    for pattern in (".test.", ".spec."):
        if pattern not in basename:
            continue
        src = basename.replace(pattern, ".")
        for alt in _cross_extension_candidates(src):
            candidates.append(os.path.join(dirname, alt))
            if parent:
                candidates.append(os.path.join(parent, alt))
    return candidates


def _tests_dir_candidates(
    dirname: str, parent: str, basename: str
) -> list[str]:
    if os.path.basename(dirname) == "__tests__" and parent:
        return [os.path.join(parent, basename)]
    return []


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map a TypeScript test file path to a production file by naming convention."""
    basename = os.path.basename(test_path)
    dirname = os.path.dirname(test_path)
    parent = os.path.dirname(dirname)
    candidates = _test_name_candidates(basename, dirname, parent)
    candidates.extend(_tests_dir_candidates(dirname, parent, basename))

    return match_source_candidate(test_path, production_set, candidates)
