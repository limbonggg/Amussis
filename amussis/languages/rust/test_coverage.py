"""Rust-specific test coverage heuristics and mappings."""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from amussis.languages.rust._source_cache import masked_views_of, stripped_of
from amussis.languages.rust.support import (
    RustProductionFileIndex,
    build_production_file_index,
    build_workspace_package_index,
    build_production_file_index,
    describe_rust_file,
    find_workspace_root,
    iter_mod_targets,
    iter_use_specs,
    iter_include_files,
    match_production_candidate,
    normalize_rust_body,
    read_text_or_none,
    resolve_barrel_targets,
    resolve_mod_declaration,
    resolve_use_spec,
    resolve_include_file,
    read_text_or_none,
)

ASSERT_PATTERNS = [
    re.compile(pattern)
    for pattern in [
        r"\bassert!",
        r"\bassert_eq!",
        r"\bassert_ne!",
        r"\bdebug_assert!",
        r"\bmatches!",
        r"\binsta::assert_",
        r"\bassert_[A-Za-z0-9_]*\s*\(",
    ]
]
MOCK_PATTERNS = [
    re.compile(pattern)
    for pattern in [
        r"\bmockall::",
        r"\bmockito::",
        r"\bwiremock::",
        r"\bDouble\b",
    ]
]
SNAPSHOT_PATTERNS = [re.compile(r"\binsta::assert_")]
TEST_FUNCTION_RE = re.compile(
    r"(?m)^\s*#\s*\[\s*(?:[A-Za-z_]\w*(?:::\w+)*::)?(?:test|rstest|test_case)(?:\s*\(|\s*\])"
    r"|#\s*\[\s*cfg_attr\s*\([^\]]*\btest\b"
)
BARREL_BASENAMES: set[str] = {"lib.rs"}

_INLINE_TEST_RE = re.compile(
    r"(?m)#\s*\[\s*(?:cfg\s*\(\s*test\s*\)"
    r"|(?:[A-Za-z_]\w*(?:::\w+)*::)?(?:test|rstest|test_case)(?:\s*\(|\s*\]))"
)
_LOGIC_RE = re.compile(
    r"(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?"
    r"(?:fn|struct|enum|trait|impl)\b"
)


def has_testable_logic(filepath: str, content: str) -> bool:
    """Return True when a Rust file contains runtime logic worth testing."""
    path = filepath.replace("\\", "/")
    parts = PurePosixPath(path).parts
    if (
        any(part == "tests" or part.endswith("_tests") for part in parts)
        or "/examples/" in path
        or "/benches/" in path
    ):
        return False
    return bool(_LOGIC_RE.search(stripped_of(content)))


def _read_source_text(
    read_text_fn: Callable[[str], str | None] | None, source: str
) -> str | None:
    if read_text_fn is None:
        return read_text_or_none(source)
    try:
        return read_text_fn(source)
    except OSError:
        return None


def _owner_root_for(owner: str) -> PurePosixPath | None:
    path = PurePosixPath(owner.replace("\\", "/"))
    if path.name in {"lib.rs", "main.rs"}:
        return None
    return path.parent if path.name == "mod.rs" else path.with_suffix("")


def _owner_roots(directly_tested: set[str]) -> list[PurePosixPath]:
    roots: list[PurePosixPath] = []
    for owner in directly_tested:
        root = _owner_root_for(owner)
        if root is not None:
            roots.append(root)
    return roots


def _record_mod_declarations(
    parent: str,
    content: str,
    production_files: set[str],
    production_index: RustProductionFileIndex,
    declared_owner: dict[str, str],
    path_declared_owner: dict[str, str],
) -> None:
    for module_name, declared_path in iter_mod_targets(content):
        target = resolve_mod_declaration(
            module_name,
            parent,
            production_files,
            declared_path=declared_path,
            production_index=production_index,
        )
        if target:
            declared_owner[target] = parent
            if declared_path:
                path_declared_owner[target] = parent


