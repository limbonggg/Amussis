"""Shared Rust detector helpers and parsing utilities."""


import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.languages.rust import tools as rust_tools
from amussis.languages.rust.support import describe_rust_file, find_rust_files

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


def _iter_public_functions(content: str) -> list[PublicFnBlock]:
    blocks: list[PublicFnBlock] = []
    for match in _PUB_FN_RE.finditer(content):
        body_start = _find_block_start(content, match.end())
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        attrs = _preceding_metadata(content, match.start())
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
    blocks: list[FunctionBlock] = []
    for match in _ASYNC_FN_RE.finditer(content):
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
                attrs=_preceding_metadata(content, match.start()),
                signature=content[match.start() : body_start].strip(),
                body=content[body_start : body_end + 1],
            )
        )
    return blocks


def _iter_public_types(content: str) -> list[PublicTypeBlock]:
    blocks: list[PublicTypeBlock] = []
    for match in _PUBLIC_TYPE_RE.finditer(content):
        body_start = _find_block_start(content, match.end())
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        preamble = _preceding_metadata(content, match.start())
        blocks.append(
            PublicTypeBlock(
                kind=match.group(1),
                name=match.group(2),
                line=_line_number(content, match.start()),
                attrs=_preceding_attributes(content, match.start()),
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
        if content.startswith("//", cursor):
            cursor = rust_tools._line_end(content, cursor)
            continue
        if content.startswith("/*", cursor):
            cursor = rust_tools._block_comment_end(content, cursor)
            continue
        if char == '"':
            cursor = rust_tools._quoted_string_end(content, cursor, '"')
            continue
        if char == "'" and rust_tools._looks_like_char_literal_start(content, cursor):
            cursor = rust_tools._quoted_string_end(content, cursor, "'")
            continue
        if char == "r" and rust_tools._looks_like_raw_string_start(content, cursor):
            cursor = rust_tools._raw_string_end(content, cursor)
            continue
        if char == "(":
            paren_depth += 1
        elif char == ")":
            paren_depth = max(0, paren_depth - 1)
        elif char == "[":
            bracket_depth += 1
        elif char == "]":
            bracket_depth = max(0, bracket_depth - 1)
        elif char == "<":
            angle_depth += 1
        elif char == ">":
            angle_depth = max(0, angle_depth - 1)
        elif char == ";" and paren_depth == bracket_depth == angle_depth == 0:
            return None
        elif char == "{" and paren_depth == bracket_depth == angle_depth == 0:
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
