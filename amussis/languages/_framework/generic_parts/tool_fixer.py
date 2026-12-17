"""Fail-closed fixer factory for generic external tools."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.languages._framework.base.types import FixerConfig, FixResult
from amussis.languages._framework.generic_parts.parsers import PARSERS
from amussis.languages._framework.generic_parts.tool_argv import (
    run_tool_command_argv,
)
from amussis.languages._framework.generic_parts.tool_detect import (
    make_detect_fn,
    run_tool_for_path,
)
from amussis.languages._framework.generic_parts.tool_files import (
    discovered_target_files,
    scoped_fix_entries,
)
from amussis.languages._framework.generic_parts.tool_identity import tool_entry_name
from amussis.languages._framework.generic_parts.tool_runner import SubprocessRun
from amussis.languages._framework.generic_parts.tool_spec import ToolSpec

_SKIP_SCOPE_UNDECLARED = "fix_scope_undeclared"
_SKIP_DRY_RUN = "dry_run_unverified"
_SKIP_UNSAFE_SCOPE = "fix_scope_unsupported"


def _ignore_fix_output(_output: str, _scan_path: Path) -> list[dict]:
    return []


def _fix_failure_reason(result) -> str:
    if result.error_kind == "tool_not_found":
        return "tool_unavailable"
    if result.error_kind == "tool_execution_refused":
        return "tool_execution_refused"
    if result.error_kind in {"unsafe_tool_invocation", "tool_configuration"}:
        return _SKIP_UNSAFE_SCOPE
    return "fix_failed"


def _issue_name(entry: dict[str, Any], smell_id: str) -> str:
    return tool_entry_name(entry, smell_id)


def _rule_of(name: str) -> str:
    """An issue name without its trailing identity parts.

    Strips the message-digest segment `tool_entry_name` appends
    (`rule::da39a3ee`) as well as any trailing numeric segments, so a
    surviving violation still maps to the same rule after a formatter
    moves it (§1 identity format).
    """
    parts = name.split("::")
    if (
        len(parts) > 1
        and len(parts[-1]) == 8
        and all(c in "0123456789abcdef" for c in parts[-1])
    ):
        parts.pop()
    while len(parts) > 1 and parts[-1].isdigit():
        parts.pop()
    return "::".join(parts)


def _resolved_names(
    entries: list[dict[str, Any]],
    file: str,
    rules_left: Counter,
    smell_id: str,
) -> list[str]:
    """Names of the file's issues the fix certainly removed."""
    names = []
    for entry in entries:
        if entry["file"] != file:
            continue
        name = _issue_name(entry, smell_id)
        if rules_left[(file, _rule_of(name))] == 0:
            names.append(name)
    return names


def _scope_skip_reasons(skipped: int) -> dict[str, int]:
    return {"out_of_scope": skipped} if skipped else {}


def make_generic_fixer(
    tool: ToolSpec,
    *,
    run_subprocess: SubprocessRun | None = None,
    file_finder: Callable[[Path], list[str]] | None = None,
) -> FixerConfig:
    """Create a FixerConfig from a tool spec with an optional injected runner.

    A spec must explicitly declare ``fix_target_files: True`` for its
    ``fix_cmd`` to be trusted with selected files. Without that declaration
    the fixer fails closed and fixes nothing: running a whole-tree fix command
    from a scoped issue list can edit files the caller never selected. Dry-run
    also makes no claim: a fixer that did not execute cannot know what changed.
    """
    smell_id = tool["id"]
    fix_cmd = tool["fix_cmd"]
    if fix_cmd is None:
        raise ValueError("make_generic_fixer requires tool['fix_cmd'] to be provided")
    parser = PARSERS[tool["fmt"]]
    capabilities = tool.get("capabilities")
    target_files = bool(tool.get("target_files", False))
    fix_target_files = bool(tool.get("fix_target_files", False))
    accepted_exit_codes = tool.get("accepted_exit_codes") or ()
    detect = make_detect_fn(
        tool["cmd"],
        parser,
        run_subprocess=run_subprocess,
        capabilities=capabilities,
        file_finder=file_finder,
        target_files=target_files,
        accepted_exit_codes=accepted_exit_codes,
    )

    def fix(
        entries: list[dict[str, Any]],
        *,
        dry_run: bool = False,
        path: Path | None = None,
    ) -> FixResult:
        total = len(entries)
        if dry_run:
            return FixResult(
                entries=[],
                skip_reasons={_SKIP_DRY_RUN: total} if total else {},
            )
        if not path:
            raise ValueError("generic fixers need the scan path to run their tool")
        # The fix command is spawned below (not via run_tool_result), so
        # it needs its own gate immediately before the spawn — including
        # when the runner is an injected fake.
        if tool_execution_refusal(capabilities) is not None:
            return FixResult(
                entries=[],
                skip_reasons={"tool_execution_refused": total} if total else {},
            )
        if not fix_target_files:
            return FixResult(
                entries=[],
                skip_reasons={_SKIP_SCOPE_UNDECLARED: total} if total else {},
            )
        assert path is not None
        targets, scoped_entries, skipped = scoped_fix_entries(entries, path)
        skip_reasons = _scope_skip_reasons(skipped)
        if not targets:
            return FixResult(entries=[], skip_reasons=skip_reasons)
        fix_result = run_tool_command_argv(
            fix_cmd,
            targets,
            path,
            _ignore_fix_output,
            capabilities=capabilities,
            accepted_exit_codes=accepted_exit_codes,
            run_subprocess=run_subprocess,
        )
        if fix_result.status == "error":
            reason = _fix_failure_reason(fix_result)
            skip_reasons[reason] = skip_reasons.get(reason, 0) + len(scoped_entries)
            return FixResult(entries=[], skip_reasons=skip_reasons)
        if (
            target_files
            and callable(file_finder)
            and not discovered_target_files(file_finder, path)
        ):
            skip_reasons["recheck_failed"] = (
                skip_reasons.get("recheck_failed", 0) + len(scoped_entries)
            )
            return FixResult(entries=[], skip_reasons=skip_reasons)
        recheck = run_tool_for_path(
            tool["cmd"],
            path,
            parser,
            file_finder=file_finder,
            target_files=target_files,
            run_subprocess=run_subprocess,
            capabilities=capabilities,
            accepted_exit_codes=accepted_exit_codes,
        )
        if recheck.status == "error":
            skip_reasons["recheck_failed"] = (
                skip_reasons.get("recheck_failed", 0) + len(scoped_entries)
            )
            return FixResult(entries=[], skip_reasons=skip_reasons)
        before = Counter(e["file"] for e in scoped_entries)
        after = Counter(e["file"] for e in recheck.entries)
        rules_left = Counter(
            (e["file"], _rule_of(_issue_name(e, smell_id)))
            for e in recheck.entries
        )
        results = []
        for file, count in before.items():
            fixed_count = count - after[file]
            if fixed_count > 0:
                results.append(
                    {
                        "file": file,
                        "fixed": True,
                        "fixed_count": fixed_count,
                        "summary": f"{fixed_count} fixed",
                        "resolved": _resolved_names(
                            scoped_entries, file, rules_left, smell_id
                        ),
                    }
                )
        return FixResult(entries=results, skip_reasons=skip_reasons)

    return FixerConfig(
        label=f"Fix {tool['label']} issues",
        detect=detect,
        fix=fix,
        detector=smell_id,
        verb="Fixed",
        dry_verb="Would fix",
    )
__all__ = ["make_generic_fixer"]
