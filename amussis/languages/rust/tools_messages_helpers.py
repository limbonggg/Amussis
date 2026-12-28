"""Helper implementations for cargo, clippy, and rustdoc diagnostics."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from amussis.engine.contracts.zones import Zone, classify_file
from amussis.languages.rust.support_manifest import (
    find_workspace_root,
    normalize_crate_name,
)
from amussis.languages.rust.support_modules import build_workspace_package_index
from amussis.languages.rust.tools_cfg_parser import (
    _inline_cfg_test_module_line_ranges,
)
from amussis.languages.rust.tools_messages_parse import (
    _CLIPPY_PREFIX,
    _RUSTDOC_PREFIX,
    _diagnostic_dedup_key,
    _diagnostic_entry_id,
    _diagnostic_summary,
    _iter_cargo_diagnostics,
    _parse_json_object_line,
    _pick_primary_span,
    _resolve_diagnostic_location,
    _spanless_pseudo_entry,
)

_TEST_ZONE_EXEMPT_LINTS = frozenset(
    {
        "clippy::expect_used",
        "clippy::unwrap_used",
        "clippy::panic",
        "clippy::todo",
        "clippy::unimplemented",
    }
)

_WORKSPACE_DEDUP_LINTS = frozenset(
    {
        "clippy::cargo_common_metadata",
        "clippy::multiple_crate_versions",
        "clippy::wildcard_dependencies",
    }
)

_MISSING_PACKAGE_METADATA_RE = re.compile(r"package `([^`]+)` is missing")
_MISSING_FIELD_RE = re.compile(r"missing `package\.([^`]+)`")
_DEPENDENCY_RE = re.compile(r"dependency `([^`]+)`")
_DEPENDENCY_VERSIONS_RE = re.compile(r"dependency `([^`]+)`: ([0-9][^\n`]*)")
_SNIPPET_LIMIT = 500
_SUGGESTION_LIMIT = 300

_rust_zone_rules: list | None = None


def _rust_zone(filename: str) -> Zone:
    global _rust_zone_rules
    if _rust_zone_rules is None:
        from amussis.languages.rust.support_zones import RUST_ZONE_RULES

        _rust_zone_rules = RUST_ZONE_RULES
    return classify_file(filename, _rust_zone_rules)


def _is_test_zone_file(filename: str) -> bool:
    return _rust_zone(filename) is Zone.TEST


def _is_non_production_zone_file(filename: str) -> bool:
    return _rust_zone(filename) is not Zone.PRODUCTION


def _span_text(span: dict[str, Any]) -> str:
    lines = [
        str(chunk["text"]).rstrip()
        for chunk in span.get("text") or []
        if isinstance(chunk, dict) and isinstance(chunk.get("text"), str)
    ]
    return "\n".join(lines).strip()[:_SNIPPET_LIMIT]


def _package_slug(text: str) -> str | None:
    match = _MISSING_PACKAGE_METADATA_RE.search(text)
    if match is None:
        return None
    return normalize_crate_name(match.group(1))


def _missing_metadata_slug(text: str) -> str | None:
    match = _MISSING_FIELD_RE.search(text)
    if match is None:
        return None
    field = match.group(1)
    package_slug = _package_slug(text)
    if package_slug:
        return f"{package_slug}::{field}"
    return field


def _multiple_versions_slug(text: str) -> str | None:
    match = _DEPENDENCY_VERSIONS_RE.search(text)
    if match is not None:
        versions = match.group(2).strip().replace(" ", "")
        return f"{match.group(1)}@{versions}"
    match = _DEPENDENCY_RE.search(text)
    if match is not None:
        return match.group(1)
    return None


def workspace_fact_slug(code: str, message: dict[str, Any]) -> str:
    """Stable per-fact discriminator for a workspace-level cargo lint."""
    text = str(message.get("message") or "")
    if code == "clippy::cargo_common_metadata":
        slug = _missing_metadata_slug(text)
        if slug is not None:
            return slug
    elif code == "clippy::multiple_crate_versions":
        slug = _multiple_versions_slug(text)
        if slug is not None:
            return slug
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
    return f"{code}@{digest}"


def _string_value(value: object) -> str:
    if value:
        return str(value)
    return ""


def _is_boilerplate_help_text(text: str) -> bool:
    if not text:
        return True
    return text.startswith("for further information visit") or text.startswith(
        "to override"
    )


def _child_replacement_text(child: dict[str, Any]) -> str | None:
    replacements = [
        str(child_span["suggested_replacement"]).strip()
        for child_span in child.get("spans") or []
        if isinstance(child_span, dict) and child_span.get("suggested_replacement")
    ]
    if not replacements:
        return None
    return " ".join(replacements)


def _child_help_text(child: object) -> str | None:
    if not isinstance(child, dict) or _string_value(child.get("level")) != "help":
        return None
    text = _string_value(child.get("message")).strip()
    replacements = _child_replacement_text(child)
    if replacements is not None:
        if text:
            return f"{text}: {replacements}"
        return replacements
    if _is_boilerplate_help_text(text):
        return None
    return text


def help_suggestion(message: dict[str, Any], span: dict[str, Any]) -> str:
    """Actionable help text from diagnostic children, minus boilerplate."""
    parts: list[str] = []
    for child in message.get("children") or []:
        part = _child_help_text(child)
        if part is not None:
            parts.append(part)
    if not parts:
        replacement = span.get("suggested_replacement")
        if isinstance(replacement, str) and replacement.strip():
            parts.append(replacement.strip())
    return " ".join(parts).strip()[:_SUGGESTION_LIMIT]


def _diagnostic_kind(code: str) -> str | None:
    if code.startswith(_CLIPPY_PREFIX):
        return code[len(_CLIPPY_PREFIX) :] or None
    if code.startswith(_RUSTDOC_PREFIX):
        return code[len(_RUSTDOC_PREFIX) :] or None
    return code


def diagnostic_detail(message: dict[str, Any], span: dict[str, Any], code: str, line_no: int) -> dict[str, Any]:
    """Persisted ``detail`` payload for one diagnostic."""
    detail: dict[str, Any] = {"line": line_no}
    column = span.get("column_start")
    if isinstance(column, int) and column > 0:
        detail["column"] = column
    if code:
        detail["code"] = code
        kind = _diagnostic_kind(code)
        if kind:
            detail["kind"] = kind
    snippet = _span_text(span)
    if snippet:
        detail["snippet"] = snippet
    suggestion = help_suggestion(message, span)
    if suggestion:
        detail["suggestion"] = suggestion
    return detail


def _common_metadata_manifest(message: dict[str, Any], workspace_root: Path, package_index: dict[str, Path]) -> Path | None:
    match = _MISSING_PACKAGE_METADATA_RE.search(str(message.get("message") or ""))
    if match is None:
        return None
    normalized = normalize_crate_name(match.group(1))
    manifest_dir = package_index.get(normalized or "")
    if manifest_dir is not None:
        return (manifest_dir / "Cargo.toml").resolve()
    root_manifest = workspace_root / "Cargo.toml"
    if root_manifest.is_file():
        return root_manifest.resolve()
    return None


def _member_manifest_for_scan(scan_root: Path) -> Path | None:
    member_manifest = scan_root / "Cargo.toml"
    if member_manifest.is_file():
        return member_manifest.resolve()
    from amussis.languages.rust.support_manifest import find_manifest_dir

    enclosing = find_manifest_dir(scan_root)
    if enclosing is not None:
        return (enclosing / "Cargo.toml").resolve()
    return None


def _multiple_versions_manifest(workspace_root: Path, scan_root: Path | None) -> Path | None:
    root_manifest = workspace_root / "Cargo.toml"
    if not root_manifest.is_file():
        return None
    if (
        scan_root is not None
        and not root_manifest.resolve().is_relative_to(scan_root)
        and scan_root.resolve().is_relative_to(workspace_root)
    ):
        member_manifest = _member_manifest_for_scan(scan_root)
        if member_manifest is not None:
            return member_manifest
    return root_manifest.resolve()


def _wildcard_manifest(data: dict[str, Any]) -> Path | None:
    manifest_path = data.get("manifest_path")
    if isinstance(manifest_path, str) and manifest_path.strip():
        return Path(manifest_path).resolve()
    return None


def workspace_lint_file(code: str, message: dict[str, Any], data: dict[str, Any], workspace_root: Path, package_index: dict[str, Path] | None, scan_root: Path | None = None) -> Path | None:
    """Owning manifest for a workspace-level cargo lint, if resolvable."""
    if code == "clippy::cargo_common_metadata" and package_index is not None:
        return _common_metadata_manifest(message, workspace_root, package_index)
    if code == "clippy::multiple_crate_versions":
        return _multiple_versions_manifest(workspace_root, scan_root)
    if code == "clippy::wildcard_dependencies":
        return _wildcard_manifest(data)
    return None


def should_skip_inline_cfg_test_module_diagnostic(scan_path: Path, filename: str, line_no: int, inline_test_cache: dict[str, tuple[tuple[int, int], ...]]) -> bool:
    source_file = resolve_rust_source_file(scan_path, filename)
    if source_file is None:
        return False
    cache_key = str(source_file)
    ranges = inline_test_cache.get(cache_key)
    if ranges is None:
        source_text = read_source_text(source_file)
        ranges = (
            tuple(_inline_cfg_test_module_line_ranges(source_text))
            if source_text is not None
            else tuple()
        )
        inline_test_cache[cache_key] = ranges
    return any(start <= line_no <= end for start, end in ranges)


def resolve_rust_source_file(scan_path: Path, filename: str) -> Path | None:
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


def read_source_text(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return None


class _ParseState:
    def __init__(self, scan_path: Path, skip_inline_cfg_test_modules: bool) -> None:
        self.scan_path = scan_path
        self.scan_root = scan_path.resolve()
        self.workspace_root = find_workspace_root(self.scan_root)
        self.skip_inline_cfg_test_modules = skip_inline_cfg_test_modules
        self.entries: list[dict[str, Any]] = []
        self.seen: set[tuple[str, int, int, str, str]] = set()
        self.seen_workspace: set[tuple[str, str, str]] = set()
        self.inline_test_cache: dict[str, tuple[tuple[int, int], ...]] = {}
        self.test_zone_cache: dict[str, bool] = {}
        self.package_index: dict[str, Path] | None = None
        self.spanless_seen: set[str] = set()
        self.spanless_emitted = False


def _record_spanless(state: _ParseState, data: dict[str, Any], message: dict[str, Any], level: str, code: str, rendered: str) -> None:
    if level != "error" or state.spanless_emitted or not rendered:
        return
    pseudo = _spanless_pseudo_entry(
        message, data, code, state.scan_root, state.workspace_root
    )
    if pseudo is None or pseudo["id"] in state.spanless_seen:
        return
    state.spanless_seen.add(pseudo["id"])
    state.spanless_emitted = True
    state.entries.append(pseudo)


def _diagnostic_location(state: _ParseState, data: dict[str, Any], message: dict[str, Any], span: object, level: str, code: str, rendered: str) -> tuple[str, int] | None:
    if span is None:
        _record_spanless(state, data, message, level, code, rendered)
        return None
    return _resolve_diagnostic_location(span, state.workspace_root, state.scan_root)


def _is_exempt_non_production(state: _ParseState, filename: str, code: str) -> bool:
    if code not in _TEST_ZONE_EXEMPT_LINTS:
        return False
    is_exempt_zone = state.test_zone_cache.get(filename)
    if is_exempt_zone is None:
        is_exempt_zone = _is_non_production_zone_file(filename)
        state.test_zone_cache[filename] = is_exempt_zone
    return is_exempt_zone


@dataclass(frozen=True)
class _DiagnosticDraft:
    data: dict[str, Any]
    message: dict[str, Any]
    span: dict[str, Any]
    code: str
    rendered: str
    filename: str
    line_no: int
    fact_slug: str | None = None


def _passes_diagnostic_filters(state: _ParseState, draft: _DiagnosticDraft) -> bool:
    if state.skip_inline_cfg_test_modules and should_skip_inline_cfg_test_module_diagnostic(
        state.scan_path, draft.filename, draft.line_no, state.inline_test_cache
    ):
        return False
    if not draft.rendered:
        return False
    return not _is_exempt_non_production(state, draft.filename, draft.code)


def _workspace_fact_text(message: dict[str, Any], rendered: str) -> str:
    message_text = _string_value(message.get("message")).strip()
    if message_text:
        return message_text
    return rendered.splitlines()[0].strip()


def _attributed_key(attributed: Path | None) -> str:
    if attributed is None:
        return ""
    return attributed.as_posix()


def _apply_workspace_dedup(
    state: _ParseState, draft: _DiagnosticDraft
) -> _DiagnosticDraft | None:
    if draft.code not in _WORKSPACE_DEDUP_LINTS:
        return draft
    fact_text = _workspace_fact_text(draft.message, draft.rendered)
    if state.package_index is None and draft.code == "clippy::cargo_common_metadata":
        state.package_index = build_workspace_package_index(state.workspace_root)
    attributed = workspace_lint_file(
        draft.code, draft.message, draft.data,
        state.workspace_root, state.package_index, state.scan_root,
    )
    workspace_key = (draft.code, fact_text, _attributed_key(attributed))
    if workspace_key in state.seen_workspace:
        return None
    state.seen_workspace.add(workspace_key)
    fact_slug = workspace_fact_slug(draft.code, draft.message)
    if attributed is None:
        return replace(draft, fact_slug=fact_slug)
    if not attributed.is_relative_to(state.scan_root):
        return None
    filename = attributed.relative_to(state.scan_root).as_posix()
    return replace(draft, filename=filename, line_no=1, fact_slug=fact_slug)


def _build_diagnostic_entry(
    state: _ParseState, draft: _DiagnosticDraft
) -> dict[str, Any] | None:
    raw_col = draft.span.get("column_start")
    diag_key = _diagnostic_dedup_key(
        draft.filename, draft.line_no, raw_col, draft.code,
        draft.message, draft.rendered,
    )
    if diag_key in state.seen:
        return None
    state.seen.add(diag_key)
    summary = _diagnostic_summary(draft.rendered, draft.code)
    detail = diagnostic_detail(draft.message, draft.span, draft.code, draft.line_no)
    entry: dict[str, Any] = {
        "file": draft.filename,
        "line": draft.line_no,
        "message": summary,
        "detail": detail,
    }
    if draft.fact_slug is not None:
        detail["fact"] = draft.fact_slug
        entry["id"] = f"{draft.code}::{draft.fact_slug}"
    else:
        entry["id"] = _diagnostic_entry_id(draft.code, draft.line_no, raw_col, summary)
    return entry


def _rendered_message(message: dict[str, Any]) -> str:
    rendered_value = message.get("rendered")
    if rendered_value:
        return str(rendered_value).strip()
    return _string_value(message.get("message")).strip()


def _spans_list(message: dict[str, Any]) -> list[Any]:
    spans = message.get("spans")
    if not spans:
        return []
    return list(spans)


def parse_cargo_messages(output: str, scan_path: Path, *, allowed_levels: set[str], skip_inline_cfg_test_modules: bool = False, code_filter: str = "all") -> list[dict[str, Any]]:
    """Parse cargo JSON diagnostics partitioned by code namespace."""
    state = _ParseState(scan_path, skip_inline_cfg_test_modules)
    for data, message, level, code in _iter_cargo_diagnostics(output, allowed_levels=allowed_levels, code_filter=code_filter):
        span = _pick_primary_span(_spans_list(message))
        rendered = _rendered_message(message)
        location = _diagnostic_location(state, data, message, span, level, code, rendered)
        if location is None:
            continue
        filename, line_no = location
        draft = _DiagnosticDraft(data, message, span, code, rendered, filename, line_no)
        if not _passes_diagnostic_filters(state, draft):
            continue
        deduped = _apply_workspace_dedup(state, draft)
        if deduped is None:
            continue
        entry = _build_diagnostic_entry(state, deduped)
        if entry is not None:
            state.entries.append(entry)
    return state.entries


def _failed_package_id(raw_line: str) -> str | None:
    data = _parse_json_object_line(raw_line.strip())
    if data is None or data.get("reason") != "compiler-message":
        return None
    level = str((data.get("message") or {}).get("level") or "").lower()
    if level != "error":
        return None
    package_id = data.get("package_id")
    if isinstance(package_id, str) and package_id:
        return package_id
    return None


def failed_package_ids(output: str) -> list[str]:
    failed: dict[str, None] = {}
    for raw_line in output.splitlines():
        package_id = _failed_package_id(raw_line)
        if package_id is not None:
            failed.setdefault(package_id, None)
    return list(failed)