def _declared_owner_maps(
    directly_tested: set[str],
    production_files: set[str] | None,
    read_text_fn: Callable[[str], str | None] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    declared_owner: dict[str, str] = {}
    path_declared_owner: dict[str, str] = {}
    if not production_files:
        return declared_owner, path_declared_owner
    production_index = _production_index_for(frozenset(production_files))
    for parent in production_files:
        content = _read_source_text(read_text_fn, parent)
        if content is not None:
            _record_mod_declarations(
                parent,
                content,
                production_files,
                production_index,
                declared_owner,
                path_declared_owner,
            )
    return declared_owner, path_declared_owner


def _direct_declaring_owners(
    directly_tested: set[str], owner_by_target: dict[str, str]
) -> set[str]:
    owners: set[str] = set()
    for target in directly_tested:
        owner = owner_by_target.get(target)
        if owner is not None:
            owners.add(owner)
    return owners


def _is_crate_root(path_str: str) -> bool:
    return PurePosixPath(path_str.replace("\\", "/")).name in {"lib.rs", "main.rs"}


def _promoted_via_declared_owner(
    candidate: str,
    declared_owner: dict[str, str],
    direct_declaring_owners: set[str],
    path_declared_owner: dict[str, str],
    direct_path_declaring_owners: set[str],
) -> bool:
    declaring = declared_owner.get(candidate)
    if declaring is None:
        return False
    # Plain `mod` siblings keep promotion only under a non-crate-root
    # declaring parent; a crate root declaring 20-50 top modules must not
    # promote every sibling because one was tested. `#[path]`-declared
    # siblings (the bin + path-mod pattern) keep promotion even under a
    # crate root, scoped to parents that declared a tested file via #[path].
    if not _is_crate_root(declaring) and declaring in direct_declaring_owners:
        return True
    return path_declared_owner.get(candidate) in direct_path_declaring_owners


def _under_owner_root(
    path: PurePosixPath, owner_roots: list[PurePosixPath]
) -> bool:
    for owner_root in owner_roots:
        try:
            relative = path.relative_to(owner_root)
        except ValueError:
            continue
        if relative.parts:
            return True
    return False


def promote_owner_covered_files(
    directly_tested: set[str],
    transitively_tested: set[str],
    production_files: set[str] | None = None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Credit Rust child modules exercised through a tested owner boundary.

    Rust commonly keeps behavioral tests beside ``domain.rs`` while splitting
    its implementation into ``domain/*.rs``. Requiring duplicate test modules
    in every child rewards file locality instead of behavioral coverage. Only
    descendants of a directly tested non-crate-root module are promoted;
    unrelated dependencies remain transitive coverage gaps.
    """
    owner_roots = _owner_roots(directly_tested)
    declared_owner, path_declared_owner = _declared_owner_maps(
        directly_tested, production_files, read_text_fn
    )
    direct_declaring_owners: set[str] = set()
    direct_path_declaring_owners: set[str] = set()
    if production_files:
        direct_declaring_owners = _direct_declaring_owners(
            directly_tested, declared_owner
        )
        direct_path_declaring_owners = _direct_declaring_owners(
            directly_tested, path_declared_owner
        )

    promoted: set[str] = set()
    for candidate in transitively_tested:
        if _promoted_via_declared_owner(
            candidate,
            declared_owner,
            direct_declaring_owners,
            path_declared_owner,
            direct_path_declaring_owners,
        ):
            promoted.add(candidate)
            continue
        path = PurePosixPath(candidate.replace("\\", "/"))
        if _under_owner_root(path, owner_roots):
            promoted.add(candidate)
    return promoted


def has_inline_tests(_filepath: str, content: str) -> bool:
    """Return True when a Rust file embeds inline unit tests.

    Comments and string/char literals are masked first so a commented-out
    test or a doc-snippet string cannot credit its own file as tested.
    """
    masked = masked_views_of(content)[1]
    return bool(_INLINE_TEST_RE.search(masked))


_MAIN_FN_RE = re.compile(r"(?m)^\s*(?:pub\s+)?(?:async\s+)?fn\s+main\s*\(")


def _brace_depth_before(masked: str, index: int) -> int:
    depth = 0
    for char in masked[:index]:
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
    return depth


def _main_match_has_body(masked: str, match: re.Match[str]) -> bool:
    tail = masked[match.end() :]
    close = tail.find(")")
    if close == -1:
        return False
    rest = tail[close + 1 :]
    brace = rest.find("{")
    semi = rest.find(";")
    return brace != -1 and (semi == -1 or brace < semi)


def _has_item_level_main(content: str) -> bool:
    """True when a masked file defines `fn main` at brace depth 0 with a body.

    Trait declarations (`fn main(&self);`) and string/comment mentions are
    excluded: comments/strings are masked first, and a declaration ending in
    `;` (no body block) does not count as an entrypoint.
    """
    masked = masked_views_of(content)[1]
    for match in _MAIN_FN_RE.finditer(masked):
        if _brace_depth_before(masked, match.start()) != 0:
            continue
        if _main_match_has_body(masked, match):
            return True
    return False


def is_runtime_entrypoint(filepath: str, content: str) -> bool:
    """Best-effort Rust runtime entrypoint detection for no-tests classification.

    Path buckets (`src/main.rs`, `src/bin/`, `build.rs`) are authoritative.
    The content fallback requires an item-level `fn main` with a body on
    comment/string-masked text, so trait declarations and literal mentions
    cannot exempt a file from no-tests classification.
    """
    normalized = filepath.replace("\\", "/").lstrip("./")
    if (
        normalized == "src/main.rs"
        or normalized.endswith("/src/main.rs")
        or "/src/bin/" in normalized
    ):
        return True
    if normalized.endswith("/build.rs") or normalized == "build.rs":
        return True
    return _has_item_level_main(content)


def resolve_import_spec(
    spec: str, test_path: str, production_files: set[str]
) -> str | None:
    """Resolve Rust `use` specs from test files to production modules."""
    context = describe_rust_file(test_path)
    package_index = _workspace_package_index_for(context.manifest_dir)
    production_index = _production_index_for(frozenset(production_files))
    return resolve_use_spec(
        spec,
        test_path,
        production_files,
        package_index,
        production_index=production_index,
        allow_crate_root_fallback=False,
    )


def resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Expand Rust facade files such as `lib.rs` to their re-exported modules."""
    package_index = build_workspace_package_index(find_workspace_root(filepath))
    production_index = _production_index_for(frozenset(production_files))
    return resolve_barrel_targets(
        filepath,
        production_files,
        package_index,
        production_index=production_index,
        read_text_fn=read_text_fn,
    )


@functools.lru_cache(maxsize=512)
def _workspace_package_index_for(manifest_dir: Path) -> dict[str, Path]:
    return build_workspace_package_index(find_workspace_root(manifest_dir))


def parse_test_import_specs(content: str, test_path: str = "") -> list[str]:
    """Extract Rust test import specs from source text."""
    return iter_use_specs(content)


def expand_direct_test_targets(
    directly_tested: set[str],
    production_files: set[str],
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Treat textually included Rust source as part of its tested owner.

    ``include!`` does not create a Rust module boundary: the included tokens
    are compiled in the including module. A direct test of that owner is
    therefore also a direct test of every recursively included source file.
    """
    def _read(source: str) -> str | None:
        if read_text_fn is not None:
            try:
                return read_text_fn(source)
            except OSError:
                return None
        return read_text_or_none(source)

    production_index = build_production_file_index(production_files)
    expanded: set[str] = set()
    queue = list(directly_tested)
    visited = set(queue)
    while queue:
        owner = queue.pop()
        content = _read(owner)
        if content is None:
            continue
        for include_path in iter_include_files(content):
            target = resolve_include_file(
                include_path,
                owner,
                production_files,
                production_index=production_index,
            )
            if target is not None and target not in visited:
                visited.add(target)
                expanded.add(target)
                queue.append(target)
    return expanded


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map `tests/foo.rs` to `src/foo.rs` or `src/foo/mod.rs` when present."""
    test_file = Path(test_path)
    if test_file.suffix != ".rs":
        return None

    context = describe_rust_file(test_path)
    try:
        rel_to_manifest = Path(test_path).resolve().relative_to(context.manifest_dir)
    except ValueError:
        rel_to_manifest = test_file
    parts = rel_to_manifest.parts
    if not parts or parts[0] != "tests":
        return None

    relative_tail = Path(*parts[1:]) if len(parts) > 1 else Path(test_file.name)
    stem = relative_tail.stem
    parent = relative_tail.parent
    candidates = [
        context.manifest_dir / "src" / parent / f"{stem}.rs",
        context.manifest_dir / "src" / parent / stem / "mod.rs",
        context.manifest_dir / "src" / f"{stem}.rs",
        context.manifest_dir / "src" / stem / "mod.rs",
    ]
    production_index = _production_index_for(frozenset(production_set))
    for candidate in candidates:
        resolved = _candidate_matches(
            candidate,
            production_set,
            production_index=production_index,
        )
        if resolved:
            return resolved
    return None


def strip_test_markers(basename: str) -> str | None:
    """Rust integration tests usually share the same `.rs` basename."""
    if basename.startswith("test_") and basename.endswith(".rs"):
        return basename[len("test_") :]
    if basename.endswith("_test.rs"):
        return f"{basename[:-8]}.rs"
    return None


def strip_comments(content: str) -> str:
    """Strip Rust comments while preserving literals best-effort."""
    return stripped_of(content)


@functools.lru_cache(maxsize=8)
def _production_index_for(
    production_files: frozenset[str],
) -> RustProductionFileIndex:
    return build_production_file_index(set(production_files))


def _candidate_matches(
    candidate: Path,
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None = None,
) -> str | None:
    return match_production_candidate(
        candidate,
        production_files,
        production_index=production_index,
    )


__all__ = [
    "ASSERT_PATTERNS",
    "BARREL_BASENAMES",
    "MOCK_PATTERNS",
    "SNAPSHOT_PATTERNS",
    "TEST_FUNCTION_RE",
    "has_inline_tests",
    "has_testable_logic",
    "expand_direct_test_targets",
    "is_runtime_entrypoint",
    "map_test_to_source",
    "parse_test_import_specs",
    "promote_owner_covered_files",
    "resolve_barrel_reexports",
    "resolve_import_spec",
    "strip_comments",
    "strip_test_markers",
]
