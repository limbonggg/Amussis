"""Line-level parsing helpers for cargo JSON diagnostic messages.

Extracted from ``tools_messages`` so the phase parser stays a thin
orchestrator: JSON decode/filtering, span selection, location resolution,
identity construction, and spanless fallback live together here.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_CLIPPY_PREFIX = "clippy::"
_RUSTDOC_PREFIX = "rustdoc::"


def _diagnostic_code(message: dict[str, Any]) -> str:
    """Lint/error code string, tolerating a bare-string ``code`` field.

    Cargo's stable shape is ``{"code": "..."}`` but a third-party or
    future emitter may send a bare string; the old ``.get`` access
    raised ``AttributeError`` and nuked the whole phase (§5).
    """
    raw = message.get("code")
    if isinstance(raw, dict):
        value = raw.get("code")
        return value if isinstance(value, str) else ""
    return raw if isinstance(raw, str) else ""


def _parse_json_object_line(line: str) -> dict[str, Any] | None:
    """Parse one cargo JSON line, ignoring human-readable noise."""
    if not line.startswith("{"):
        return None
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _parse_compiler_message_line(
    line: str,
) -> tuple[dict[str, Any], dict[str, Any], str] | None:
    """Extract ``(data, message, level)`` from one ``compiler-message`` line."""
    data = _parse_json_object_line(line)
    if data is None or data.get("reason") != "compiler-message":
        return None
    message = data.get("message") or {}
    if not isinstance(message, dict):
        return None
    return data, message, str(message.get("level") or "").lower()


def _code_allowed(code: str, code_filter: str) -> bool:
    """Whether ``code`` belongs to the namespace selected by ``code_filter``."""
    if code_filter == "clippy":
        return code.startswith(_CLIPPY_PREFIX)
    if code_filter == "rustdoc":
        return code.startswith(_RUSTDOC_PREFIX)
    if code_filter == "rustc":
        return not code.startswith((_CLIPPY_PREFIX, _RUSTDOC_PREFIX))
    return True


def _iter_cargo_diagnostics(
    output: str,
    *,
    allowed_levels: set[str],
    code_filter: str,
) -> Iterator[tuple[dict[str, Any], dict[str, Any], str, str]]:
    """Yield ``(data, message, level, code)`` for each allowed diagnostic.

    ``code_filter``: ``all`` (legacy/unfiltered), ``clippy`` (clippy::*
    only), ``rustc`` (non-clippy/non-rustdoc, warning+error), ``rustdoc``
    (rustdoc::* only). The namespace partition is applied before span
    handling so a rustdoc-phase compiler error drives failure
    attribution via ``parse_rustdoc_messages_with_failures`` without
    minting an item. Codeless diagnostics (``code: null``) have no
    clippy/rustdoc namespace, so they drop here; the rustc parser is
    their single home. Rustdoc tool_failed needs no codeless item —
    failure attribution is computed independently from package_id.

    Backlog routing is by run, not by lint name: the forced command
    already limited output to the forced groups. Scored clippy likewise
    drops no lint by name — project config decides.
    """
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parsed = _parse_compiler_message_line(line)
        if parsed is None:
            continue
        data, message, level = parsed
        if level not in allowed_levels:
            continue
        code = _diagnostic_code(message)
        # Namespace partition (§2) — checked before span handling so a
        # rustdoc-phase compiler error drives failure attribution via
        # ``parse_rustdoc_messages_with_failures`` without minting an item.
        # Codeless diagnostics (``code: null``) have no clippy/rustdoc
        # namespace, so they drop here; the rustc parser is their single
        # home. Rustdoc tool_failed needs no codeless item — failure
        # attribution is computed independently from package_id.
        if not _code_allowed(code, code_filter):
            continue
        yield data, message, level, code


def _usable_span(span: dict[str, Any]) -> bool:
    return (
        isinstance(span.get("file_name"), str)
        and bool(str(span.get("file_name") or "").strip())
        and isinstance(span.get("line_start"), int)
    )


def _dict_spans(spans: list[Any]) -> list[dict[str, Any]]:
    dicts: list[dict[str, Any]] = []
    for span in spans:
        if isinstance(span, dict):
            dicts.append(span)
    return dicts


def _usable_spans(dicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [span for span in dicts if _usable_span(span)]


def _has_primary_span(dicts: list[dict[str, Any]]) -> bool:
    for span in dicts:
        if span.get("is_primary"):
            return True
    return False


def _pick_primary_span(spans: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Span to file on: usable primary preferred (§5.5 merged rule).

    First span with a usable file+line, primary preferred. A primary
    marked but unusable (empty ``file_name``) rescues to the first
    usable span; a diagnostic with no primary marked at all is dropped
    rather than filed in its first secondary's file (§5.4).
    """
    dicts = _dict_spans(spans)
    usable = _usable_spans(dicts)
    for span in usable:
        if span.get("is_primary"):
            return span
    if not _has_primary_span(dicts):
        return None
    if not usable:
        return None
    return usable[0]


