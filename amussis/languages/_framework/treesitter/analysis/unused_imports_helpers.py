"""Pure text helpers for tree-sitter unused-import analysis."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

_IMPORT_EXTENSIONS = (
    ".go", ".rs", ".rb", ".py", ".js", ".jsx", ".ts",
    ".tsx", ".java", ".kt", ".cs", ".fs", ".ml",
    ".ex", ".erl", ".hs", ".lua", ".luau", ".zig", ".pm",
    ".sh", ".pl", ".scala", ".swift", ".php",
    ".dart", ".mjs", ".cjs", ".h", ".hh", ".hpp",
)


def _word_in_text(name: str, text: str) -> bool:
    return bool(re.search(r"\b" + re.escape(name) + r"\b", text))


def _import_candidates(
    name: str,
    binding_name: str | None,
    alias_name: str | None,
    spec: TreeSitterLangSpec,
) -> list[str]:
    candidates = [name]
    candidate_set = {name}
    if binding_name is not None or alias_name is not None:
        return candidates
    variants = getattr(spec, "import_name_variants", None)
    if variants is None:
        return candidates
    for variant in variants(name):
        if variant and variant not in candidate_set:
            candidate_set.add(variant)
            candidates.append(variant)
    return candidates


def _remaining_source(source: bytes, import_node: Any) -> str:
    import_start = import_node.start_byte
    import_end = import_node.end_byte
    return (source[:import_start] + source[import_end:]).decode(
        "utf-8", errors="replace"
    )


def _grouped_import_segment(segment: str) -> str | None:
    segment = segment.strip()
    if not segment or segment == "self":
        return None
    if " as " in segment:
        segment = segment.split(" as ", 1)[1].strip()
    return segment or None


def _strip_path_segments(candidate: str) -> str:
    for sep in ("/", "\\"):
        parts = [p for p in candidate.split(sep) if p]
        if parts:
            candidate = parts[-1]
    return candidate


def _strip_import_extension(candidate: str) -> str | None:
    for ext in _IMPORT_EXTENSIONS:
        if candidate.endswith(ext):
            return candidate[: -len(ext)]
    return None


def _namespace_tail(candidate: str) -> str:
    for sep in ("::", "."):
        if sep in candidate:
            parts = [p for p in candidate.split(sep) if p]
            if parts:
                return parts[-1]
    return candidate
