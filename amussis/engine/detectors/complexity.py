"""Complexity signal detection: configurable per-language complexity signals."""

from __future__ import annotations

import inspect
import logging
import re
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.discovery.file_paths import resolve_scan_file
from amussis.base.exception_sets import GrammarUnavailable
from amussis.base.text_utils import mask_string_literals

logger = logging.getLogger(__name__)

_QUOTE_CHARS = frozenset({"'", '"', "`"})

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
_BACKTICK_STRING_EXTS = frozenset({
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".vue", ".svelte", ".astro", ".go",
})
_TEMPLATE_INTERPOLATION_EXTS = _BACKTICK_STRING_EXTS - {".go"}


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


def _blank_span(chars: list[str], start: int, end: int) -> None:
    for index in range(start, end):
        if chars[index] not in "\r\n":
            chars[index] = " "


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


def _string_literal_end(text: str, index: int) -> int | None:
    quote = text[index]
    if quote == '"':
        raw_end = _raw_string_end(text, index)
        if raw_end is not None:
            return raw_end
        verbatim_end = _verbatim_string_end(text, index)
        if verbatim_end is not None:
            return verbatim_end
    triple = text.startswith(quote * 3, index)
    delimiter = quote * 3 if triple else quote
    cursor = index + len(delimiter)
    length = len(text)
    while cursor < length:
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if text.startswith(delimiter, cursor):
            return cursor + len(delimiter)
        if not (triple or quote == "`") and char == "\n":
            return None
        cursor += 1
    return None


