"""Zone and line-level filtering helpers for security detector."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from amussis.base.text_utils import mask_string_literals
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.engine.detectors.patterns.security import (
    LOG_CALLS,
    SECRET_FORMAT_PATTERNS,
    has_secret_format_match as _has_secret_format_match,
    is_comment_line as _is_comment_line,
)

_EXCLUDED_SECURITY_ZONES = (Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR)

_C_STYLE_EXTS = frozenset({
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".ino", ".cu",
    ".cs", ".go", ".rs", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx",
    ".mjs", ".cjs", ".java", ".kt", ".kts", ".scala", ".sc", ".groovy",
    ".gradle", ".swift", ".dart", ".php", ".zig", ".sol", ".proto",
    ".graphql", ".gql", ".glsl", ".hlsl", ".wgsl", ".metal", ".d", ".v",
    ".sv", ".svh", ".scss", ".less", ".vue", ".svelte", ".astro",
})
_HASH_COMMENT_EXTS = frozenset({
    ".py", ".pyi", ".pyw", ".rb", ".rake", ".gemspec", ".sh", ".bash",
    ".zsh", ".ksh", ".pl", ".pm", ".t", ".r", ".gd", ".yml", ".yaml",
    ".toml", ".cfg", ".conf", ".ini", ".properties", ".tf", ".hcl", ".nix",
    ".ex", ".exs", ".cr", ".nim", ".jl", ".php", ".coffee", ".ps1",
    ".psm1", ".psd1",
})
_DASH_COMMENT_EXTS = frozenset({
    ".sql", ".lua", ".hs", ".lhs", ".elm", ".adb", ".ads", ".vhd", ".vhdl",
})
_SEMICOLON_COMMENT_EXTS = frozenset({
    ".clj", ".cljs", ".cljc", ".edn", ".lisp", ".lsp", ".scm", ".asm", ".s",
    ".ini",
})
_PERCENT_COMMENT_EXTS = frozenset({
    ".erl", ".hrl", ".tex", ".sty", ".cls", ".pro", ".lgt",
})
_BANG_COMMENT_EXTS = frozenset({
    ".f", ".for", ".f90", ".f95", ".f03", ".f08",
})
_HTML_COMMENT_EXTS = frozenset({
    ".html", ".htm", ".xml", ".svg", ".md", ".markdown", ".vue", ".svelte",
    ".astro",
})
_OCAML_COMMENT_EXTS = frozenset({".ml", ".mli", ".fs", ".fsi", ".fsx", ".fsscript"})
_FSHARP_EXTS = frozenset({".fs", ".fsi", ".fsx", ".fsscript"})
_BLOCK_ONLY_EXTS = frozenset({".css", ".sql"})
_VB_COMMENT_EXTS = frozenset({".vb", ".vbs"})
_NESTED_BLOCK_EXTS = frozenset({".rs", ".kt", ".kts", ".swift"})
_QUOTE_CHARS = frozenset({"'", '"', "`"})
_SECRET_VAR_RE = re.compile(r"variable '([^']+)'")


def _comment_syntax(filepath: str) -> tuple[tuple[str, ...], tuple[tuple[str, str, bool], ...]]:
    suffix = Path(filepath).suffix.lower()
    name = Path(filepath).name.lower()
    markers: list[str] = []
    blocks: list[tuple[str, str, bool]] = []
    if suffix in _C_STYLE_EXTS:
        markers.append("//")
        blocks.append(("/*", "*/", suffix in _NESTED_BLOCK_EXTS))
    if suffix in _BLOCK_ONLY_EXTS:
        blocks.append(("/*", "*/", False))
    if suffix in _HASH_COMMENT_EXTS or name in {"dockerfile", "makefile", "cmakelists.txt"}:
        markers.append("#")
    if suffix in _DASH_COMMENT_EXTS:
        markers.append("--")
    if suffix == ".lua":
        blocks.append(("--[[", "]]", False))
    if suffix in {".hs", ".lhs", ".elm"}:
        blocks.append(("{-", "-}", True))
    if suffix in _SEMICOLON_COMMENT_EXTS:
        markers.append(";")
    if suffix in _PERCENT_COMMENT_EXTS:
        markers.append("%")
    if suffix in _BANG_COMMENT_EXTS:
        markers.append("!")
    if suffix in _HTML_COMMENT_EXTS:
        blocks.append(("<!--", "-->", False))
    if suffix in _OCAML_COMMENT_EXTS:
        blocks.append(("(*", "*)", True))
    if suffix in _FSHARP_EXTS:
        markers.append("//")
    if suffix == ".jl":
        blocks.append(("#=", "=#", True))
    if suffix in {".ps1", ".psm1", ".psd1"}:
        blocks.append(("<#", "#>", True))
    if suffix in _VB_COMMENT_EXTS:
        markers.append("'")
    return tuple(markers), tuple(blocks)


def _block_comment_end(
    text: str, index: int, opener: str, closer: str, nested: bool
) -> int:
    cursor = index + len(opener)
    depth = 1
    length = len(text)
    while cursor < length:
        if nested and text.startswith(opener, cursor):
            depth += 1
            cursor += len(opener)
            continue
        if text.startswith(closer, cursor):
            depth -= 1
            cursor += len(closer)
            if depth == 0:
                return cursor
            continue
        cursor += 1
    return length


def _comment_start_allowed(
    text: str, index: int, marker: str, suffix: str
) -> bool:
    if marker == "#":
        if index > 0 and text[index - 1] == "\\":
            return False
        if suffix in {".sh", ".bash", ".zsh", ".ksh"}:
            if index > 0 and text[index - 1] == "$":
                return False
            if text[max(0, index - 2):index] == "${":
                return False
        if suffix in {".yml", ".yaml"} and index > 0 and not text[index - 1].isspace():
            return False
    elif marker == "--" and suffix in {".hs", ".lhs", ".elm"}:
        following = text[index + 2] if index + 2 < len(text) else ""
        if following and following in "!#$%&*+./<=>?@\\^|-~:":
            return False
    elif marker == "%":
        backslashes = 0
        cursor = index - 1
        while cursor >= 0 and text[cursor] == "\\":
            backslashes += 1
            cursor -= 1
        if backslashes % 2:
            return False
    elif marker == "!" and text.startswith("!=", index):
        return False
    return True


def _raw_string_end(text: str, quote_index: int) -> int | None:
    if quote_index == 0 or text[quote_index - 1] != "R":
        return None
    cursor = quote_index + 1
    delim_start = cursor
    while cursor < len(text) and text[cursor] not in "()":
        if text[cursor] in " \\\t\n" or cursor - delim_start >= 16:
            return None
        cursor += 1
    if cursor >= len(text) or text[cursor] != "(":
        return None
    delimiter = text[delim_start:cursor]
    terminator = f"){delimiter}\""
    end = text.find(terminator, cursor + 1)
    return None if end == -1 else end + len(terminator)


def _verbatim_string_end(text: str, quote_index: int) -> int | None:
    prefix_start = quote_index - 1
    if prefix_start < 0:
        return None
    if text[prefix_start] == "@":
        pass
    elif (
        text[prefix_start] == "$"
        and prefix_start >= 1
        and text[prefix_start - 1] == "@"
    ):
        pass
    else:
        return None
    cursor = quote_index + 1
    while cursor < len(text):
        if text[cursor] == '"':
            if cursor + 1 < len(text) and text[cursor + 1] == '"':
                cursor += 2
                continue
            return cursor + 1
        cursor += 1
    return None


def _string_literal_end(text: str, index: int) -> tuple[int, bool] | None:
    quote = text[index]
    if quote == '"':
        raw_end = _raw_string_end(text, index)
        if raw_end is not None:
            return raw_end, True
        verbatim_end = _verbatim_string_end(text, index)
        if verbatim_end is not None:
            return verbatim_end, "\n" in text[index:verbatim_end]
    triple = text.startswith(quote * 3, index)
    delimiter = quote * 3 if triple else quote
    cursor = index + len(delimiter)
    length = len(text)
    if triple or quote == "`":
        while cursor < length:
            if text[cursor] == "\\":
                cursor += 2
                continue
            if text.startswith(delimiter, cursor):
                end = cursor + len(delimiter)
                return end, triple or ("\n" in text[index:end])
            cursor += 1
        return None
    while cursor < length:
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == quote:
            return cursor + 1, False
        if char == "\n":
            return None
        cursor += 1
    return None


def _scan_lexical_spans(
    content: str, filepath: str
) -> tuple[list[tuple[int, int]], list[tuple[int, int, bool]]]:
    line_markers, block_pairs = _comment_syntax(filepath)
    suffix = Path(filepath).suffix.lower()
    comment_spans: list[tuple[int, int]] = []
    string_spans: list[tuple[int, int, bool]] = []
    length = len(content)
    index = 0
    while index < length:
        matched = False
        for opener, closer, nested in block_pairs:
            if content.startswith(opener, index):
                end = _block_comment_end(content, index, opener, closer, nested)
                comment_spans.append((index, end))
                index = end
                matched = True
                break
        if matched:
            continue
        for marker in line_markers:
            if content.startswith(marker, index) and _comment_start_allowed(
                content, index, marker, suffix
            ):
                end = content.find("\n", index)
                if end == -1:
                    end = length
                comment_spans.append((index, end))
                index = end
                matched = True
                break
        if matched:
            continue
        char = content[index]
        if char in _QUOTE_CHARS:
            literal = _string_literal_end(content, index)
            if literal is not None:
                end, is_doc = literal
                string_spans.append((index, end, is_doc))
                index = end
                continue
        index += 1
    return comment_spans, string_spans


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chars = list(text)
    length = len(chars)
    for start, end in spans:
        for index in range(max(0, start), min(end, length)):
            if chars[index] not in "\r\n":
                chars[index] = " "
    return "".join(chars)


def _restore_secret_formats(source: str, masked: str) -> str:
    if not _has_secret_format_match(source):
        return masked
    chars = list(masked)
    for _label, pattern, _severity, _remediation in SECRET_FORMAT_PATTERNS:
        for match in pattern.finditer(source):
            start, end = match.span()
            chars[start:end] = list(source[start:end])
    return "".join(chars)


def _lexical_line_views(
    content: str, filepath: str
) -> tuple[list[str], list[str], list[str]]:
    """Return per-line code, rule, and weak-crypto views for one file.

    The views preserve offsets and line counts: code has strings and comments
    blanked (interpolations restored), rule keeps single-line strings and
    restores secret formats inside comments/docstrings, and weak additionally
    keeps one-character string literals such as the ``'0'`` in a TLS env flag.
    """
    comment_spans, string_spans = _scan_lexical_spans(content, filepath)
    doc_spans = [(start, end) for start, end, is_doc in string_spans if is_doc]
    code_content = _mask_spans(
        mask_string_literals(content), comment_spans + doc_spans
    )
    rule_content = _restore_secret_formats(
        content, _mask_spans(content, comment_spans + doc_spans)
    )
    weak_chars = list(code_content)
    for start, end, is_doc in string_spans:
        if not is_doc and end - start <= 3:
            for index in range(start, min(end, len(weak_chars))):
                weak_chars[index] = content[index]
    weak_content = "".join(weak_chars)
    return (
        code_content.splitlines(),
        rule_content.splitlines(),
        weak_content.splitlines(),
    )


def _filter_entries_for_lexical_context(
    entries: list[dict], code_line: str
) -> list[dict]:
    """Drop rule matches whose executable trigger is not in code."""
    filtered: list[dict] = []
    for entry in entries:
        detail = entry.get("detail")
        if not isinstance(detail, dict):
            filtered.append(entry)
            continue
        kind = detail.get("kind")
        if kind == "hardcoded_secret_name":
            summary = entry.get("summary")
            match = (
                _SECRET_VAR_RE.search(summary) if isinstance(summary, str) else None
            )
            if match and not re.search(
                rf"(?<!\w){re.escape(match.group(1))}(?!\w)", code_line
            ):
                continue
        elif kind == "log_sensitive" and not LOG_CALLS.search(code_line):
            continue
        filtered.append(entry)
    return filtered


def _restore_entry_raw_line(entry: dict, raw_line: str) -> None:
    """Restore raw-line content and identity digest on one lexical entry."""
    detail = entry.get("detail")
    name = entry.get("name")
    if not isinstance(detail, dict) or not isinstance(name, str):
        return
    kind = detail.get("kind")
    if not isinstance(kind, str):
        return
    prefix = f"security::{kind}::"
    if not name.startswith(prefix):
        return
    rest = name[len(prefix):]
    occurrence = "::" + rest.split("::", 1)[1] if "::" in rest else ""
    digest = hashlib.sha256(raw_line[:200].encode("utf-8")).hexdigest()[:16]
    entry["name"] = f"{prefix}{digest}{occurrence}"
    detail["content"] = raw_line[:200]


def _should_scan_file(filepath: str, zone_map: FileZoneMap | None) -> bool:
    if zone_map is None:
        return True
    zone = zone_map.get(filepath)
    return zone not in _EXCLUDED_SECURITY_ZONES


def _is_test_file(filepath: str, zone_map: FileZoneMap | None) -> bool:
    return zone_map is not None and zone_map.get(filepath) == Zone.TEST


def _should_skip_line(line: str) -> bool:
    return _is_comment_line(line) and not _has_secret_format_match(line)
