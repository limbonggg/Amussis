"""Rust API-shape and public-surface policy detectors."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.languages.rust.support import (
    describe_rust_file,
    find_rust_files,
    has_public_api_markers,
    is_publishable_package,
    mask_rust_string_literals_preserve_lines,
    read_text_or_none,
    strip_rust_comments,
)

from ._shared import (
    _entry,
    _find_matching_delimiter,
    _group_files_by_manifest,
    _iter_public_functions,
    _iter_public_types,
    _line_number,
    PublicFnBlock,
    PublicTypeBlock,
)


def detect_import_hygiene(path: Path) -> tuple[list[dict], int]:
    """Flag same-crate imports that should use `crate::...`."""
    entries: list[dict] = []
    files = find_rust_files(path)
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_text_or_none(absolute)
        if content is None:
            continue

        context = describe_rust_file(absolute)
        crate_name = context.crate_name
        if not crate_name or not _is_internal_module(context):
            continue

        stripped, confirmed = _confirmed_same_crate_imports(content, crate_name)
        for token_start, _token_end, statement in confirmed:
            line = _line_number(stripped, token_start)
            entries.append(
                _entry(
                    absolute,
                    line=line,
                    name=f"crate_import::{line}",
                    summary=f"Use `crate::` for same-crate imports instead of `{crate_name}::`",
                    tier=2,
                    confidence="high",
                    detail=dict(crate_name=crate_name, statement=statement),
                )
            )
    return entries, len(files)


def detect_public_api_conventions(path: Path) -> tuple[list[dict], int]:
    """Flag high-confidence public API naming mismatches."""
    entries: list[dict] = []
    files = find_rust_files(path)
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_text_or_none(absolute)
        if content is None:
            continue
        context = describe_rust_file(absolute)
        if not _is_library_api_file(context) or not has_public_api_markers(content):
            continue

        for block in _iter_public_functions(content):
            if _has_python_binding_attrs(block.attrs):
                continue
            if block.name in _WRAPPER_GETTER_NAMES:
                continue
            if _GETTER_RE.match(block.name) and _looks_like_plain_getter(block):
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"getter::{block.name}",
                        summary=(
                            f"Public getter `{block.name}` uses a `get_` prefix; idiomatic Rust getters are usually bare names"
                        ),
                        tier=3,
                        confidence="medium",
                    )
                )
            elif (
                _INTO_RE.match(block.name)
                and block.receiver in {"&self", "&mut self"}
                and _argument_count(block.signature) == 1
            ):
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"into_ref::{block.name}",
                        summary=(
                            f"Public method `{block.name}` is named `into_*` but borrows `self`; `into_*` is usually by-value in Rust"
                        ),
                        tier=3,
                        confidence="medium",
                    )
                )
    return entries, len(files)


def detect_error_boundaries(path: Path) -> tuple[list[dict], int]:
    """Flag public API error boundaries that lean on app-style error handling."""
    entries: list[dict] = []
    files = find_rust_files(path)
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_text_or_none(absolute)
        if content is None:
            continue
        context = describe_rust_file(absolute)
        if not _is_library_api_file(context):
            continue
        for block in _iter_public_functions(content):
            if _PUBLIC_ERROR_RE.search(block.signature):
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"error_type::{block.name}",
                        summary=(
                            f"Public function `{block.name}` exposes an app-style error boundary; prefer a crate-specific error type on public APIs"
                        ),
                        tier=2,
                        confidence="medium",
                    )
                )
            if block.body and _has_public_panic_path(block.body):
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"panic_path::{block.name}",
                        summary=(
                            f"Public function `{block.name}` contains `unwrap`/`expect`/panic-style control flow on a public path"
                        ),
                        tier=2,
                        confidence="medium",
                    )
                )
    return entries, len(files)


def detect_future_proofing(path: Path) -> tuple[list[dict], int]:
    """Flag brittle public structs/enums that may want `#[non_exhaustive]`."""
    entries: list[dict] = []
    files = find_rust_files(path)
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_text_or_none(absolute)
        if content is None:
            continue
        context = describe_rust_file(absolute)
        if not _is_library_api_file(context):
            continue
        if not is_publishable_package(context.manifest_dir):
            continue

        for block in _iter_public_types(content):
            if _NON_EXHAUSTIVE_RE.search(block.attrs):
                continue
            if _should_skip_future_proofing(content, block):
                continue
            if block.kind == "struct":
                public_fields = len(_PUBLIC_FIELD_RE.findall(block.body))
                if public_fields >= 2:
                    entries.append(
                        _entry(
                            absolute,
                            line=block.line,
                            name=f"struct::{block.name}",
                            summary=(
                                f"Public struct `{block.name}` exposes {public_fields} public fields without `#[non_exhaustive]`; this hardens its API shape early"
                            ),
                            tier=3,
                            confidence="medium",
                        )
                    )
            elif block.kind == "enum":
                variant_count = len(_ENUM_VARIANT_RE.findall(block.body))
                if variant_count >= 5:
                    entries.append(
                        _entry(
                            absolute,
                            line=block.line,
                            name=f"enum::{block.name}",
                            summary=(
                                f"Public enum `{block.name}` has {variant_count} variants without `#[non_exhaustive]`; adding variants later may become a breaking change"
                            ),
                            tier=3,
                            confidence="low",
                        )
                    )
    return entries, len(files)


def detect_thread_safety_contracts(path: Path) -> tuple[list[dict], int]:
    """Flag manual Send/Sync contracts without visible assertion tests."""
    entries: list[dict] = []
    by_manifest = _group_files_by_manifest(path)
    for _manifest_dir, files in by_manifest.items():
        corpus_parts: list[str] = []
        for filepath in files:
            absolute = Path(resolve_path(filepath))
            content = read_text_or_none(absolute)
            if content is None:
                continue
            if _is_test_content(absolute, content):
                corpus_parts.append(content)
        corpus = "\n".join(corpus_parts)
        for filepath in files:
            absolute = Path(resolve_path(filepath))
            content = read_text_or_none(absolute)
            if content is None:
                continue
            context = describe_rust_file(absolute)
            if not _is_library_api_file(context):
                continue
            for block in _iter_public_types(content):
                if block.kind != "struct":
                    continue
                if _looks_like_ffi_surface(block):
                    continue
                if not _has_manual_thread_contract(content, block.name):
                    continue
                if _has_thread_assertion(corpus, block.name):
                    continue
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"thread_contract::{block.name}",
                        summary=(
                            f"Public struct `{block.name}` has a manual Send/Sync contract but no visible assertion tests"
                        ),
                        tier=3,
                        confidence="low",
                    )
                )
    return entries, len(find_rust_files(path))


def replace_same_crate_imports(filepath: str) -> tuple[str, int]:
    """Rewrite detector-confirmed `use my_crate::...` spans to `crate::...`.

    Only the leading crate-name token of each confirmed statement is
    rewritten, at its original offset. Sibling path segments that happen
    to equal the crate name, and `use`-shaped text inside comments or
    string literals, are never touched.
    """
    absolute = Path(resolve_path(filepath))
    content = read_text_or_none(absolute)
    if content is None:
        return "", 0

    context = describe_rust_file(absolute)
    crate_name = context.crate_name
    if not crate_name or not _is_internal_module(context):
        return content, 0

    _stripped, confirmed = _confirmed_same_crate_imports(content, crate_name)
    updated = content
    for token_start, token_end, _statement in reversed(confirmed):
        updated = updated[:token_start] + "crate" + updated[token_end:]
    return updated, len(confirmed)


def _confirmed_same_crate_imports(
    content: str, crate_name: str
) -> tuple[str, list[tuple[int, int, str]]]:
    """Locate same-crate `use` statements on comment/string-masked text.

    Returns the comment-stripped text (same length and line layout as the
    original) plus ``(token_start, token_end, statement)`` spans for the
    leading crate-name token of each confirmed statement. Offsets map
    one-to-one onto the original content because both masking passes
    preserve length.
    """
    stripped = strip_rust_comments(content, preserve_lines=True)
    masked = mask_rust_string_literals_preserve_lines(stripped)
    confirmed: list[tuple[int, int, str]] = []
    for match in _USE_STATEMENT_RE.finditer(masked):
        stmt_start, stmt_end = match.span(1)
        masked_statement = masked[stmt_start:stmt_end]
        leading = len(masked_statement) - len(masked_statement.lstrip())
        if not _starts_with_same_crate_import(masked_statement.lstrip(), crate_name):
            continue
        token_start = stmt_start + leading
        token_end = token_start + len(crate_name)
        if stripped[token_start:token_end] != crate_name:
            continue
        statement = stripped[stmt_start:stmt_end].strip()
        confirmed.append((token_start, token_end, statement))
    return stripped, confirmed


_USE_STATEMENT_RE = re.compile(
    r"(?ms)^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+(.+?);"
)


_GETTER_RE = re.compile(r"^get_[A-Za-z_]\w*$")


_INTO_RE = re.compile(r"^into_[A-Za-z_]\w*$")


_WRAPPER_GETTER_NAMES = {"get_ref", "get_mut"}


_PUBLIC_ERROR_RE = re.compile(
    r"\b(?:anyhow|eyre|color_eyre)::Result\b"
    r"|Box\s*<\s*dyn\s+(?:std::error::)?Error\b"
    r"|Result\s*<[^>]*\b(?:anyhow|eyre|color_eyre)::Error\b",
    re.DOTALL,
)


_NON_EXHAUSTIVE_RE = re.compile(r"#\s*\[\s*non_exhaustive\s*\]")


_PUBLIC_FIELD_RE = re.compile(r"(?m)^\s*pub\s+[A-Za-z_]\w*\s*:")


_PUBLIC_FIELD_DECL_RE = re.compile(r"(?m)^\s*pub\s+([A-Za-z_]\w*)\s*:\s*([^,\n]+)")


_ENUM_VARIANT_RE = re.compile(r"(?m)^\s*[A-Z][A-Za-z0-9_]*\s*(?:\(|\{|,)")


_THREAD_ASSERT_RE = re.compile(
    r"\b(?:Send|Sync|assert_send|assert_sync|assert_impl_all|static_assertions)\b"
)


def _is_internal_module(context) -> bool:
    try:
        relative = context.source_file.relative_to(context.manifest_dir)
    except ValueError:
        return False
    parts = relative.parts
    if not parts:
        return False
    if parts[0] != "src":
        return False
    if relative == Path("src/main.rs"):
        return False
    if parts[:2] == ("src", "bin"):
        return False
    return True


def _is_library_api_file(context) -> bool:
    return _is_internal_module(context) and (context.manifest_dir / "src" / "lib.rs").is_file()


def _is_test_content(filepath: Path, content: str) -> bool:
    normalized = rel(filepath)
    return normalized.startswith("tests/") or "#[cfg(test)]" in content or "#[test]" in content


def _starts_with_same_crate_import(statement: str, crate_name: str) -> bool:
    normalized = statement.lstrip()
    return normalized == crate_name or normalized.startswith(f"{crate_name}::")


def _has_python_binding_attrs(attrs: str) -> bool:
    return any(token in attrs for token in ("#[getter", "#[setter", "#[pymethods", "#[pyfunction"))


def _argument_count(signature: str) -> int:
    open_index = signature.find("(")
    if open_index == -1:
        return 0
    close_index = _find_matching_delimiter(signature, open_index, "(", ")")
    if close_index is None:
        return 0
    params = [chunk.strip() for chunk in signature[open_index + 1 : close_index].split(",")]
    return len([param for param in params if param])


def _looks_like_plain_getter(block: PublicFnBlock) -> bool:
    return block.receiver in {"&self", "&mut self"} and _argument_count(block.signature) == 1


def _has_public_panic_path(body: str) -> bool:
    stripped = strip_rust_comments(body)
    if re.search(r"\b(?:panic|todo|unimplemented)!\s*\(", stripped):
        return True
    return bool(re.search(r"\.\s*(?:lock|read|write)\s*\(\)\s*\.\s*(?:unwrap|expect)\s*\(", stripped))


def _should_skip_future_proofing(content: str, block: PublicTypeBlock) -> bool:
    preamble = block.preamble.lower()
    attrs = block.attrs.lower()
    if any(token in attrs for token in ("repr(c)", "non_exhaustive", "pyclass", "doc(hidden)")):
        return True
    if any(token in preamble for token in ("unstable", "internal", "not part of the stable api")):
        return True
    if _looks_like_public_error_type(content, block.name):
        return True
    if block.kind == "struct" and _looks_like_small_scalar_record(block.body):
        return True
    if block.kind == "enum" and _has_doc_comments(block.preamble):
        return True
    return False


def _looks_like_ffi_surface(block: PublicTypeBlock) -> bool:
    attrs = block.attrs.lower()
    return "repr(c)" in attrs or "no_mangle" in attrs


def _has_manual_thread_contract(content: str, type_name: str) -> bool:
    return bool(
        re.search(
            rf"unsafe\s+impl(?:\s*<[^>]+>)?\s+(?:Send|Sync)\s+for\s+{re.escape(type_name)}\b",
            content,
        )
    )


def _has_thread_assertion(corpus: str, type_name: str) -> bool:
    if type_name not in corpus:
        return False
    if not _THREAD_ASSERT_RE.search(corpus):
        return False
    return bool(
        re.search(rf"\b{re.escape(type_name)}\b.*\b(?:Send|Sync)\b", corpus, re.DOTALL)
        or re.search(rf"\b(?:Send|Sync)\b.*\b{re.escape(type_name)}\b", corpus, re.DOTALL)
    )


def _looks_like_public_error_type(content: str, type_name: str) -> bool:
    if not type_name.endswith("Error"):
        return False
    display_impl = re.search(
        rf"impl(?:\s*<[^>]+>)?\s+(?:core::fmt::Display|std::fmt::Display)\s+for\s+{re.escape(type_name)}\b",
        content,
    )
    error_impl = re.search(
        rf"impl(?:\s*<[^>]+>)?\s+(?:std::error::Error|core::error::Error)\s+for\s+{re.escape(type_name)}\b",
        content,
    )
    return bool(display_impl or error_impl)


def _looks_like_small_scalar_record(body: str) -> bool:
    fields = list(_PUBLIC_FIELD_DECL_RE.findall(body))
    if not 2 <= len(fields) <= 3:
        return False
    return all(_is_scalar_public_field_type(field_type) for _, field_type in fields)


def _is_scalar_public_field_type(field_type: str) -> bool:
    normalized = re.sub(r"\s+", "", field_type)
    return normalized in {
        "bool",
        "char",
        "usize",
        "isize",
        "u8",
        "u16",
        "u32",
        "u64",
        "u128",
        "i8",
        "i16",
        "i32",
        "i64",
        "i128",
        "f32",
        "f64",
    }


def _has_doc_comments(metadata: str) -> bool:
    return "///" in metadata or "//!" in metadata


__all__ = [
    "detect_error_boundaries",
    "detect_future_proofing",
    "detect_import_hygiene",
    "detect_public_api_conventions",
    "detect_thread_safety_contracts",
    "replace_same_crate_imports",
]