def _scan_lexical_spans(
    content: str, filepath: str
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    line_markers, block_pairs = _comment_syntax(filepath)
    suffix = Path(filepath).suffix.lower()
    comment_spans: list[tuple[int, int]] = []
    string_spans: list[tuple[int, int]] = []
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
                comment_spans.append((index, length if end == -1 else end))
                index = length if end == -1 else end
                matched = True
                break
        if matched:
            continue
        char = content[index]
        if char in _QUOTE_CHARS:
            literal_end = _string_literal_end(content, index)
            if literal_end is not None:
                string_spans.append((index, literal_end))
                index = literal_end
                continue
        index += 1
    return comment_spans, string_spans


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        _blank_span(chars, start, end)
    return "".join(chars)


def _restore_template_expressions(
    source: str, chars: list[str], start: int, end: int
) -> None:
    position = source.find("${", start, end)
    while position != -1:
        depth = 1
        cursor = position + 2
        while cursor < end and depth:
            if source[cursor] == "{" and not source.startswith("{{", cursor):
                depth += 1
            elif source[cursor] == "}" and not source.startswith("}}", cursor):
                depth -= 1
            cursor += 1
        if depth != 0:
            return
        for index in range(position, cursor):
            chars[index] = source[index]
        position = source.find("${", cursor, end)


def _mask_multiline_backticks(
    masked: str,
    source: str,
    filepath: str,
    string_spans: list[tuple[int, int]],
) -> str:
    suffix = Path(filepath).suffix.lower()
    if suffix not in _BACKTICK_STRING_EXTS:
        return masked
    spans = [
        (start, end)
        for start, end in string_spans
        if source[start] == "`" and "\n" in source[start:end]
    ]
    if not spans:
        return masked
    chars = list(masked)
    restore = suffix in _TEMPLATE_INTERPOLATION_EXTS
    for start, end in spans:
        chars[start] = source[start]
        chars[end - 1] = source[end - 1]
        _blank_span(chars, start + 1, end - 1)
        if restore:
            _restore_template_expressions(source, chars, start + 1, end - 1)
    return "".join(chars)


def _mask_strings_preserving_delimiters(text: str) -> str:
    """Mask string contents while keeping literal delimiters for syntax rules."""
    masked = mask_string_literals(text)
    if masked == text:
        return masked
    chars = list(masked)
    length = len(text)
    index = 0
    while index < length:
        if masked[index] == text[index]:
            index += 1
            continue
        start = index
        line_end = text.find("\n", index)
        if line_end == -1:
            line_end = length
        while index < line_end and masked[index] != text[index]:
            index += 1
        end = index
        cursor = start
        while cursor < end and text[cursor] in _QUOTE_CHARS:
            chars[cursor] = text[cursor]
            cursor += 1
        cursor = end - 1
        while cursor >= start and text[cursor] in _QUOTE_CHARS:
            chars[cursor] = text[cursor]
            cursor -= 1
        while cursor >= start and text[cursor] == "\\":
            chars[cursor] = text[cursor]
            cursor -= 1
    return "".join(chars)


def _analysis_views(content: str, filepath: str) -> tuple[str, str]:
    """Return (strings masked, comments+strings masked) preserving offsets."""
    comment_spans, string_spans = _scan_lexical_spans(content, filepath)
    strings_masked = _mask_strings_preserving_delimiters(content)
    strings_masked = _mask_multiline_backticks(
        strings_masked, content, filepath, string_spans
    )
    return strings_masked, _mask_spans(strings_masked, comment_spans)


def _is_comment_marker_signal(signal) -> bool:
    """Comment-targeted signals (TODOs) intentionally inspect comments."""
    if "todo" in str(getattr(signal, "name", "") or "").lower():
        return True
    pattern = str(getattr(signal, "pattern", "") or "").lstrip()
    if pattern.startswith(("//", "#", "--", "/*", "(?://", "(?:#")):
        return True
    normalized = re.sub(r"^(?:\(\?[a-z]+\)|\^|\\s\*)+", "", pattern).lstrip()
    return normalized.startswith((
        "//", "#", "--", "/*", "(?://", "(?:#", "(?:--", "(?:/\\*",
    ))


def detect_complexity(
    path: Path,
    signals,
    file_finder,
    threshold: int = 15,
    min_loc: int = 50,
    *,
    on_grammar_unavailable=None,
) -> tuple[list[dict], int]:
    """Detect files with complexity signals.

    A signal whose grammar cannot be initialised is dropped for the rest of the
    scan instead of raising: this detector is a public contract, so a caller
    must not have to remember to wrap it to avoid aborting a scan, and the
    remaining signals (native/regex ones need no grammar) still contribute.

    ``on_grammar_unavailable`` receives the :class:`GrammarUnavailable` so the
    caller can record reduced coverage; without it the failure is logged as a
    warning naming the grammar, so it is never silent.
    """
    files = file_finder(path)
    entries = []
    unavailable: dict[str, GrammarUnavailable] = {}
    for filepath in files:
        try:
            p = resolve_scan_file(filepath, scan_root=path)
            content = p.read_text(encoding="utf-8")
            lines = content.splitlines()
            loc = len(lines)
            if loc < min_loc:
                continue
            comment_view, analysis_content = _analysis_views(content, filepath)
            analysis_lines = analysis_content.splitlines()

            file_signals = []
            signal_measurements: list[dict[str, object]] = []
            score = 0

            for sig in signals:
                if sig.name in unavailable:
                    continue
                try:
                    if sig.compute:
                        accepts_filepath = "_filepath" in inspect.signature(
                            sig.compute
                        ).parameters
                        if accepts_filepath:
                            result = sig.compute(
                                analysis_content, analysis_lines, _filepath=filepath
                            )
                        else:
                            result = sig.compute(analysis_content, analysis_lines)
                        if result:
                            count, label = result
                            file_signals.append(label)
                            signal_measurements.append(
                                {"name": sig.name, "count": count}
                            )
                            excess = (
                                max(0, count - sig.threshold) if sig.threshold else count
                            )
                            score += excess * sig.weight
                    elif sig.pattern:
                        haystack = (
                            comment_view
                            if _is_comment_marker_signal(sig)
                            else analysis_content
                        )
                        count = len(re.findall(sig.pattern, haystack, re.MULTILINE))
                        if count > sig.threshold:
                            file_signals.append(f"{count} {sig.name}")
                            signal_measurements.append(
                                {"name": sig.name, "count": count}
                            )
                            score += (count - sig.threshold) * sig.weight
                except GrammarUnavailable as error:
                    unavailable[sig.name] = error
                    if on_grammar_unavailable is not None:
                        on_grammar_unavailable(error)
                    else:
                        logger.warning(
                            "complexity signal %r skipped: %s", sig.name, error
                        )
                    continue
                except (TypeError, ValueError, KeyError, AttributeError, re.error) as exc:
                    log_best_effort_failure(
                        logger,
                        f"compute complexity signal '{sig.name}' for {filepath}",
                        exc,
                    )
                    continue

            if file_signals and score >= threshold:
                entries.append(
                    {
                        "file": filepath,
                        "loc": loc,
                        "score": score,
                        "signals": file_signals,
                        "signal_measurements": signal_measurements,
                    }
                )
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(
                logger,
                f"read complexity detector candidate {filepath}",
                exc,
            )
            continue
    return sorted(entries, key=lambda e: (-e["score"], e["file"])), len(files)


__all__ = ["detect_complexity"]
