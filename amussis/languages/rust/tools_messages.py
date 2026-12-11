"""Cargo, clippy, and rustdoc JSON diagnostic parsers."""

from __future__ import annotations

import hashlib
import json
import re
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

_CLIPPY_PREFIX = "clippy::"

# Restriction lints whose presence in test code is the test contract
# (panic-on-failure), not a defect. They never produce findings in
# test-zone files; production-zone occurrences still report.
_TEST_ZONE_EXEMPT_LINTS = frozenset(
    {
        "clippy::expect_used",
        "clippy::unwrap_used",
        "clippy::panic",
    }
)

# Cargo-group lints cargo re-emits per checked target with identical
# message text on an arbitrary target span. One underlying fact, so
# dedup by (code, message text) and attribute to the owning manifest.
_WORKSPACE_DEDUP_LINTS = frozenset(
    {
        "clippy::cargo_common_metadata",
        "clippy::multiple_crate_versions",
    }
)

_MISSING_PACKAGE_METADATA_RE = re.compile(r"package `([^`]+)` is missing")

_MISSING_FIELD_RE = re.compile(r"missing `package\.([^`]+)`")
_DEPENDENCY_RE = re.compile(r"dependency `([^`]+)`")
_DEPENDENCY_VERSIONS_RE = re.compile(r"dependency `([^`]+)`: ([0-9][^\n`]*)")


def _workspace_fact_slug(code: str, message: dict[str, Any]) -> str:
    """Stable per-fact discriminator for a workspace-level cargo lint.

    Reattributed entries share one manifest file and line, so without a
    discriminator distinct facts (missing ``categories`` vs
    ``description``; ``syn`` vs ``windows-sys``) would collapse onto one
    work-item id. The missing field / dependency name is the fact; fall
    back to a short digest of the message text (never the rendered form — it varies per emitting target for the same fact).
    """
    text = str(message.get("message") or "")
    if code == "clippy::cargo_common_metadata":
        match = _MISSING_FIELD_RE.search(text)
        if match:
            return match.group(1)
    elif code == "clippy::multiple_crate_versions":
        match = _DEPENDENCY_VERSIONS_RE.search(text)
        if match:
            versions = match.group(2).strip().replace(" ", "")
            return f"{match.group(1)}@{versions}"
        match = _DEPENDENCY_RE.search(text)
        if match:
            return match.group(1)
    # Fallback digests the message text, not the rendered form: the same
    # fact renders with different boilerplate tails per emitting target, so
    # a rendered digest would give one fact several slugs — reintroducing
    # the duplication the (code, message-text) dedup key just removed.
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
    return f"{code}@{digest}"

_SNIPPET_LIMIT = 500
_SUGGESTION_LIMIT = 300

_rust_zone_rules: list | None = None


def _is_test_zone_file(filename: str) -> bool:
    """Classify ``filename`` with the Rust zone rules (lazy import of the
    leaf module: importing the rules from the package ``__init__`` would
    edge back into the package and close a runtime import cycle)."""
    global _rust_zone_rules
    if _rust_zone_rules is None:
        # Leaf module, not the package: importing from
        # ``amussis.languages.rust`` here edges back into the package
        # __init__, which imports phases -> tools -> this module.
        from amussis.languages.rust.support_zones import RUST_ZONE_RULES

        _rust_zone_rules = RUST_ZONE_RULES
    return classify_file(filename, _rust_zone_rules) is Zone.TEST


def _span_text(span: dict[str, Any]) -> str:
    lines = [
        str(chunk["text"]).rstrip()
        for chunk in span.get("text") or []
        if isinstance(chunk, dict) and isinstance(chunk.get("text"), str)
    ]
    return "\n".join(lines).strip()[:_SNIPPET_LIMIT]


def _help_suggestion(message: dict[str, Any], span: dict[str, Any]) -> str:
    """Actionable help text from diagnostic children, minus boilerplate.

    Clippy's bare ``for further information visit ...`` and
    ``to override ... add #[allow(...)]`` help lines carry no action;
    the actionable payload is the help message plus any
    ``suggested_replacement`` its spans carry (e.g. the backticked
    token a ``doc_markdown`` finding is missing).
    """
    parts: list[str] = []
    for child in message.get("children") or []:
        if not isinstance(child, dict) or str(child.get("level") or "") != "help":
            continue
        text = str(child.get("message") or "").strip()
        replacements = [
            str(child_span["suggested_replacement"]).strip()
            for child_span in child.get("spans") or []
            if isinstance(child_span, dict) and child_span.get("suggested_replacement")
        ]
        if replacements:
            joined = " ".join(replacements)
            parts.append(f"{text}: {joined}" if text else joined)
            continue
        if (
            not text
            or text.startswith("for further information visit")
            or text.startswith("to override")
        ):
            continue
        parts.append(text)
    if not parts:
        replacement = span.get("suggested_replacement")
        if isinstance(replacement, str) and replacement.strip():
            parts.append(replacement.strip())
    return " ".join(parts).strip()[:_SUGGESTION_LIMIT]


