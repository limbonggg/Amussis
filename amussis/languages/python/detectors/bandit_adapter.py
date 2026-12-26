"""Bandit adapter — Python security detection via the bandit static analyser.

Runs ``bandit --ini <owned stub> -r -f json --quiet <path>`` as a subprocess and
converts its JSON output into the security entry dicts expected by
``phase_security``. The stub switches off bandit's project-file discovery, so a
repository-shipped ``.bandit`` cannot skip tests, filter findings, redirect
targets, or break the run with two such files.

Bandit covers AST-level security checks (shell injection, unsafe deserialization,
SQL injection, etc.) more reliably than custom regex/AST patterns. When bandit is
installed, it is used as the lang-specific security detector; otherwise
Python-specific security checks will be skipped.

Bandit severity → amussis tier/confidence mapping:
  HIGH   → tier=4, confidence="high"
  MEDIUM → tier=3, confidence="medium"
  LOW    → tier=3, confidence="low"

The ``check_id`` in the entry detail is the bandit test ID (e.g., "B602") so
issues are stable across reruns and can be wontfix-tracked by ID.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess  # nosec B404
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel
from amussis.base.discovery.paths import get_project_root
from amussis.base.process_runner import LARGE_MAX_OUTPUT_BYTES, UnsafeToolInvocationError, run_bounded
from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND, tool_execution_refusal
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages.python.detectors.bandit_identity import identity_content
from amussis.languages.python.detectors.bandit_noqa import NoqaIndex
from amussis.languages.python.detectors.bandit_run_helpers import (
    BanditRunState,
    build_bandit_command,
    collect_bandit_entries,
    discard_owned_ini,
    empty_output_status,
    output_was_truncated,
    pack_target_batches,
    parse_bandit_report,
    resolve_bandit_status,
)

logger = logging.getLogger(__name__)

_SEVERITY_TO_TIER = {"HIGH": 4, "MEDIUM": 3, "LOW": 3}
_SEVERITY_TO_CONFIDENCE = {"HIGH": "high", "MEDIUM": "medium", "LOW": "low"}
_TARGET_BYTES_PER_BATCH = 32768

_CROSS_LANG_OVERLAP = frozenset({"B105", "B106", "B107", "B501", "B502", "B503", "B504", "B505"})
_MISSING_BANDIT_RE = re.compile(
    r"(?:No module named ['\"]?bandit['\"]?(?:\W|$)"
    r"|Error while finding module specification for ['\"]?bandit['\"]?(?:\W|$))",
    re.IGNORECASE,
)


def _missing_bandit_module(stderr: object) -> bool:
    """Whether the ``-m bandit`` child reported that bandit is not importable."""
    return isinstance(stderr, str) and _MISSING_BANDIT_RE.search(stderr) is not None

_BANDIT_IMPACT_TEXT = (
    "Python-specific security checks were skipped; this can miss shell injection, "
    "unsafe deserialization, and risky SQL/subprocess patterns."
)

# Config-isolated for consent (owned --ini stub reads no project config),
# but the -P module launcher can resolve project-venv-installed code.
BANDIT_CAPABILITIES = ("executes_project_tool",)


@dataclass(frozen=True)
class BanditRunStatus:
    """Typed execution status for a Bandit adapter invocation."""

    state: BanditRunState
    detail: str = ""
    tool: str = "bandit"
    partial: bool = False

    def coverage(self) -> DetectorCoverageStatus | None:
        """Convert non-success statuses into detector coverage metadata."""
        if self.state == "ok":
            return None

        detail = f" ({self.detail})" if self.detail else ""

        def record(confidence, summary, remediation, reason, impact=_BANDIT_IMPACT_TEXT):
            return DetectorCoverageStatus(
                detector="security", status="reduced", confidence=confidence,
                summary=summary, impact=impact, remediation=remediation,
                tool=self.tool, reason=reason,
            )

        # Refused precedes partial: a batch-refused run keeps prior entries
        # (partial=True) but its coverage still names consent, not execution.
        if self.state == "refused":
            return record(
                0.0,
                "bandit was refused under --untrusted-project consent — "
                "Python-specific security checks were not run and no "
                "Python inputs were measured.",
                self.detail
                or "Rerun with --allow-tool-execution executes_project_tool "
                "to allow bandit in --untrusted-project mode.",
                TOOL_EXECUTION_REFUSED_KIND,
            )
        if self.state == "missing_tool":
            return record(
                0.6, "bandit is not installed — Python-specific security checks were skipped.",
                "Install Bandit: pip install bandit", "missing_dependency",
            )
        if self.partial:
            return record(
                0.8, f"bandit produced partial results{detail} — some Python files were not scanned.",
                "Rerun scan or run `bandit -r -f json --quiet <path>` manually.", "execution_error",
                impact="Some Python files were not scanned; shell injection, unsafe "
                "deserialization, and risky SQL/subprocess patterns in those files can be missed.",
            )
        if self.state == "timeout":
            return record(
                0.75, "bandit timed out — Python-specific security checks were skipped this scan.",
                "Rerun scan or run `bandit -r -f json --quiet <path>` manually.", "timeout",
            )
        if self.state == "parse_error":
            return record(
                0.75, f"bandit output could not be parsed — Python-specific security checks were skipped this scan{detail}.",
                "Update/reinstall Bandit and rerun scan.", "parse_error",
            )
        return record(
            0.75, "bandit failed to execute — Python-specific security checks were skipped this scan.",
            "Verify Bandit is runnable and rerun scan.", "execution_error",
        )


@dataclass(frozen=True)
class BanditScanResult:
    """Bandit issues plus typed execution status."""

    entries: list[dict]
    files_scanned: int
    status: BanditRunStatus


def _to_security_entry(
    result: dict,
    zone_map: FileZoneMap | None,
    noqa_index: NoqaIndex | None = None,
) -> dict | None:
    """Convert a single bandit result dict to a security entry, or None to skip."""
    filepath = str(result.get("filename", "") or "")
    if not filepath:
        return None

    rel_path = rel(filepath)

    if zone_map is not None:
        zone = zone_map.get(rel_path)
        if zone in (Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR):
            return None

    test_id = result.get("test_id", "")
    if test_id in _CROSS_LANG_OVERLAP:
        return None

    line = result.get("line_number", 0)
    if noqa_index is None:
        noqa_index = NoqaIndex()
    if noqa_index.suppressed(filepath, line, test_id):
        return None

    raw_severity = result.get("issue_severity", "MEDIUM").upper()
    raw_confidence = result.get("issue_confidence", "MEDIUM").upper()

    if raw_confidence == "LOW" and raw_severity in ("LOW", "MEDIUM"):
        return None

    tier, confidence = _SEVERITY_TO_TIER.get(raw_severity, 3), _SEVERITY_TO_CONFIDENCE.get(raw_severity, "medium")
    summary, test_name = result.get("issue_text", ""), result.get("test_name", test_id)
    # Select the finding's line from the untruncated block first: truncating
    # the numbered block up front can cut the line out of the window, and the
    # fallback digest then depends on the surrounding position again.
    content = identity_content(str(result.get("code", "")), line)[:200]
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    column = result.get("col_offset", 0)
    if not isinstance(column, int) or isinstance(column, bool):
        column = 0
    return {
        "file": rel_path,
        "name": f"security::{test_id}::{digest}",
        "tier": tier,
        "confidence": confidence,
        "summary": f"[{test_id}] {summary}",
        "detail": {
            "kind": test_id,
            "severity": raw_severity.lower(),
            "line": line,
            "col": column,
            "content": content,
            "remediation": result.get("more_info", ""),
            "test_name": test_name,
            "source": "bandit",
        },
    }


def _exclude_argument(exclude_dirs: list[str]) -> list[str]:
    """Render exclude paths so bandit matches whole path components.

    Bandit glob-ifies an exclude only when the path is an existing directory;
    otherwise it falls back to a bare ``x in path`` substring test. Without a
    trailing separator ``<root>/build`` would therefore also drop
    ``<root>/build_tools/mod.py`` — and silently, since the dropped target
    never appears in bandit's ``metrics``.

    Files and globs are left alone: appending a separator to an explicitly
    excluded file (``<root>/src/gen.py``) stops it matching that file, and
    ``.venv*`` + separator no longer fnmatches.
    """
    rendered: list[str] = []
    for path in exclude_dirs:
        if not path or path.endswith(os.sep) or "*" in path or os.path.isfile(path):
            rendered.append(path)
        else:
            rendered.append(path + os.sep)
    return rendered


_OWNED_INI_CONTENT = "[bandit]\n"


def _owned_bandit_ini() -> Path:
    """Create the ini that switches off bandit's project-file discovery.

    Without ``--ini`` bandit walks every scan *directory* for files named
    ``.bandit`` and applies whatever it finds: ``skips`` drops test ids,
    ``tests`` is an include list (everything else silently unreported),
    ``exclude``/``targets`` change reach, ``level``/``confidence`` filter the
    findings, ``aggregate``/``profile`` change the output shape -- and a tree
    holding more than one makes bandit exit 2 before scanning anything. All of
    it is repository-authored, so it is the bandit half of the same defect the
    ``--isolated`` ruff flags close. ``--ini`` is bandit's documented switch for
    turning the discovery off; the stub lives outside the scanned tree (and is
    not named ``.bandit`` even if the temp directory sits inside it) and is
    removed after the run. A truly empty file would also work but makes bandit
    log a "missing [bandit] section" warning, so the section header is kept.
    """
    fd, name = tempfile.mkstemp(prefix="amussis-bandit-", suffix=".ini")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(_OWNED_INI_CONTENT)
    except OSError:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise
    return Path(name)


def _execute_bandit(
    cmd: list[str], timeout: int, owned_ini: Path
) -> tuple[Any, BanditScanResult | None]:
    """Run the bandit command and discard the owned ini afterwards."""
    try:
        try:
            result = run_bounded(
                cmd,
                capture_output=True,
                text=True,
                cwd=get_project_root(),
                timeout=timeout,
                max_output_bytes=LARGE_MAX_OUTPUT_BYTES,
                scan_root=get_project_root(),
            )
        finally:
            discard_owned_ini(owned_ini)
    except FileNotFoundError:
        logger.debug("bandit: not installed — Python-specific security checks will be skipped")
        return None, BanditScanResult([], 0, BanditRunStatus(state="missing_tool"))
    except subprocess.TimeoutExpired:
        logger.debug("bandit: timed out after %ds", timeout)
        return None, BanditScanResult([], 0, BanditRunStatus(state="timeout", detail=f"timeout={timeout}s"))
    except (OSError, UnsafeToolInvocationError) as exc:
        logger.debug("bandit: execution error: %s", exc)
        return None, BanditScanResult([], 0, BanditRunStatus(state="error", detail=str(exc)))
    return result, None


def _run_bandit(
    targets: list[Path],
    zone_map: FileZoneMap | None,
    timeout: int = 120,
    exclude_dirs: list[str] | None = None,
    skip_tests: list[str] | None = None,
    require_target_metrics: bool = False,
    recursive: bool = False,
    noqa_index: NoqaIndex | None = None,
) -> BanditScanResult:
    """Run Bandit for one non-empty set of explicit targets."""
    try:
        owned_ini = _owned_bandit_ini()
    except OSError as exc:
        logger.warning(
            "bandit: could not create the owned ini (%s); refusing to run with "
            "repository-controlled configuration",
            exc,
        )
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(
                state="error",
                detail=f"amussis could not create its bandit ini: {exc}",
            ),
        )

    cmd = build_bandit_command(
        targets,
        owned_ini,
        exclude_dirs=exclude_dirs,
        skip_tests=skip_tests,
        recursive=recursive,
        render_exclude=_exclude_argument,
    )
    if (refusal := tool_execution_refusal(BANDIT_CAPABILITIES)) is not None:
        discard_owned_ini(owned_ini)
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="refused", detail=refusal),
        )

    result, failed = _execute_bandit(cmd, timeout, owned_ini)
    if failed is not None:
        return failed
    if output_was_truncated(result):
        truncated = "bandit output exceeded the capture cap and was truncated; its findings are incomplete"
        return BanditScanResult(
            [], 0, BanditRunStatus(state="parse_error", detail=truncated)
        )
    if _missing_bandit_module(getattr(result, "stderr", None)):
        logger.debug("bandit: not installed — Python-specific security checks will be skipped")
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="missing_tool"),
        )

    returncode = getattr(result, "returncode", 0)
    fatal_returncode = isinstance(returncode, int) and returncode > 1
    stdout = result.stdout.strip()
    if not stdout:
        state, detail = empty_output_status(
            returncode=returncode,
            fatal_returncode=fatal_returncode,
            require_target_metrics=require_target_metrics,
            target_count=len(targets),
        )
        return BanditScanResult([], 0, BanditRunStatus(state=state, detail=detail))

    report, parse_error = parse_bandit_report(stdout)
    if report is None:
        logger.debug("bandit: JSON parse error: %s", parse_error)
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="parse_error", detail=parse_error),
        )

    if noqa_index is None:
        noqa_index = NoqaIndex()
    entries = collect_bandit_entries(
        report.results, zone_map, noqa_index, _to_security_entry
    )
    state, detail, partial = resolve_bandit_status(
        returncode=returncode,
        fatal_returncode=fatal_returncode,
        errors=report.errors,
        metrics=report.metrics,
        targets=targets,
        require_target_metrics=require_target_metrics,
        get_root=get_project_root,
    )
    status = BanditRunStatus(state=state, detail=detail, partial=partial)
    logger.debug(
        "bandit: %d issues from %d files (%s)",
        len(entries),
        report.files_scanned,
        status.state,
    )
    return BanditScanResult(
        entries=entries,
        files_scanned=report.files_scanned,
        status=status,
    )

def detect_with_bandit_result(
    path: Path,
    zone_map: FileZoneMap | None,
    timeout: int = 120,
    exclude_dirs: list[str] | None = None,
    skip_tests: list[str] | None = None,
    files: list[str] | None = None,
) -> BanditScanResult:
    """Run Bandit on *path*, or on explicitly discovered *files*.

    Parameters
    ----------
    exclude_dirs:
        Absolute directory paths to pass to bandit's ``--exclude`` flag.
        When non-empty, bandit will skip these directories during its
        recursive scan.
    skip_tests:
        Bandit test IDs to suppress via ``--skip`` (e.g. ``["B101", "B601"]``).
        Allows users to disable entire rule families from ``config.json``.
    files:
        Already-discovered source files, relative to the project root or
        absolute. When supplied, scan these targets without recursive
        traversal; Bandit's own exclusions filter files but do not prune
        directory walks.
    """
    noqa_index = NoqaIndex()

    if files is not None:
        return _detect_discovered_targets(
            files,
            zone_map,
            timeout=timeout,
            exclude_dirs=exclude_dirs,
            skip_tests=skip_tests,
            noqa_index=noqa_index,
        )
    return _run_bandit(
        [path.resolve()],
        zone_map,
        timeout=timeout,
        exclude_dirs=exclude_dirs,
        skip_tests=skip_tests,
        noqa_index=noqa_index,
        recursive=True,
    )


def _detect_discovered_targets(
    files: Iterable[str | Path],
    zone_map: FileZoneMap | None,
    *,
    timeout: int,
    exclude_dirs: list[str] | None,
    skip_tests: list[str] | None,
    noqa_index: NoqaIndex | None = None,
) -> BanditScanResult:
    """Scan explicitly discovered files in byte-bounded batches.

    Completed batches are retained if a later batch fails. Bandit omitting a
    target from its ``metrics`` block means it silently skipped that file, so
    such a batch is reported as an error rather than as full coverage.

    ``exclude_dirs`` is still forwarded: config-level excludes reach bandit
    only here. ``_exclude_argument`` renders them so bandit's fallback
    substring match cannot swallow ``build_tools/`` for an exclude of
    ``build``.
    """

    if noqa_index is None:
        noqa_index = NoqaIndex()
    project_root = get_project_root()
    targets = sorted({str((project_root / filename).resolve()) for filename in files})
    if not targets:
        return BanditScanResult([], 0, BanditRunStatus("ok"))

    batches = pack_target_batches(
        targets, target_bytes_per_batch=_TARGET_BYTES_PER_BATCH
    )

    entries_by_name: dict[str, dict] = {}
    files_scanned = 0
    deadline = time.monotonic() + timeout
    for batch_number, batch in enumerate(batches, start=1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return BanditScanResult(
                list(entries_by_name.values()),
                files_scanned,
                BanditRunStatus(
                    state="timeout",
                    detail=f"total timeout={timeout}s before batch {batch_number}/{len(batches)}",
                    partial=bool(entries_by_name or files_scanned),
                ),
            )
        result = _run_bandit(
            [Path(target) for target in batch],
            zone_map,
            timeout=remaining,
            exclude_dirs=exclude_dirs,
            skip_tests=skip_tests,
            require_target_metrics=True,
            noqa_index=noqa_index,
        )
        files_scanned += result.files_scanned
        for entry in result.entries:
            _dl = entry.get("detail") if isinstance(entry.get("detail"), dict) else {}
            entries_by_name.setdefault(f"{entry.get('file','')}::{entry.get('name','')}::{int(_dl.get('line') or 0)}", entry)
        if result.status.state != "ok":
            detail = result.status.detail or result.status.state
            # Consent refusals and missing-tool statuses keep their detail verbatim.
            if result.status.state == "missing_tool":
                detail = result.status.detail
            elif result.status.state != "refused":
                detail = f"batch {batch_number}/{len(batches)}: {detail}"
            return BanditScanResult(
                list(entries_by_name.values()),
                files_scanned,
                BanditRunStatus(
                    state=result.status.state,
                    detail=detail,
                    partial=result.status.partial
                    or bool(entries_by_name or files_scanned),
                ),
            )
    return BanditScanResult(
        list(entries_by_name.values()),
        files_scanned,
        BanditRunStatus("ok"),
    )
