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
    runner = run_subprocess or subprocess.run
    common = [ktlint_path, "--stdin", "--stdin-path", str(filepath), "--log-level=none"]
    options = {
        "cwd": str(root),
        "capture_output": True,
        "text": True,
        "timeout": 120,
        "env": build_child_env(),
    }
    formatted = runner(
        prepare_spawn_command([*common, "--format"]),
        input=source,
        **options,
    )
    if formatted.returncode not in (0, 1) or not formatted.stdout:
        return None
    checked = runner(
        prepare_spawn_command([*common, "--reporter=json"]),
        input=formatted.stdout,
        **options,
    )
    report = checked.stdout if checked.stdout.strip() else checked.stderr
    remaining = parse_ktlint(report, root)
    if (
        checked.returncode not in (0, 1)
        or (checked.returncode == 1 and not remaining)
        or any(not entry["detail"]["rule"] for entry in remaining)
    ):
        return None
    return formatted.stdout, not remaining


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
            KTLINT_COMMAND, scan_path, parse_ktlint, run_subprocess=run_subprocess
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
        grouped: dict[Path, list[dict]] = {}
        skipped: Counter[str] = Counter()
        for entry in entries:
            filepath = resolve_scan_file(entry["file"])
            if filepath not in eligible:
                skipped["excluded_file"] += 1
                continue
            grouped.setdefault(filepath, []).append(entry)

        results = []
        for filepath, file_entries in grouped.items():
            try:
                with filepath.open(encoding="utf-8", newline="") as handle:
                    source = handle.read()
                formatted = _format_source(
                    filepath, source, root, run_subprocess=run_subprocess
                )
                if formatted is None:
                    skipped["tool_failed"] += len(file_entries)
                    continue
                updated, clean = formatted
                if updated == source:
                    skipped["no_change"] += len(file_entries)
                    continue
                if not dry_run:
                    if filepath.read_bytes().decode("utf-8") != source:
                        skipped["file_changed"] += len(file_entries)
                        continue
                    safe_write_text(filepath, updated)
            except (OSError, UnicodeError, subprocess.TimeoutExpired, ToolParserError):
                skipped["tool_failed"] += len(file_entries)
                continue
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
            results.append(result)
        return FixResult(entries=results, skip_reasons=dict(skipped))

    return FixerConfig(
        label="ktlint issues", detect=detect, fix=fix, detector="ktlint_violation",
    )
