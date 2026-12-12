"""Rust runtime-safety and unsafe-API policy detectors."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.languages.rust._source_cache import read_rust_stripped_lines, read_rust_text
from amussis.languages.rust.support import describe_rust_file, find_rust_files, strip_rust_comments

from ._shared import (
    _entry,
    _find_block_start,
    _find_matching_brace,
    _has_local_safety_rationale,
    _is_runtime_source_file,
    _iter_async_functions,
    _iter_drop_methods,
    _line_number,
    _looks_like_repr_transparent_cast,
)


def detect_async_locking(path: Path) -> tuple[list[dict], int]:
    """Flag high-signal async locking hazards in runtime Rust code.

    Guard-acquisition shapes (§10.5): the std/async guard rules recognize
    the `let guard = ….lock()…;` / `.await;` shapes only. Guards acquired
    via `match`/`if let` arms escape detection (known FN, accepted — the
    alternative is flagging every lock expression). The `blocking_lock`
    rule fires on any `.lock()` in an async fn in a file that merely
    imports std sync locks somewhere; a file with a legacy import plus one
    short-lived lock gets a tier-3 finding (accepted noise, noted in the
    convoy review).
    """
    entries: list[dict] = []
    files = find_rust_files(path)
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_rust_text(absolute)
        if content is None:
            continue
        context = describe_rust_file(absolute)
        if not _is_runtime_source_file(context):
            continue

        file_uses_std_sync_locks = _uses_std_sync_locks(content)
        for block in _iter_async_functions(content):
            body = strip_rust_comments(block.body)
            if _holds_lock_guard_across_await(body, _STD_GUARD_ACQUIRE_RE):
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"std_guard::{block.name}",
                        summary=(
                            f"Async function `{block.name}` appears to hold a std::sync lock guard across an await point"
                        ),
                        tier=3,
                        confidence="high",
                    )
                )
                continue

            if _holds_lock_guard_across_await(body, _ASYNC_GUARD_ACQUIRE_RE):
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"async_guard::{block.name}",
                        summary=(
                            f"Async function `{block.name}` appears to hold an async lock guard across another await point"
                        ),
                        tier=3,
                        confidence="medium",
                    )
                )
                continue

            if (
                file_uses_std_sync_locks
                and not _AWAIT_RE.search(body)
                and _BLOCKING_LOCK_CALL_RE.search(body)
            ):
                entries.append(
                    _entry(
                        absolute,
                        line=block.line,
                        name=f"blocking_lock::{block.name}",
                        summary=(
                            f"Async function `{block.name}` uses std::sync lock operations that can block executor threads"
                        ),
                        tier=3,
                        confidence="medium",
                    )
                )
    return entries, len(files)


def detect_drop_safety(path: Path) -> tuple[list[dict], int]:
    """Flag panic-style cleanup inside `Drop` implementations."""
    entries: list[dict] = []
    files = find_rust_files(path)
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_rust_text(absolute)
        if content is None:
            continue
        context = describe_rust_file(absolute)
        if not _is_runtime_source_file(context):
            continue

        for type_name, line, body in _iter_drop_methods(content):
            stripped = strip_rust_comments(body)
            if _DROP_PANIC_RE.search(stripped):
                entries.append(
                    _entry(
                        absolute,
                        line=line,
                        name=f"drop_panic::{type_name}",
                        summary=(
                            f"`Drop` impl for `{type_name}` contains `panic!`; panicking destructors can abort during unwinding"
                        ),
                        tier=3,
                        confidence="high",
                    )
                )
            if _has_fallible_drop_unwrap(stripped):
                entries.append(
                    _entry(
                        absolute,
                        line=line,
                        name=f"drop_unwrap::{type_name}",
                        summary=(
                            f"`Drop` impl for `{type_name}` uses `unwrap`/`expect`; destructor cleanup should stay infallible"
                        ),
                        tier=3,
                        confidence="high",
                    )
                )
    return entries, len(files)


def detect_unsafe_api_usage(path: Path) -> tuple[list[dict], int]:
    """Flag UB-adjacent unchecked APIs in runtime Rust code."""
    entries: list[dict] = []
    files = find_rust_files(path)
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_rust_text(absolute)
        if content is None:
            continue
        context = describe_rust_file(absolute)
        if not _is_runtime_source_file(context):
            continue

        stripped = read_rust_stripped_lines(absolute) or content
        for detector_name, pattern, summary, tier, confidence in _UNSAFE_API_PATTERNS:
            for match in pattern.finditer(stripped):
                if _should_skip_unsafe_api_match(detector_name, content, match.start()):
                    continue
                line = _line_number(stripped, match.start())
                entries.append(
                    _entry(
                        absolute,
                        line=line,
                        name=f"{detector_name}::{line}",
                        summary=summary,
                        tier=tier,
                        confidence=confidence,
                    )
                )
    return entries, len(files)




_STD_SYNC_LOCK_IMPORT_RE = re.compile(
    r"\bstd::sync::(?:Mutex|RwLock)\b"
    r"|use\s+std::sync::(?:Mutex|RwLock)\b"
    r"|use\s+std::sync::\{[^}]*\b(?:Mutex|RwLock)\b",
    re.DOTALL,
)


_BLOCKING_LOCK_CALL_RE = re.compile(r"\.\s*(?:lock|read|write)\s*\(\s*\)(?!\s*\.await)")


_AWAIT_RE = re.compile(r"\bawait\b")


_STD_GUARD_ACQUIRE_RE = re.compile(
    r"\blet\s+(?:mut\s+)?(?P<guard>[A-Za-z_]\w*)\s*=\s*.*?"
    r"\.\s*(?:lock|read|write)\s*\(\s*\)\s*"
    r"(?:\.\s*(?:unwrap|expect)\s*\([^)]*\)|\?)\s*;",
    re.DOTALL,
)


_ASYNC_GUARD_ACQUIRE_RE = re.compile(
    r"\blet\s+(?:mut\s+)?(?P<guard>[A-Za-z_]\w*)\s*=\s*.*?"
    r"\.\s*(?:lock|read|write)\s*\(\s*\)\s*\.await\s*;",
    re.DOTALL,
)


_DROP_PANIC_RE = re.compile(r"\bpanic!\s*\(")


_DROP_UNWRAP_RE = re.compile(r"\.\s*(?:unwrap|expect)\s*\(")


_INFALLIBLE_LAYOUT_UNWRAP_RE = re.compile(
    r"Layout::from_size_align\(\s*[^,\n]+\s*,\s*(?:1|2|4|8|16|32|64|128|256|512|1024)\s*\)"
    r"\s*\.\s*(?:unwrap|expect)\s*\([^)]*\)"
)


_VEC_REBUILD_RATIONALE_RE = re.compile(
    r"(?i)(safely reconstruct a vec|without leaking memory|rebuild vec)"
)


_UNSAFE_API_PATTERNS: tuple[tuple[str, re.Pattern[str], str, int, str], ...] = (
    (
        "transmute",
        re.compile(r"\b(?:std::mem::|mem::)?transmute(?:\s*::\s*<[^>]+>)?\s*\("),
        "Rust code uses `transmute`; prefer a checked conversion or document the layout invariants locally",
        3,
        "high",
    ),
    (
        "unreachable_unchecked",
        re.compile(r"\b(?:std::hint::|core::hint::)?unreachable_unchecked\s*\("),
        "Rust code uses `unreachable_unchecked`; this is UB if reached and needs airtight invariants",
        3,
        "high",
    ),
    (
        "unwrap_unchecked",
        re.compile(r"\.\s*unwrap_unchecked\s*\("),
        "Rust code uses `unwrap_unchecked`; keep it behind a proven invariant or replace it with checked handling",
        3,
        "high",
    ),
    (
        "from_utf8_unchecked",
        re.compile(r"\b(?:std::str::|std::string::String::)?from_utf8_unchecked\s*\("),
        "Rust code uses `from_utf8_unchecked`; prefer checked UTF-8 decoding unless invariants are explicit",
        2,
        "high",
    ),
    (
        "get_unchecked",
        re.compile(r"\.\s*get_unchecked(?:_mut)?\s*\("),
        "Rust code uses unchecked indexing; prove the bounds locally or switch to checked access",
        2,
        "high",
    ),
    (
        "from_raw_parts",
        re.compile(
            r"\b(?:std::slice::|core::slice::|slice::|Vec::|std::vec::Vec::|alloc::vec::Vec::)"
            r"from_raw_parts(?:_mut)?\s*\("
            r"|(?<!::)\bfrom_raw_parts(?:_mut)?\s*\("
        ),
        "Rust code builds slices from raw parts; validate pointer, length, and aliasing invariants close to the call",
        3,
        "high",
    ),
    (
        "zeroed",
        re.compile(r"\b(?:std::mem::|core::mem::|mem::)zeroed(?:::<[^>]+>)?\s*\("),
        "Rust code uses `mem::zeroed`; replace it with a safe initializer unless all-zero bytes are guaranteed valid",
        3,
        "high",
    ),
    (
        "uninitialized",
        re.compile(
            r"\b(?:std::mem::|core::mem::|mem::)uninitialized(?:::<[^>]+>)?\s*\("
        ),
        "Rust code uses `mem::uninitialized`; replace it with `MaybeUninit` and explicit initialization",
        3,
        "high",
    ),
)


def _uses_std_sync_locks(content: str) -> bool:
    stripped = strip_rust_comments(content)
    return bool(_STD_SYNC_LOCK_IMPORT_RE.search(stripped))


def _has_fallible_drop_unwrap(body: str) -> bool:
    sanitized = _INFALLIBLE_LAYOUT_UNWRAP_RE.sub("layout_ok()", body)
    return bool(_DROP_UNWRAP_RE.search(sanitized))


def _should_skip_unsafe_api_match(detector_name: str, content: str, offset: int) -> bool:
    if _looks_like_function_definition_token(content, offset):
        return True
    if _has_local_safety_rationale(content, offset):
        return True
    if detector_name == "transmute" and _looks_like_repr_transparent_cast(content, offset):
        return True
    if detector_name == "from_raw_parts" and _looks_like_from_raw_parts_wrapper_impl(content, offset):
        return True
    if detector_name == "from_raw_parts" and _looks_like_documented_vec_rebuild(content, offset):
        return True
    return False


def _nearby_comment_window(content: str, offset: int, *, max_lines: int) -> str:
    line_start = content.rfind("\n", 0, offset) + 1
    lines = content[:line_start].splitlines()
    window = lines[-max_lines:]
    comments = [line.strip() for line in window if line.strip().startswith("//")]
    return "\n".join(comments)


def _looks_like_from_raw_parts_wrapper_impl(content: str, offset: int) -> bool:
    name = _enclosing_function_name(content, offset)
    return name in {"from_raw_parts", "from_raw_parts_mut"}


def _looks_like_documented_vec_rebuild(content: str, offset: int) -> bool:
    line_start = content.rfind("\n", 0, offset) + 1
    line_end = content.find("\n", offset)
    if line_end == -1:
        line_end = len(content)
    line = content[line_start:line_end]
    if "Vec::from_raw_parts" not in line:
        return False
    comments = _nearby_comment_window(content, offset, max_lines=8)
    return bool(_VEC_REBUILD_RATIONALE_RE.search(comments))


def _enclosing_function_name(content: str, offset: int) -> str | None:
    for match in re.finditer(r"\bfn\s+([A-Za-z_]\w*)\b", content):
        body_start = _find_block_start(content, match.end())
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        if body_start <= offset <= body_end:
            return match.group(1)
    return None


def _looks_like_function_definition_token(content: str, offset: int) -> bool:
    line_start = content.rfind("\n", 0, offset) + 1
    line_end = content.find("\n", offset)
    if line_end == -1:
        line_end = len(content)
    line = content[line_start:line_end]
    column = offset - line_start
    prefix = line[:column]
    return bool(re.search(r"\bfn\s+$", prefix))


def _holds_lock_guard_across_await(body: str, acquire_re: re.Pattern[str]) -> bool:
    for match in acquire_re.finditer(body):
        guard = match.groupdict().get("guard", "")
        acquire_offset = match.end()

        acquire_depth = _brace_depth_at(body, acquire_offset)

        tail = body[acquire_offset:]
        await_match = _AWAIT_RE.search(tail)
        if await_match is None:
            continue

        before_await = tail[: await_match.start()]

        if guard and re.search(
            rf"\b(?:drop|std::mem::drop)\s*\(\s*{re.escape(guard)}\s*\)",
            before_await,
        ):
            continue

        if _scope_exits_before(before_await, acquire_depth):
            continue

        return True
    return False


def _brace_depth_at(text: str, offset: int) -> int:
    """Return the net brace depth at *offset* within *text*."""
    depth = 0
    for i in range(offset):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    return depth


def _scope_exits_before(text: str, acquire_depth: int) -> bool:
    """Return True if brace depth drops below *acquire_depth* anywhere in *text*.

    This means the block that contained the lock acquisition has ended,
    implicitly dropping the guard.
    """
    depth = acquire_depth
    for ch in text:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < acquire_depth:
                return True
    return False


__all__ = [
    "detect_async_locking",
    "detect_drop_safety",
    "detect_unsafe_api_usage",
]
