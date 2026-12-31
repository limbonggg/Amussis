"""Detector/fixer factory helpers for generic language plugins."""

from __future__ import annotations

import hashlib
import subprocess  # nosec B404
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
    prepare_spawn_command,
)
from amussis.base.process_runner import run_bounded
from amussis.base.exception_sets import CommandError
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorPhase,
    FixerConfig,
    FixResult,
)
from amussis.languages._framework.generic_parts.parsers import PARSERS
from amussis.languages._framework.generic_parts.tool_runner import (
    TOOL_OUTPUT_CAP_REMEDY,
    SubprocessRun,
    ToolParser,
    ToolRunResult,
    is_unresolvable_argv,
    output_truncated_message,
    resolve_command_argv,
    run_tool_result,
)
from amussis.languages._framework.generic_parts.tool_spec import ToolSpec
from amussis.languages._framework.generic_parts.tool_exclusions import (
    drop_excluded_entries,
)
from amussis.engine.contracts.issues import Issue, make_issue


def tool_entry_name(entry: dict[str, Any], smell_id: str) -> str:
    """Stable work-item name for one tool entry.

    An explicit ``id`` wins. Otherwise the fallback is
    ``{smell_id}::{sha1(message)[:8]}``: the message digest is the
    content key, so the identity survives line shifts while two
    different diagnostics stay distinct. KtLint entries carry their
    own ``id`` and never reach the fallback. Entries with no message
    fall back to the bare smell id (the occurrence pass disambiguates
    repeats within one scan).
    """
    explicit = entry.get("id")
    if explicit:
        return str(explicit)
    message = entry.get("message") or entry.get("summary") or ""
    if message:
        digest = hashlib.sha1(str(message).encode("utf-8")).hexdigest()[:8]
        return f"{smell_id}::{digest}"
    return smell_id