def _diagnostic_detail(
    message: dict[str, Any],
    span: dict[str, Any],
    code: str,
    line_no: int,
) -> dict[str, Any]:
    """Persisted ``detail`` payload for one diagnostic.

    ``line`` is the repo-wide detail convention (and lets ``show``
    render the snippet at the cited line); ``kind`` carries the bare
    clippy lint name so plan clustering splits per lint.
    """
    detail: dict[str, Any] = {"line": line_no}
    column = span.get("column_start")
    if isinstance(column, int) and column > 0:
        detail["column"] = column
    if code:
        detail["code"] = code
        if code.startswith(_CLIPPY_PREFIX):
            lint = code[len(_CLIPPY_PREFIX) :]
            if lint:
                detail["kind"] = lint
    snippet = _span_text(span)
    if snippet:
        detail["snippet"] = snippet
    suggestion = _help_suggestion(message, span)
    if suggestion:
        detail["suggestion"] = suggestion
    return detail


def _workspace_lint_file(
    code: str,
    message: dict[str, Any],
    data: dict[str, Any],
    workspace_root: Path,
    package_index: dict[str, Path] | None,
) -> Path | None:
    """Owning manifest for a workspace-level cargo lint, if resolvable.

    ``cargo_common_metadata`` names the package it concerns in the
    message (the envelope ``manifest_path`` is merely the target cargo
    happened to be checking); ``multiple_crate_versions`` concerns the
    whole workspace dependency graph, owned by the root manifest.
    """
    if code == "clippy::cargo_common_metadata" and package_index is not None:
        match = _MISSING_PACKAGE_METADATA_RE.search(str(message.get("message") or ""))
        if match:
            normalized = normalize_crate_name(match.group(1))
            manifest_dir = package_index.get(normalized or "")
            if manifest_dir is not None:
                return (manifest_dir / "Cargo.toml").resolve()
    if code == "clippy::multiple_crate_versions":
        root_manifest = workspace_root / "Cargo.toml"
        if root_manifest.is_file():
            return root_manifest.resolve()
    manifest_path = data.get("manifest_path")
    if isinstance(manifest_path, str) and manifest_path.strip():
        return Path(manifest_path).resolve()
    return None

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
    seen_workspace: set[tuple[str, str]] = set()
    scan_root = scan_path.resolve()
    workspace_root = find_workspace_root(scan_root)
    inline_test_cache: dict[str, tuple[tuple[int, int], ...]] = {}
    test_zone_cache: dict[str, bool] = {}
    package_index: dict[str, Path] | None = None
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
        if code in _TEST_ZONE_EXEMPT_LINTS:
            is_test_zone = test_zone_cache.get(filename)
            if is_test_zone is None:
                is_test_zone = _is_test_zone_file(filename)
                test_zone_cache[filename] = is_test_zone
            if is_test_zone:
                continue
        fact_slug: str | None = None
        if code in _WORKSPACE_DEDUP_LINTS:
            # Key on the structured message text, not the full rendered
            # output: the same fact renders with different boilerplate
            # tails depending on the emitting target.
            fact_text = (
                str(message.get("message") or "").strip()
                or rendered.splitlines()[0].strip()
            )
            workspace_key = (code, fact_text)
            if workspace_key in seen_workspace:
                continue
            seen_workspace.add(workspace_key)
            fact_slug = _workspace_fact_slug(code, message)
            if package_index is None and code == "clippy::cargo_common_metadata":
                package_index = build_workspace_package_index(workspace_root)
            attributed = _workspace_lint_file(
                code, message, data, workspace_root, package_index
            )
            if attributed is not None:
                if not attributed.is_relative_to(scan_root):
                    continue
                filename = attributed.relative_to(scan_root).as_posix()
                line_no = 1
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
        detail = _diagnostic_detail(message, span, code, line_no)
        entry: dict[str, Any] = {
            "file": filename,
            "line": line_no,
            "message": summary,
            "detail": detail,
        }
        if fact_slug is not None:
            detail["fact"] = fact_slug
            entry["id"] = f"{code}::{fact_slug}"
        entries.append(entry)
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


def parse_rustdoc_messages_with_failures(
    output: str, scan_path: Path
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse rustdoc diagnostics plus the package ids that failed.

    Consolidated `cargo doc --workspace` runs attribute every
    compiler-message to its emitting package via `package_id`; collecting
    the error-level ids preserves per-package failure attribution (the
    first failing package prefixes the failure message) without a
    per-package invocation fan-out.
    """
    entries = parse_rustdoc_messages(output, scan_path)
    failed: list[str] = []
    for raw_line in output.splitlines():
        data = _parse_json_object_line(raw_line.strip())
        if data is None or data.get("reason") != "compiler-message":
            continue
        level = str((data.get("message") or {}).get("level") or "").lower()
        if level != "error":
            continue
        package_id = data.get("package_id")
        if isinstance(package_id, str) and package_id and package_id not in failed:
            failed.append(package_id)
    return entries, {"failed_package_ids": failed}
