"""Ktlint formatting restricted to eligible files with selected findings."""

from __future__ import annotations

import subprocess  # nosec B404
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_scan_file, safe_write_text
from amussis.base.exec_resolution import (
    build_child_env,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.process_runner import run_bounded
from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.languages._framework.base.types import FixerConfig, FixResult
from amussis.languages._framework.generic_parts.parsers import (
    ToolParserError,
    parse_ktlint,
)
from amussis.languages._framework.generic_parts.tool_factories import (
    tool_failure_message,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    SubprocessRun,
    run_tool_result,
)

KTLINT_COMMAND = "ktlint --reporter=json --log-level=none"

# Matches the generic kotlin descriptor in ``kotlin/__init__.py``: ktlint is
# a fixed binary outside the tree, but it interprets the project's
# .editorconfig chain while linting/formatting.
KTLINT_CAPABILITIES = ("reads_project_config",)


def _run_ktlint_pass(
    ktlint_path: str,
    filepath: Path,
    root: Path,
    argv_tail: list[str],
    payload: str,
    *,
    run_subprocess: SubprocessRun | None,
) -> subprocess.CompletedProcess[str]:
    common = [ktlint_path, "--stdin", "--stdin-path", str(filepath), "--log-level=none"]
    if run_subprocess is not None:
        # Explicit fake: today's exact call shape and kwargs.
        return run_subprocess(
            prepare_spawn_command([*common, *argv_tail]),
            input=payload,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=120,
            env=build_child_env(),
        )
    # Default: bounded runner (stdin fed under the input cap,
    # per-stream output caps, timeout tree-kill, scrubbed env).
    return run_bounded(
        [*common, *argv_tail],
        input=payload,
        timeout=120,
        cwd=str(root),
    )


def _formatting_output_valid(formatted: subprocess.CompletedProcess[str]) -> bool:
    return (
        not getattr(formatted, "truncated", False)
        and formatted.returncode in (0, 1)
        and bool(formatted.stdout)
    )


def _run_ktlint_passes(
    ktlint_path: str,
    filepath: Path,
    root: Path,
    source: str,
    run_subprocess: SubprocessRun | None,
) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]] | None:
    try:
        formatted = _run_ktlint_pass(
            ktlint_path,
            filepath,
            root,
            ["--format"],
            source,
            run_subprocess=run_subprocess,
        )
        # Truncated formatting output is not the formatted source:
        # refuse it instead of writing a prefix as if complete.
        if not _formatting_output_valid(formatted):
            return None
        checked = _run_ktlint_pass(
            ktlint_path,
            filepath,
            root,
            ["--reporter=json"],
            formatted.stdout,
            run_subprocess=run_subprocess,
        )
        # A truncated JSON report must never parse as "clean".
        if getattr(checked, "truncated", False):
            return None
    except (OSError, ValueError, subprocess.SubprocessError):
        # Oversized stdin, spawn IO errors, and timeouts all surface as
        # the fixer's existing tool_failed skip, never a clean verdict.
        return None
    return formatted, checked


def _ktlint_report_ok(
    checked: subprocess.CompletedProcess[str], remaining: list[dict]
) -> bool:
    if checked.returncode not in (0, 1):
        return False
    if checked.returncode == 1 and not remaining:
        return False
    return all(entry["detail"]["rule"] for entry in remaining)


def _format_source(
    filepath: Path,
    source: str,
    root: Path,
    *,
    run_subprocess: SubprocessRun | None = None,
) -> tuple[str, bool] | None:
    """Use stdin so file names are never interpreted as formatting globs.

    Both ktlint passes go through one injectable runner, matching
    :func:`run_tool_result`; tests can exercise the two-pass flow without a
    ktlint install.
    """
    ktlint_path = resolve_tool_path("ktlint", root)
    if not ktlint_path:
        return None
    # Both stdin passes below invoke ktlint directly, so the consent
    # gate sits here, immediately before the first spawn — fake runners
    # included. W4 consent/refusal behavior is unchanged.
    if tool_execution_refusal(KTLINT_CAPABILITIES) is not None:
        return None
    passes = _run_ktlint_passes(
        ktlint_path, filepath, root, source, run_subprocess
    )
    if passes is None:
        return None
    formatted, checked = passes
    report = checked.stdout if checked.stdout.strip() else checked.stderr
    remaining = parse_ktlint(report, root)
    if not _ktlint_report_ok(checked, remaining):
        return None
    return formatted.stdout, not remaining


def _group_eligible_entries(
    entries: list[dict], eligible: set[Path]
) -> tuple[dict[Path, list[dict]], Counter[str]]:
    grouped: dict[Path, list[dict]] = {}
    skipped: Counter[str] = Counter()
    for entry in entries:
        filepath = resolve_scan_file(entry["file"])
        if filepath not in eligible:
            skipped["excluded_file"] += 1
            continue
        grouped.setdefault(filepath, []).append(entry)
    return grouped, skipped


