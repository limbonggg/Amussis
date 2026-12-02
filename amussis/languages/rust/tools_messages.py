"""Cargo, clippy, and rustdoc JSON diagnostic parsers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from amussis.languages.rust.support_manifest import find_workspace_root
from amussis.languages.rust.tools_cfg_parser import (
    _inline_cfg_test_module_line_ranges,
)


def _pick_primary_span(spans: list[dict[str, Any]]) -> dict[str, Any] | None:
    for span in spans:
        if span.get("is_primary"):
            return span
    return spans[0] if spans else None


def _parse_cargo_messages(
    output: str,
    scan_path: Path,
    *,
    allowed_levels: set[str],
    skip_inline_cfg_test_modules: bool = False,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int, str, str]] = set()
    scan_root = scan_path.resolve()
    workspace_root = find_workspace_root(scan_root)
    inline_test_cache: dict[str, tuple[tuple[int, int], ...]] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        data = _parse_json_object_line(line)
        if data is None:
            continue
        if data.get("reason") != "compiler-message":
            continue
        message = data.get("message") or {}
        level = str(message.get("level") or "").lower()
        if level not in allowed_levels:
            continue
        span = _pick_primary_span(list(message.get("spans") or []))
        if not span:
            continue
        filename = str(span.get("file_name") or "").strip()
        line_no = span.get("line_start")
        if not filename or not isinstance(line_no, int):
            continue
        source_path = Path(filename)
        if not source_path.is_absolute():
            source_path = workspace_root / source_path
        source_path = source_path.resolve()
        if not source_path.is_relative_to(scan_root):
            continue
        filename = source_path.relative_to(scan_root).as_posix()
        if skip_inline_cfg_test_modules and _should_skip_inline_cfg_test_module_diagnostic(
            scan_path,
            filename,
            line_no,
            inline_test_cache,
        ):
            continue
        code = (message.get("code") or {}).get("code") or ""
        rendered = str(message.get("rendered") or message.get("message") or "").strip()
        if not rendered:
            continue
        raw_col = span.get("column_start")
        diag_key = (
            filename,
            line_no,
            raw_col if isinstance(raw_col, int) else 0,
            code,
            rendered,
        )
        if diag_key in seen:
            continue
        seen.add(diag_key)
        summary = rendered.splitlines()[0].strip()
        if code and code not in summary:
            summary = f"[{code}] {summary}"
        entries.append(
            {
                "file": filename,
                "line": line_no,
                "message": summary,
            }
        )
    return entries


def _parse_json_object_line(line: str) -> dict[str, Any] | None:
    """Parse one cargo JSON line, ignoring human-readable noise."""
    if not line.startswith("{"):
        return None
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse_clippy_messages(output: str, scan_path: Path) -> list[dict[str, Any]]:
    """Parse cargo-clippy diagnostics, including denied warnings."""
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        skip_inline_cfg_test_modules=True,
    )


def _should_skip_inline_cfg_test_module_diagnostic(
    scan_path: Path,
    filename: str,
    line_no: int,
    inline_test_cache: dict[str, tuple[tuple[int, int], ...]],
) -> bool:
    source_file = _resolve_rust_source_file(scan_path, filename)
    if source_file is None:
        return False

    cache_key = str(source_file)
    ranges = inline_test_cache.get(cache_key)
    if ranges is None:
        source_text = _read_source_text(source_file)
        ranges = (
            tuple(_inline_cfg_test_module_line_ranges(source_text))
            if source_text is not None
            else tuple()
        )
        inline_test_cache[cache_key] = ranges

    return any(start <= line_no <= end for start, end in ranges)


def _resolve_rust_source_file(scan_path: Path, filename: str) -> Path | None:
    trimmed = filename.strip()
    if not trimmed or trimmed.startswith("<"):
        return None

    candidate = Path(trimmed)
    resolved = candidate if candidate.is_absolute() else (scan_path / candidate)
    try:
        normalized = resolved.resolve()
    except OSError:
        return None
    if normalized.suffix != ".rs" or not normalized.is_file():
        return None
    return normalized


def _read_source_text(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return None


def parse_cargo_errors(output: str, scan_path: Path) -> list[dict[str, Any]]:
    """Parse cargo-check compiler errors only."""
    return _parse_cargo_messages(output, scan_path, allowed_levels={"error"})


def parse_rustdoc_messages(output: str, scan_path: Path) -> list[dict[str, Any]]:
    """Parse rustdoc diagnostics, including denied warnings."""
    return _parse_cargo_messages(output, scan_path, allowed_levels={"warning", "error"})
