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
_RUSTDOC_PREFIX = "rustdoc::"

# Restriction lints whose presence in test code is the test contract
# (panic-on-failure), not a defect. They never produce findings in
# test-zone files; production-zone occurrences still report.
_TEST_ZONE_EXEMPT_LINTS = frozenset(
    {
        "clippy::expect_used",
        "clippy::unwrap_used",
        "clippy::panic",
        "clippy::todo",
        "clippy::unimplemented",
    }
)

# Scored clippy drops nothing by lint name (workspace-fact dedup aside):
# whatever the project's config emits is scored. The backlog run's
# `-A clippy::all` + forced groups (tools.py) is what limits its output
# to the forced set, so the backlog parser routes by run and keeps every
# `clippy::*` diagnostic that run emits — no lint-name allowlist.

# Cargo-group lints cargo re-emits per checked target with identical
# message text on an arbitrary target span. One underlying fact, so
# dedup by (code, message text) and attribute to the owning manifest.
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
        package_match = _MISSING_PACKAGE_METADATA_RE.search(text)
        package_slug = (
            normalize_crate_name(package_match.group(1)) if package_match else None
        )
        match = _MISSING_FIELD_RE.search(text)
        if match:
            field = match.group(1)
            return f"{package_slug}::{field}" if package_slug else field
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


def _rust_zone(filename: str) -> Zone:
    global _rust_zone_rules
    if _rust_zone_rules is None:
        # Leaf module, not the package: importing from
        # ``amussis.languages.rust`` here edges back into the package
        # __init__, which imports phases -> tools -> this module.
        from amussis.languages.rust.support_zones import RUST_ZONE_RULES

        _rust_zone_rules = RUST_ZONE_RULES
    return classify_file(filename, _rust_zone_rules)


def _is_test_zone_file(filename: str) -> bool:
    """Classify ``filename`` with the Rust zone rules (lazy import of the
    leaf module: importing the rules from the package ``__init__`` would
    edge back into the package and close a runtime import cycle)."""
    return _rust_zone(filename) is Zone.TEST


def _is_non_production_zone_file(filename: str) -> bool:
    """Restriction lints are production-only: exempt in every non-production
    zone (test, script/benches/examples/fuzz, config, generated, vendor)."""
    return _rust_zone(filename) is not Zone.PRODUCTION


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
        elif code.startswith(_RUSTDOC_PREFIX):
            lint = code[len(_RUSTDOC_PREFIX) :]
            if lint:
                detail["kind"] = lint
        else:
            # Per-code kind for rustc diagnostics (dead_code, unused_imports,
            # E0425, …) so clustering splits per code instead of one
            # subtype-less bucket (§1 related gap).
            detail["kind"] = code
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
    scan_root: Path | None = None,
) -> Path | None:
    """Owning manifest for a workspace-level cargo lint, if resolvable.

    ``cargo_common_metadata`` names the package it concerns in the
    message (the envelope ``manifest_path`` is merely the target cargo
    happened to be checking); ``multiple_crate_versions`` concerns the
    whole workspace dependency graph, owned by the root manifest.
    On member scans the root-owned fact attributes to the enclosing
    package manifest instead of being dropped (§8.1): the fact still
    concerns the member's dependency graph and `make_issue` keys on
    the attributed file, so retaining it under the member manifest
    keeps coverage without minting a phantom root item. Unknown
    packages fall back to the root manifest (§8.2), never the
    arbitrary emitting target's manifest.
    """
    if code == "clippy::cargo_common_metadata" and package_index is not None:
        match = _MISSING_PACKAGE_METADATA_RE.search(str(message.get("message") or ""))
        if match:
            normalized = normalize_crate_name(match.group(1))
            manifest_dir = package_index.get(normalized or "")
            if manifest_dir is not None:
                return (manifest_dir / "Cargo.toml").resolve()
            root_manifest = workspace_root / "Cargo.toml"
            if root_manifest.is_file():
                return root_manifest.resolve()
            return None
    if code == "clippy::multiple_crate_versions":
        root_manifest = workspace_root / "Cargo.toml"
        if root_manifest.is_file():
            if (
                scan_root is not None
                and not root_manifest.resolve().is_relative_to(scan_root)
                and scan_root.resolve().is_relative_to(workspace_root)
            ):
                member_manifest = scan_root / "Cargo.toml"
                if member_manifest.is_file():
                    return member_manifest.resolve()
                # Scan is a subdir of a member: nearest enclosing manifest.
                from amussis.languages.rust.support_manifest import find_manifest_dir

                enclosing = find_manifest_dir(scan_root)
                if enclosing is not None:
                    return (enclosing / "Cargo.toml").resolve()
            return root_manifest.resolve()
    if code == "clippy::wildcard_dependencies":
        manifest_path = data.get("manifest_path")
        if isinstance(manifest_path, str) and manifest_path.strip():
            return Path(manifest_path).resolve()
        return None
    return None


