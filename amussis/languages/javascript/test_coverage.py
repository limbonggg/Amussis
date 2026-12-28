"""JavaScript-specific test coverage heuristics and mappings."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.discovery.paths import get_project_root, get_src_path
from amussis.base.text_utils import strip_c_style_comments as strip_comments
from amussis.languages._framework.base.test_coverage_support import (
    JS_ASSERT_PATTERN_SOURCES,
    MOCK_PATTERN_SOURCES,
    SNAPSHOT_PATTERN_SOURCES,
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

JS_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s+|\bimport\s*\(\s*|\bimport\s+)(?:type\s+)?['\"]([^'\"]+)['\"]""",
    re.MULTILINE,
)
JS_REEXPORT_RE = re.compile(
    r"""^export\s+(?:\{[^}]*\}|\*)\s+from\s+['\"]([^'\"]+)['\"]""", re.MULTILINE
)

ASSERT_PATTERNS = compile_patterns(JS_ASSERT_PATTERN_SOURCES)
MOCK_PATTERNS = compile_patterns(MOCK_PATTERN_SOURCES)
SNAPSHOT_PATTERNS = compile_patterns(SNAPSHOT_PATTERN_SOURCES)
TEST_FUNCTION_RE = re.compile(r"""(?:it|test)\s*\(\s*['\"]""")
BARREL_BASENAMES = {"index.js", "index.jsx", "index.mjs", "index.cjs"}
_JS_EXTENSIONS = ["", ".js", ".jsx", ".mjs", ".cjs", "/index.js", "/index.jsx", "/index.mjs", "/index.cjs"]
_CATEGORY_DIRS = {"unit", "integration", "e2e", "functional", "smoke"}
logger = logging.getLogger(__name__)


def _advance_block_comment(stripped: str, in_block_comment: bool) -> tuple[bool, bool]:
    if in_block_comment:
        return "*/" not in stripped, True
    if not stripped.startswith("/*"):
        return False, False
    return "*/" not in stripped, True


def _is_blank_or_line_comment(stripped: str) -> bool:
    return not stripped or stripped.startswith("//")


def _advance_brace_context(stripped: str, brace_depth: int) -> tuple[bool, int]:
    brace_depth += stripped.count("{") - stripped.count("}")
    if brace_depth <= 0:
        return False, 0
    return True, brace_depth


def _opening_brace_line(stripped: str) -> tuple[bool, bool]:
    if re.match(r"import\s+", stripped):
        return True, "{" in stripped and "}" not in stripped
    if re.match(r"export\s+\{", stripped):
        return True, "}" not in stripped
    return False, False


def _apply_opening_brace_line(
    stripped: str, brace_context: bool, brace_depth: int
) -> tuple[bool, bool, int]:
    handled, enters_brace = _opening_brace_line(stripped)
    if not handled:
        return False, brace_context, brace_depth
    if not enters_brace:
        return True, brace_context, brace_depth
    return True, True, stripped.count("{") - stripped.count("}")


def _is_non_logic_line(stripped: str) -> bool:
    if re.match(r"export\s+\*\s*(?:as\s+\w+\s+)?from\s+", stripped):
        return True
    return bool(re.match(r"^[}\])\s;,]*$", stripped))


def has_testable_logic(filepath: str, content: str) -> bool:
    """Return True if a JavaScript file has runtime logic worth testing."""
    in_block_comment = False
    brace_context = False
    brace_depth = 0

    for line in content.splitlines():
        stripped = line.strip()
        in_block_comment, skip = _advance_block_comment(stripped, in_block_comment)
        if skip:
            continue
        if _is_blank_or_line_comment(stripped):
            continue
        if brace_context:
            brace_context, brace_depth = _advance_brace_context(stripped, brace_depth)
            continue
        handled, brace_context, brace_depth = _apply_opening_brace_line(
            stripped, brace_context, brace_depth
        )
        if handled:
            continue
        if _is_non_logic_line(stripped):
            continue
        return True

    return False


