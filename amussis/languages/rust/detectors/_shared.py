"""Shared Rust detector helpers and parsing utilities."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.languages.rust import tools as rust_tools
from amussis.languages.rust.detectors._shared_helpers import (
    attribute_span_ending_at,
    depths_zero,
    skip_backward_whitespace,
    skip_rust_opaque,
    update_depth,
)
from amussis.languages.rust._source_cache import masked_views_of
from amussis.languages.rust.support import (
    describe_rust_file,
    find_rust_files,
)

_PUB_FN_RE = re.compile(
    r'(?m)^\s*pub\s+(?:(?:async|const|unsafe)\s+)*(?:extern\s+"[^"]+"\s+)?fn\s+([A-Za-z_]\w*)\b'
)
_ASYNC_FN_RE = re.compile(
    r'(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:const|unsafe)\s+)*(?:extern\s+"[^"]+"\s+)?async\s+fn\s+([A-Za-z_]\w*)\b'
)
_PUBLIC_TYPE_RE = re.compile(
    r"(?m)^\s*pub\s+(struct|enum)\s+([A-Za-z_]\w*)\b"
)
_DROP_IMPL_RE = re.compile(r"(?m)^\s*impl(?:\s*<[^>{}]+>)?\s+Drop\s+for\s+([A-Za-z_]\w*)\b")
_DROP_FN_RE = re.compile(r"(?m)^\s*fn\s+drop\s*\(\s*&mut\s+self\b")
_SAFETY_COMMENT_RE = re.compile(r"(?i)\bsafety\s*:")
_UTF8_RATIONALE_RE = re.compile(
    r"(?i)(valid(?:ated)? utf-?8|invalid utf-?8|utf-?8 guarantee)"
)
_REPR_TRANSPARENT_STRUCT_RE = re.compile(
    r"(?ms)#\s*\[\s*repr\s*\(\s*transparent\s*\)\s*\]\s*(?:pub\s+)?struct\s+([A-Za-z_]\w*)\b"
)


@dataclass(frozen=True)
class PublicFnBlock:
    """Best-effort extracted Rust public function or method block."""

    name: str
    line: int
    attrs: str
    signature: str
    body: str
    receiver: str | None


@dataclass(frozen=True)
class FunctionBlock:
    """Best-effort extracted Rust function block."""

    name: str
    line: int
    attrs: str
    signature: str
    body: str


@dataclass(frozen=True)
class PublicTypeBlock:
    """Best-effort extracted Rust public type block."""

    kind: str
    name: str
    line: int
    attrs: str
    preamble: str
    body: str


def _group_files_by_manifest(path: Path) -> dict[Path, list[str]]:
    grouped: dict[Path, list[str]] = {}
    for filepath in find_rust_files(path):
        absolute = Path(resolve_path(filepath))
        context = describe_rust_file(absolute)
        grouped.setdefault(context.manifest_dir, []).append(filepath)
    return grouped


def _is_runtime_source_file(context) -> bool:
    try:
        relative = context.source_file.relative_to(context.manifest_dir)
    except ValueError:
        return False
    parts = relative.parts
    return bool(parts) and parts[0] == "src"


def _masked_for_block_scan(content: str) -> str:
    """Comment/string-masked text with identical length and line layout.

    Block readers match declarations on this view so `pub fn` text inside a
    raw string or comment cannot mint a detector block. Offsets map 1:1 onto
    the original content, so bodies/signatures are sliced from the original.
    """
    return masked_views_of(content)[1]


_ATTR_TOKEN_RE = re.compile(r"#\[")


def _preceding_attributes_delimiter_aware(masked: str, start: int) -> str:
    """Collect `#[...]` attributes immediately preceding ``start``.

    Walks backwards over balanced brackets so multi-line attributes
    (`#[cfg(\\n feature = "x"\\n)]`) are collected whole instead of the
    line-based walker terminating on a continuation line that does not
    start with `#[`. Doc comments and blank-line separation follow the
    same adjacency rule as :func:`_preceding_metadata`.
    """
    collected: list[str] = []
    cursor = start
    while cursor > 0:
        # Skip trailing whitespace/newlines back to the previous token end.
        probe = skip_backward_whitespace(masked, cursor)
        if probe < 0 or masked[probe] != "]":
            break
        span = attribute_span_ending_at(masked, probe)
        if span is None:
            break
        collected.append(masked[span[0] : span[1]])
        cursor = span[0]
    return "\n".join(reversed(collected))


def _attr_text_for(content: str, masked: str, start: int) -> str:
    """Attribute block preceding ``start`` from the ORIGINAL text.

    Uses the masked view only to locate balanced `#[...]` spans (so braces
    inside strings/comments cannot unbalance the walk); the returned text is
    sliced from the original so `#[path = "..."]`-style values survive.
    """
    spans: list[tuple[int, int]] = []
    cursor = start
    while cursor > 0:
        probe = skip_backward_whitespace(masked, cursor)
        if probe < 0 or masked[probe] != "]":
            break
        span = attribute_span_ending_at(masked, probe)
        if span is None:
            break
        spans.append(span)
        cursor = span[0]
    return "\n".join(content[s : e] for s, e in reversed(spans))


def _iter_public_functions(content: str) -> list[PublicFnBlock]:
    masked = _masked_for_block_scan(content)
    blocks: list[PublicFnBlock] = []
    for match in _PUB_FN_RE.finditer(masked):
        body_start = _find_block_start(content, match.end())
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        pub_offset = masked.index("pub", match.start(), match.end())
        attr_text = _attr_text_for(content, masked, pub_offset)
        metadata_text = _preceding_metadata(content, pub_offset)
        attrs = f"{metadata_text}\n{attr_text}".strip() if attr_text else metadata_text
        signature = content[match.start() : body_start].strip()
        body = content[body_start : body_end + 1]
        blocks.append(
            PublicFnBlock(
                name=match.group(1),
                line=_line_number(content, match.start()),
                attrs=attrs,
                signature=signature,
                body=body,
                receiver=_receiver_from_signature(signature),
            )
        )
    return blocks


def _iter_async_functions(content: str) -> list[FunctionBlock]:
    masked = _masked_for_block_scan(content)
    blocks: list[FunctionBlock] = []
    for match in _ASYNC_FN_RE.finditer(masked):
        body_start = _find_block_start(content, match.end())
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        blocks.append(
            FunctionBlock(
                name=match.group(1),
                line=_line_number(content, match.start()),
                attrs=_preceding_metadata(content, masked.index("pub", match.start(), match.end()) if "pub" in masked[match.start() : match.end()] else match.start()),
                signature=content[match.start() : body_start].strip(),
                body=content[body_start : body_end + 1],
            )
        )
    return blocks


def _iter_public_types(content: str) -> list[PublicTypeBlock]:
    masked = _masked_for_block_scan(content)
    # Preamble (doc comments + attrs) lives in the ORIGINAL text, but the
    # doc-comment lines are blanked in `masked`; _preceding_metadata reads
    # the original so `///` detection for documented enums still works.
    blocks: list[PublicTypeBlock] = []
    for match in _PUBLIC_TYPE_RE.finditer(masked):
        body_start = _find_block_start(content, match.end())
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        # `(?m)^\s*pub` anchors match.start() at the whitespace run start
        # (which may swallow a preceding doc-comment line's newlines in the
        # masked view where the comment is blanked to spaces). Anchor the
        # metadata walk at the `pub` keyword itself.
        pub_offset = masked.index("pub", match.start(), match.end())
        preamble = _preceding_metadata(content, pub_offset)
        blocks.append(
            PublicTypeBlock(
                kind=match.group(1),
                name=match.group(2),
                line=_line_number(content, match.start()),
                attrs=_attr_text_for(content, masked, pub_offset)
                or _preceding_attributes(content, pub_offset),
                preamble=preamble,
                body=content[body_start + 1 : body_end],
            )
        )
    return blocks


def _iter_drop_methods(content: str) -> list[tuple[str, int, str]]:
    methods: list[tuple[str, int, str]] = []
    function_spans = _function_body_spans(content)
    for match in _DROP_IMPL_RE.finditer(content):
        if _offset_within_spans(match.start(), function_spans):
            continue
        impl_body_start = _find_block_start(content, match.end())
        if impl_body_start is None:
            continue
        impl_body_end = _find_matching_brace(content, impl_body_start)
        if impl_body_end is None:
            continue

        type_name = match.group(1)
        impl_body = content[impl_body_start + 1 : impl_body_end]
        for drop_match in _DROP_FN_RE.finditer(impl_body):
            method_body_start = _find_block_start(impl_body, drop_match.end())
            if method_body_start is None:
                continue
            method_body_end = _find_matching_brace(impl_body, method_body_start)
            if method_body_end is None:
                continue
            absolute_start = impl_body_start + 1 + drop_match.start()
            methods.append(
                (
                    type_name,
                    _line_number(content, absolute_start),
                    impl_body[method_body_start : method_body_end + 1],
                )
            )
    return methods


def _receiver_from_signature(signature: str) -> str | None:
    open_index = signature.find("(")
    if open_index == -1:
        return None
    close_index = _find_matching_delimiter(signature, open_index, "(", ")")
    if close_index is None:
        return None
    params = signature[open_index + 1 : close_index]
    first = params.split(",", 1)[0].strip()
    return first or None


def _function_body_spans(content: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in re.finditer(r"\bfn\s+[A-Za-z_]\w*\b", content):
        body_start = _find_block_start(content, match.end())
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        spans.append((body_start, body_end))
    return spans


def _offset_within_spans(offset: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= offset <= end for start, end in spans)


def _find_block_start(content: str, index: int) -> int | None:
    paren_depth = 0
    bracket_depth = 0
    angle_depth = 0
    cursor = index
    while cursor < len(content):
        char = content[cursor]
        skipped = skip_rust_opaque(content, cursor, char)
        if skipped is not None:
            cursor = skipped
            continue
        paren_depth = update_depth(paren_depth, char, "(", ")")
        bracket_depth = update_depth(bracket_depth, char, "[", "]")
        angle_depth = update_depth(angle_depth, char, "<", ">")
        if char == ";" and depths_zero(paren_depth, bracket_depth, angle_depth):
            return None
        if char == "{" and depths_zero(paren_depth, bracket_depth, angle_depth):
            return cursor
        cursor += 1
    return None


def _find_matching_brace(text: str, start_index: int) -> int | None:
    return rust_tools._find_matching_delimiter(text, start_index, "{", "}")


def _find_matching_delimiter(text: str, start_index: int, opening: str, closing: str) -> int | None:
    return rust_tools._find_matching_delimiter(text, start_index, opening, closing)


def _preceding_attributes(content: str, start: int) -> str:
    return "\n".join(
        line
        for line in _preceding_metadata(content, start).splitlines()
        if line.strip().startswith("#[")
    )


def _preceding_metadata(content: str, start: int) -> str:
    lines = content[:start].splitlines()
    attrs: list[str] = []
    index = len(lines) - 1
    while index >= 0:
        stripped = lines[index].strip()
        if not stripped:
            if attrs:
                break
            index -= 1
            continue
        if stripped.startswith("#[") or stripped.startswith("///") or stripped.startswith("//!"):
            attrs.append(stripped)
            index -= 1
            continue
        break
    return "\n".join(reversed(attrs))


def _has_local_safety_rationale(content: str, offset: int) -> bool:
    line_start = content.rfind("\n", 0, offset) + 1
    comments = _preceding_comment_block(content[:line_start])
    if not comments:
        return False
    return bool(_SAFETY_COMMENT_RE.search(comments) or _UTF8_RATIONALE_RE.search(comments))


def _preceding_comment_block(prefix: str) -> str:
    lines = prefix.splitlines()
    collected: list[str] = []
    for raw_line in reversed(lines):
        stripped = raw_line.strip()
        if not stripped:
            if collected:
                break
            continue
        if stripped.startswith("//"):
            collected.append(stripped)
            continue
        break
    return "\n".join(reversed(collected))


def _looks_like_repr_transparent_cast(content: str, offset: int) -> bool:
    line_start = content.rfind("\n", 0, offset) + 1
    line_end = content.find("\n", offset)
    if line_end == -1:
        line_end = len(content)
    line = content[line_start:line_end]
    for type_name in _REPR_TRANSPARENT_STRUCT_RE.findall(content):
        if re.search(rf"\b{re.escape(type_name)}\b", line):
            return True
    return False


def _entry(
    filepath: Path,
    *,
    line: int,
    name: str,
    summary: str,
    tier: int,
    confidence: str,
    detail: dict[str, Any] | None = None,
) -> dict:
    detail_payload = dict(line=line)
    if detail:
        detail_payload.update(detail)
    return dict(
        file=rel(filepath),
        line=line,
        name=name,
        summary=summary,
        detail=detail_payload,
        tier=tier,
        confidence=confidence,
    )


def _line_number(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1