def _resolve_diagnostic_location(
    span: dict[str, Any],
    workspace_root: Path,
    scan_root: Path,
) -> tuple[str, int] | None:
    """Scan-relative location for a span, or ``None`` when unusable.

    Relative source paths resolve against the workspace root; anything
    outside the scan root is filtered out before filing.
    """
    filename = str(span.get("file_name") or "").strip()
    line_no = span.get("line_start")
    if not filename or not isinstance(line_no, int):
        return None
    source_path = Path(filename)
    if not source_path.is_absolute():
        source_path = workspace_root / source_path
    source_path = source_path.resolve()
    if not source_path.is_relative_to(scan_root):
        return None
    return source_path.relative_to(scan_root).as_posix(), line_no


def _diagnostic_summary(rendered: str, code: str, *, fallback: str = "") -> str:
    """First rendered line, prefixed with the code when the line lacks it."""
    summary = rendered.splitlines()[0].strip() if rendered else fallback
    if code and code not in summary:
        summary = f"[{code}] {summary}"
    return summary


def _diagnostic_dedup_key(
    filename: str,
    line_no: int,
    raw_col: Any,
    code: str,
    message: dict[str, Any],
    rendered: str,
) -> tuple[str, int, int, str, str]:
    """Structured dedup key for diagnostics re-emitted across targets.

    Keys on the structured message text, not the full rendered output:
    the same fact renders with different boilerplate tails depending on
    the emitting target.
    """
    structured_message = str(message.get("message") or "").strip()
    return (
        filename,
        line_no,
        raw_col if isinstance(raw_col, int) else 0,
        code,
        structured_message or rendered,
    )


def _diagnostic_entry_id(
    code: str,
    line_no: int,
    raw_col: Any,
    summary: str,
) -> str:
    """Stable per-diagnostic identity (§1): {code}@{line}:{column}.

    Falls back to a message digest when the column is absent so two
    diagnostics on one line never collapse onto one work item.
    """
    col_value = raw_col if isinstance(raw_col, int) and raw_col > 0 else None
    if col_value is not None:
        return f"{code or 'diagnostic'}@{line_no}:{col_value}"
    digest = hashlib.sha1(summary.encode("utf-8")).hexdigest()[:8]
    return f"{code or 'diagnostic'}@{line_no}:{digest}"


def _manifest_for_spanless_entry(
    data: dict[str, Any], workspace_root: Path
) -> Path | None:
    manifest_path = data.get("manifest_path")
    if isinstance(manifest_path, str) and manifest_path.strip():
        return Path(manifest_path).resolve()
    manifest = (workspace_root / "Cargo.toml").resolve()
    if not manifest.is_file():
        return None
    return manifest


def _spanless_detail(code: str) -> dict[str, Any]:
    detail: dict[str, Any] = {"line": 1, "spanless": True}
    if code:
        detail["code"] = code
        detail["kind"] = code
    return detail


def _spanless_pseudo_entry(
    message: dict[str, Any],
    data: dict[str, Any],
    code: str,
    scan_root: Path,
    workspace_root: Path,
) -> dict[str, Any] | None:
    """Manifest-attributed pseudo-entry for a spanless error (§5.3).

    Spanless crate-level errors (manifest/linker/build-script) carry no
    file; filing the first such error on the owning manifest makes the
    reduced-coverage reason actionable instead of a generic failure.
    Only error-level diagnostics mint a pseudo-entry.
    """
    manifest = _manifest_for_spanless_entry(data, workspace_root)
    if manifest is None or not manifest.is_relative_to(scan_root):
        return None
    rendered = str(message.get("rendered") or message.get("message") or "").strip()
    summary = _diagnostic_summary(rendered, code, fallback="spanless diagnostic")
    digest = hashlib.sha1(summary.encode("utf-8")).hexdigest()[:10]
    return {
        "file": manifest.relative_to(scan_root).as_posix(),
        "line": 1,
        "message": summary,
        "detail": _spanless_detail(code),
        "id": f"{code or 'spanless'}@{digest}",
    }