def _import_base(spec: str, test_path: str) -> Path | None:
    if spec.startswith("@/") or spec.startswith("~/"):
        return get_src_path() / spec[2:]
    if spec.startswith("."):
        test_dir = Path(test_path).parent
        return (test_dir / spec).resolve()
    return None


def _resolve_import_candidate(
    base: Path,
    ext: str,
    production_files: set[str],
    *,
    spec: str,
    test_path: str,
) -> str | None:
    raw = str(base) + ext
    candidate = str(Path(raw))
    if candidate in production_files:
        return candidate
    rel_candidate = relative_if_under_root(candidate, get_project_root)
    if rel_candidate in production_files:
        return rel_candidate
    try:
        resolved = str(Path(raw).resolve())
    except OSError as exc:
        log_best_effort_failure(
            logger,
            f"resolve JavaScript import specifier {spec} from {test_path}",
            exc,
        )
        return None
    return match_resolved_source(resolved, production_files, get_project_root)


def resolve_import_spec(
    spec: str, test_path: str, production_files: set[str]
) -> str | None:
    """Resolve a JavaScript import specifier to a production file path."""
    base = _import_base(spec, test_path)
    if base is None:
        return None
    return first_resolved_candidate(
        _JS_EXTENSIONS,
        lambda ext: _resolve_import_candidate(
            base, ext, production_files, spec=spec, test_path=test_path
        ),
    )


parse_test_import_specs = make_import_spec_parser(JS_IMPORT_RE)


def resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    *,
    read_text_fn: ReadTextFn | None = None,
) -> set[str]:
    """Resolve one-hop JavaScript barrel re-exports to concrete production files."""
    if read_text_fn is not None:
        content = read_text_fn(filepath)
        if content is None:
            return set()
    else:
        try:
            content = Path(filepath).read_text()
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(
                logger, f"read barrel re-export source {filepath}", exc
            )
            return set()

    results = set()
    for match in JS_REEXPORT_RE.finditer(content):
        spec = match.group(1)
        resolved = resolve_import_spec(spec, filepath, production_files)
        if resolved:
            results.add(resolved)
    return results


def _naming_candidates(basename: str, dirname: str, parent: str) -> list[str]:
    candidates: list[str] = []
    for pattern in (".test.", ".spec."):
        if pattern in basename:
            src = basename.replace(pattern, ".")
            candidates.append(os.path.join(dirname, src))
            if parent:
                candidates.append(os.path.join(parent, src))
    return candidates


def _strip_test_marker_loop(basename: str) -> str:
    for marker in (".test.", ".spec."):
        if marker in basename:
            basename = basename.replace(marker, ".")
    return basename


def _tests_directory_candidate(test_path: str) -> str | None:
    parts = Path(test_path).parts
    if "__tests__" not in parts:
        return None
    tests_idx = parts.index("__tests__")
    prefix = os.path.join(*parts[:tests_idx]) if tests_idx > 0 else ""
    suffix_parts = list(parts[tests_idx + 1 :])
    while suffix_parts and suffix_parts[0] in _CATEGORY_DIRS:
        suffix_parts.pop(0)
    if not suffix_parts:
        return None
    suffix_parts[-1] = _strip_test_marker_loop(suffix_parts[-1])
    if prefix:
        return os.path.join(prefix, *suffix_parts)
    return os.path.join(*suffix_parts)


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map a JavaScript test file path to a production file by naming convention.

    Handles nested ``__tests__`` directories such as
    ``src/__tests__/unit/utils/foo.test.mjs`` -> ``src/utils/foo.mjs``.
    """
    basename = os.path.basename(test_path)
    dirname = os.path.dirname(test_path)
    parent = os.path.dirname(dirname)

    candidates = _naming_candidates(basename, dirname, parent)
    tests_candidate = _tests_directory_candidate(test_path)
    if tests_candidate is not None:
        candidates.append(tests_candidate)

    dir_basename = os.path.basename(dirname)
    if dir_basename == "__tests__" and parent:
        candidates.append(os.path.join(parent, basename))

    return match_source_candidate(test_path, production_set, candidates)