def _pick_primary_span(spans: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Span to file on: usable primary preferred (§5.5 merged rule).

    First span with a usable file+line, primary preferred. A primary
    marked but unusable (empty ``file_name``) rescues to the first
    usable span; a diagnostic with no primary marked at all is dropped
    rather than filed in its first secondary's file (§5.4).
    """
    dicts = [s for s in spans if isinstance(s, dict)]
    usable = [
        span
        for span in dicts
        if isinstance(span.get("file_name"), str)
        and bool(str(span.get("file_name") or "").strip())
        and isinstance(span.get("line_start"), int)
    ]
    for span in usable:
        if span.get("is_primary"):
            return span
    if any(span.get("is_primary") for span in dicts):
        return usable[0] if usable else None
    return None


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
    manifest_path = data.get("manifest_path")
    if isinstance(manifest_path, str) and manifest_path.strip():
        manifest = Path(manifest_path).resolve()
    else:
        manifest = (workspace_root / "Cargo.toml").resolve()
        if not manifest.is_file():
            return None
    if not manifest.is_relative_to(scan_root):
        return None
    rendered = str(message.get("rendered") or message.get("message") or "").strip()
    summary = rendered.splitlines()[0].strip() if rendered else "spanless diagnostic"
    if code and code not in summary:
        summary = f"[{code}] {summary}"
    digest = hashlib.sha1(summary.encode("utf-8")).hexdigest()[:10]
    detail: dict[str, Any] = {"line": 1, "spanless": True}
    if code:
        detail["code"] = code
        detail["kind"] = code
    return {
        "file": manifest.relative_to(scan_root).as_posix(),
        "line": 1,
        "message": summary,
        "detail": detail,
        "id": f"{code or 'spanless'}@{digest}",
    }


def _parse_cargo_messages(
    output: str,
    scan_path: Path,
    *,
    allowed_levels: set[str],
    skip_inline_cfg_test_modules: bool = False,
    code_filter: str = "all",
    backlog_clippy: bool = False,
) -> list[dict[str, Any]]:
    """Parse cargo JSON diagnostics partitioned by code namespace (§2).

    ``code_filter``: ``all`` (legacy/unfiltered), ``clippy`` (clippy::*
    only), ``rustc`` (non-clippy/non-rustdoc, warning+error), ``rustdoc``
    (rustdoc::* only). The three phases are disjoint by construction:
    one compiler error mints exactly one item in exactly one detector.
    ``backlog_clippy`` routes by run (D-B): the backlog command forces
    only the pedantic/cargo/restriction groups (`-A clippy::all` first),
    so every `clippy::*` diagnostic it emits belongs to the zero-weight
    detector — pedantic lints keep per-lint clustering there while
    default-warn lints, silenced by `-A clippy::all`, never double-file
    into both detectors. Scored clippy drops no lint by name.
    """
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int, str, str]] = set()
    seen_workspace: set[tuple[str, str]] = set()
    scan_root = scan_path.resolve()
    workspace_root = find_workspace_root(scan_root)
    inline_test_cache: dict[str, tuple[tuple[int, int], ...]] = {}
    test_zone_cache: dict[str, bool] = {}
    package_index: dict[str, Path] | None = None
    spanless_seen: set[str] = set()
    spanless_emitted = False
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
        if not isinstance(message, dict):
            continue
        level = str(message.get("level") or "").lower()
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
        if code_filter == "clippy" and not code.startswith(_CLIPPY_PREFIX):
            continue
        if code_filter == "rustdoc" and not code.startswith(_RUSTDOC_PREFIX):
            continue
        if code_filter == "rustc" and (
            code.startswith(_CLIPPY_PREFIX) or code.startswith(_RUSTDOC_PREFIX)
        ):
            continue
        # Backlog routing is by run, not by lint name (see docstring):
        # the forced command already limited output to the forced groups.
        # Scored clippy likewise drops no lint by name — project config
        # decides, and workspace-fact dedup below still applies there
        # when a project enables cargo-group lints itself.
        span = _pick_primary_span(list(message.get("spans") or []))
        rendered = str(message.get("rendered") or message.get("message") or "").strip()
        if span is None:
            # Spanless diagnostics (§5.3): keep the reason actionable.
            # Only the first error-level spanless diagnostic mints an
            # entry; later ones fold into the phase failure message.
            if level == "error" and not spanless_emitted and rendered:
                pseudo = _spanless_pseudo_entry(
                    message, data, code, scan_root, workspace_root
                )
                if pseudo is not None and pseudo["id"] not in spanless_seen:
                    spanless_seen.add(pseudo["id"])
                    spanless_emitted = True
                    entries.append(pseudo)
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
        if not rendered:
            continue
        if code in _TEST_ZONE_EXEMPT_LINTS:
            is_exempt_zone = test_zone_cache.get(filename)
            if is_exempt_zone is None:
                is_exempt_zone = _is_non_production_zone_file(filename)
                test_zone_cache[filename] = is_exempt_zone
            if is_exempt_zone:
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
            if package_index is None and code == "clippy::cargo_common_metadata":
                package_index = build_workspace_package_index(workspace_root)
            attributed = _workspace_lint_file(
                code, message, data, workspace_root, package_index, scan_root
            )
            workspace_key = (
                code,
                fact_text,
                attributed.as_posix() if attributed is not None else "",
            )
            if workspace_key in seen_workspace:
                continue
            seen_workspace.add(workspace_key)
            fact_slug = _workspace_fact_slug(code, message)
            if attributed is not None:
                if not attributed.is_relative_to(scan_root):
                    continue
                filename = attributed.relative_to(scan_root).as_posix()
                line_no = 1
        raw_col = span.get("column_start")
        structured_message = str(message.get("message") or "").strip()
        diag_key = (
            filename,
            line_no,
            raw_col if isinstance(raw_col, int) else 0,
            code,
            structured_message or rendered,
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
        else:
            # Stable per-diagnostic identity (§1): {code}@{line}:{column}
            # (+ message digest when column absent) so two diagnostics
            # on one line never collapse onto one work item.
            col_value = raw_col if isinstance(raw_col, int) and raw_col > 0 else None
            if col_value is not None:
                entry["id"] = f"{code or 'diagnostic'}@{line_no}:{col_value}"
            else:
                digest = hashlib.sha1(summary.encode("utf-8")).hexdigest()[:8]
                entry["id"] = f"{code or 'diagnostic'}@{line_no}:{digest}"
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
    """Parse cargo-clippy diagnostics (`clippy::*` only, §2 partition).

    Rustc diagnostics ride ``parse_cargo_errors`` instead; rustdoc
    diagnostics ride ``parse_rustdoc_messages``. Forced-group lints
    (pedantic/cargo/restriction, D-B) go to the backlog parser.
    """
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        skip_inline_cfg_test_modules=True,
        code_filter="clippy",
    )


def parse_clippy_backlog_messages(output: str, scan_path: Path) -> list[dict[str, Any]]:
    """Parse the forced-group backlog run (zero-weight detector, D-B).

    Routes by run: the backlog command (`-A clippy::all` + forced groups)
    already limited output to the forced set, so every `clippy::*`
    diagnostic here is kept — pedantic lints like `doc_markdown` survive
    with per-lint `kind` for clustering. Default-warn lints cannot
    double-file because `-A clippy::all` silenced them in this run.
    """
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        skip_inline_cfg_test_modules=True,
        code_filter="clippy",
        backlog_clippy=True,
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
    """Parse rustc diagnostics (warning+error, non-clippy/non-rustdoc).

    Single home for rustc output (§2): errors and warnings alike.
    """
    return _parse_cargo_messages(
        output, scan_path, allowed_levels={"warning", "error"}, code_filter="rustc"
    )


def parse_rustdoc_messages(output: str, scan_path: Path) -> list[dict[str, Any]]:
    """Parse rustdoc diagnostics (`rustdoc::*` only, §2 partition).

    Compiler errors during `cargo doc` mint no items here; they drive
    the phase's tool_failed status via failure attribution instead.
    """
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        code_filter="rustdoc",
    )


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