def _consent_refusal_result(
    grouped: dict[Path, list[dict]], skipped: Counter[str]
) -> FixResult | None:
    # Consent gate once for the whole fix: a refusal is its own
    # skip bucket naming the remedy, not a misleading tool failure.
    # (_format_source re-checks as defence in depth.)
    if tool_execution_refusal(KTLINT_CAPABILITIES) is None:
        return None
    refused_total = sum(len(items) for items in grouped.values())
    if refused_total:
        skipped["tool_execution_refused"] = refused_total
    return FixResult(entries=[], skip_reasons=dict(skipped))


def _fix_result_entry(
    filepath: Path, file_entries: list[dict], *, clean: bool
) -> dict[str, object]:
    result: dict[str, object] = {
        "file": str(filepath),
        "summary": "Formatted with ktlint",
    }
    if clean:
        result["removed"] = [
            entry.get("id", f"ktlint_violation::{entry['line']}")
            for entry in file_entries
        ]
    else:
        result["summary"] = f"{result['summary']}; remaining violations require a rescan"
    return result


def _format_grouped_file(
    filepath: Path,
    file_entries: list[dict],
    root: Path,
    *,
    dry_run: bool,
    skipped: Counter[str],
    run_subprocess: SubprocessRun | None,
) -> dict[str, object] | None:
    try:
        with filepath.open(encoding="utf-8", newline="") as handle:
            source = handle.read()
        formatted = _format_source(
            filepath, source, root, run_subprocess=run_subprocess
        )
        if formatted is None:
            skipped["tool_failed"] += len(file_entries)
            return None
        updated, clean = formatted
        if updated == source:
            skipped["no_change"] += len(file_entries)
            return None
        if not dry_run and filepath.read_bytes().decode("utf-8") != source:
            skipped["file_changed"] += len(file_entries)
            return None
        if not dry_run:
            safe_write_text(filepath, updated)
    except (OSError, UnicodeError, subprocess.TimeoutExpired, ToolParserError):
        skipped["tool_failed"] += len(file_entries)
        return None
    return _fix_result_entry(filepath, file_entries, clean=clean)


def make_ktlint_fixer(
    file_finder: Callable[[Path], list[str]],
    *,
    run_subprocess: SubprocessRun | None = None,
) -> FixerConfig:
    """Build a Kotlin-only fixer; generic tool behavior remains unchanged.

    ``run_subprocess`` matches :func:`make_generic_fixer`: one injected runner
    is threaded through every tool invocation (detection and both formatting
    passes), so tests exercise the full fixer without patching subprocess.
    """
    def eligible_files(path: Path) -> set[Path]:
        root = get_project_root()
        candidates = (root / filename for filename in file_finder(path))
        return {
            candidate.resolve() for candidate in candidates
            if not candidate.is_symlink() and candidate.resolve().is_relative_to(root)
        }

    def detect(path: Path) -> list[dict]:
        from_command = not isinstance(path, Path)
        scan_path = Path(getattr(path, "path", path))
        if from_command:
            root = get_project_root()
            if not scan_path.resolve().is_relative_to(root):
                raise UsageError(
                    f"`detect ktlint_violation --path {scan_path}` is outside the "
                    f"project root ({root}), so kotlin detection cannot report "
                    "on it: every violation would be filtered out and the run "
                    "would look clean.\n"
                    "  Run from the project root, or pass a path inside it."
                )
        eligible = eligible_files(scan_path)
        result = run_tool_result(
            KTLINT_COMMAND, scan_path, parse_ktlint,
            run_subprocess=run_subprocess, capabilities=KTLINT_CAPABILITIES,
        )
        if from_command and result.status == "error":
            raise CommandError(tool_failure_message(KTLINT_COMMAND, result))
        entries = []
        for entry in result.entries:
            filepath = resolve_scan_file(entry["file"], scan_root=scan_path)
            if filepath in eligible:
                entries.append({**entry, "file": str(filepath)})
        return entries

    def fix(
        entries: list[dict], *, dry_run: bool = False, path: Path | None = None
    ) -> FixResult:
        root = get_project_root()
        eligible = eligible_files(root)
        grouped, skipped = _group_eligible_entries(entries, eligible)
        refused = _consent_refusal_result(grouped, skipped)
        if refused is not None:
            return refused
        results = []
        for filepath, file_entries in grouped.items():
            result = _format_grouped_file(
                filepath,
                file_entries,
                root,
                dry_run=dry_run,
                skipped=skipped,
                run_subprocess=run_subprocess,
            )
            if result is not None:
                results.append(result)
        return FixResult(entries=results, skip_reasons=dict(skipped))

    return FixerConfig(
        label="ktlint issues", detect=detect, fix=fix, detector="ktlint_violation",
    )