def _entry_issue_detail(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Issue detail for one tool entry, carrying the source line.

    Generic parsers emit ``{file, line, message}`` with no detail dict;
    the line must still land in ``detail.line`` (SARIF/display read it,
    and the occurrence pass sorts twins by it). Entry detail wins on
    conflicts except ``line``, which the entry's own line owns.
    """
    raw = entry.get("detail")
    base = raw if isinstance(raw, dict) else {}
    line = entry.get("line")
    if isinstance(line, int) and not isinstance(line, bool):
        return {**base, "line": line}
    return dict(base) or None


def _record_tool_failure_coverage(
    lang: Any,
    *,
    detector: str,
    label: str,
    result: ToolRunResult,
) -> None:
    """Attach reduced-coverage metadata when generic detector tooling fails."""
    if result.status != "error":
        return

    error_kind = result.error_kind or "error"
    summary = f"{label} tooling unavailable ({error_kind})"
    if error_kind == "tool_not_found":
        summary = f"{label} tool not found; detector did not run"
        if result.message:
            summary = f"{summary}: {result.message}"
        remediation = "Install the tool on PATH and rerun scan."
    elif error_kind == "output_truncated":
        summary = f"{summary}: {output_truncated_message()}"
        remediation = TOOL_OUTPUT_CAP_REMEDY
    elif error_kind == TOOL_EXECUTION_REFUSED_KIND and result.message:
        # A consent refusal's remediation is the refusal itself: it names the
        # exact --allow-tool-execution flag(s) that would let the tool run.
        remediation = result.message
    elif error_kind == "unsafe_tool_invocation" and result.message:
        # A refused batch shim's message carries the shim guidance (use a
        # native executable); surface it in both the summary and remedy.
        summary = f"{summary}: {result.message}"
        remediation = result.message
    else:
        remediation = "Install/fix the tool command and rerun scan."
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector=detector,
            status="reduced",
            confidence=0.0,
            summary=summary,
            impact="Detector results may be under-reported for this scan.",
            remediation=remediation,
            tool=label,
            reason=result.error_kind or "tool_error",
        ),
    )


def _resolve_phase_run_path(
    cwd_fn: Callable[[Path, Any], Path] | None, path: Path, lang: Any
) -> Path:
    return cwd_fn(path, lang).resolve() if cwd_fn is not None else path


def _tool_potential(result: ToolRunResult) -> int:
    meta = result.meta if isinstance(result.meta, dict) else {}
    meta_potential = meta.get("potential")
    return meta_potential if isinstance(meta_potential, int) else 0


def _empty_tool_metrics(smell_id: str, potential: int) -> dict[str, int]:
    return {smell_id: potential} if potential > 0 else {}


def _tool_phase_issues(
    entries: list[dict[str, Any]],
    smell_id: str,
    *,
    tier: int,
    confidence: str,
) -> list[Issue]:
    return [
        make_issue(
            smell_id,
            entry["file"],
            tool_entry_name(entry, smell_id),
            tier=tier,
            confidence=str(entry.get("confidence") or confidence),
            summary=str(entry.get("summary") or entry["message"]),
            detail=_entry_issue_detail(entry),
        )
        for entry in entries
    ]


def make_tool_phase(
    label: str,
    cmd: str,
    fmt: str,
    smell_id: str,
    tier: int,
    *,
    confidence: str = "medium",
    cwd_fn: Callable[[Path, Any], Path] | None = None,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
) -> DetectorPhase:
    """Create a DetectorPhase that runs an external tool and parses output.

    *capabilities* is forwarded to :func:`run_tool_result` and recorded
    on the phase (empty tuple = explicitly inert tool; ``None`` = no
    declaration, refused in untrusted mode, unchanged in trusted mode).
    """
    parser = PARSERS[fmt]
    declared: tuple[str, ...] | None = (
        tuple(capabilities)
        if isinstance(capabilities, (list, tuple, set, frozenset))
        else None
    )

    def run(path: Path, lang: Any) -> tuple[list[Issue], dict[str, int]]:
        run_path = _resolve_phase_run_path(cwd_fn, path, lang)
        run_result = run_tool_result(cmd, run_path, parser, capabilities=capabilities)
        if run_result.status == "error":
            _record_tool_failure_coverage(
                lang,
                detector=smell_id,
                label=label,
                result=run_result,
            )
            return [], {}
        entries = drop_excluded_entries(
            list(run_result.entries),
            run_path,
            getattr(lang, "exclusions", ()) or (),
        )
        potential = _tool_potential(run_result)
        if run_result.status == "empty" or not entries:
            return [], _empty_tool_metrics(smell_id, potential)
        issues = _tool_phase_issues(
            entries, smell_id, tier=tier, confidence=confidence
        )
        return issues, {smell_id: potential if potential > 0 else len(entries)}

    return DetectorPhase(
        label, run, detector_ids=(smell_id,), tool_capabilities=declared
    )


def tool_failure_message(cmd: str, result: ToolRunResult) -> str:
    """Explain that a failed tool run is not a clean result."""
    tool = cmd.split()[0] if cmd.split() else cmd
    kind = result.error_kind or "error"
    detail = result.message or "no detail"
    return (
        f"`{tool}` failed ({kind}), so its findings could not be read: {detail}\n"
        f"  Command: {cmd}\n"
        "  This is NOT a clean result. Install or configure the tool, then re-run."
    )

def make_detect_fn(
    cmd: str,
    parser: ToolParser,
    *,
    run_subprocess: SubprocessRun | None = None,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
) -> Callable:
    """Create a detect function that runs a tool with an optional injected runner.

    The returned function does not print: it returns the tool's findings as a
    list of entry dicts, and the caller owns the display (``cmd_detect`` renders
    them through ``display_entries``; fixers re-run it to compare before/after).

    A failed tool run is refused rather than reported as "no findings" -- but
    only on the ``cmd_detect`` call path (an argparse namespace, where the user
    asked for a report). Fixers call it with a ``Path`` and keep the tolerant
    behaviour they need to decide whether a fix worked.
    """

    def detect(path: Path | Any, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        from_command = not isinstance(path, Path)
        scan_path = _coerce_detect_path(path)
        result = run_tool_result(
            cmd, scan_path, parser,
            run_subprocess=run_subprocess, capabilities=capabilities,
        )
        if from_command and result.status == "error":
            raise CommandError(tool_failure_message(cmd, result))
        return list(result.entries)

    return detect


def _coerce_detect_path(path_or_args: Path | Any) -> Path:
    """Accept both generic detector Path calls and cmd_detect Namespace calls."""
    if isinstance(path_or_args, Path):
        return path_or_args
    raw_path = getattr(path_or_args, "path", path_or_args)
    return Path(raw_path)


def make_generic_fixer(
    tool: ToolSpec,
    *,
    run_subprocess: SubprocessRun | None = None,
) -> FixerConfig:
    """Create a FixerConfig from a tool spec with an optional injected runner."""
    smell_id = tool["id"]
    fix_cmd = tool["fix_cmd"]
    if fix_cmd is None:
        raise ValueError("make_generic_fixer requires tool['fix_cmd'] to be provided")
    parser = PARSERS[tool["fmt"]]
    # Hand-built specs in older tests may omit the key entirely; ``.get``
    # keeps trusted behaviour unchanged for them while untrusted mode
    # refuses the missing declaration at the gate.
    capabilities = tool.get("capabilities")
    detect = make_detect_fn(
        tool["cmd"],
        parser,
        run_subprocess=run_subprocess,
        capabilities=capabilities,
    )

    def fix(
        entries: list[dict[str, Any]],
        *,
        dry_run: bool = False,
        path: Path | None = None,
    ) -> FixResult:
        before = Counter(e["file"] for e in entries)
        if dry_run:
            return FixResult(
                entries=[
                    {"file": file, "fixed_count": count, "summary": _issue_count_label(count)}
                    for file, count in before.items()
                ]
            )
        if not path:
            raise ValueError("generic fixers need the scan path to run their tool")
        # The fix command is invoked directly below (not via
        # run_tool_result), so it needs its own gate immediately before
        # the spawn — including when the runner is an injected fake.
        if tool_execution_refusal(capabilities) is not None:
            return FixResult(
                entries=[], skip_reasons={"tool_execution_refused": len(entries)}
            )
        runner = run_subprocess or run_bounded
        fix_argv = resolve_command_argv(fix_cmd, scan_root=path)
        if is_unresolvable_argv(fix_argv):
            return FixResult(entries=[], skip_reasons={"tool_unavailable": len(entries)})
        try:
            runner(
                prepare_spawn_command(fix_argv),
                shell=False,
                cwd=str(path),
                capture_output=True,
                text=True,
                timeout=120,
                env=build_child_env(),
            )
        except (
            FileNotFoundError,
            subprocess.TimeoutExpired,
            UnsafeToolInvocationError,
        ):
            return FixResult(entries=[], skip_reasons={"tool_unavailable": len(entries)})
        recheck = run_tool_result(
            tool["cmd"], path, parser,
            run_subprocess=run_subprocess, capabilities=capabilities,
        )
        if recheck.status == "error":
            return FixResult(entries=[], skip_reasons={"recheck_failed": len(entries)})
        after = Counter(e["file"] for e in recheck.entries)
        rules_left = Counter(
            (e["file"], _rule_of(_issue_name(e, smell_id))) for e in recheck.entries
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
                        "resolved": _resolved_names(entries, file, rules_left, smell_id),
                    }
                )
        return FixResult(entries=results)

    return FixerConfig(
        label=f"Fix {tool['label']} issues",
        detect=detect,
        fix=fix,
        detector=smell_id,
        verb="Fixed",
        dry_verb="Would fix",
    )


def _issue_name(entry: dict[str, Any], smell_id: str) -> str:
    """The name part of the issue id, as make_tool_phase builds it."""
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
    """Names of the file's issues the fix certainly removed.

    Issue names are position-free (message-digest keyed), so a violation
    that survives a formatter keeps its name. Only a rule that no
    longer fires anywhere in the file proves its issues are gone;
    issues of a rule that still fires stay open for the next scan.
    """
    names = []
    for entry in entries:
        if entry["file"] != file:
            continue
        name = _issue_name(entry, smell_id)
        if rules_left[(file, _rule_of(name))] == 0:
            names.append(name)
    return names


def _issue_count_label(count: int) -> str:
    return f"{count} issue" if count == 1 else f"{count} issues"


__all__ = [
    "make_detect_fn",
    "make_generic_fixer",
    "make_tool_phase",
    "tool_entry_name",
    "tool_failure_message",
]
