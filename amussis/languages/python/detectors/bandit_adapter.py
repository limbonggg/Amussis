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

import logging
import os
import re
import subprocess  # nosec B404
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel
from amussis.base.discovery.paths import get_project_root
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.process_runner import LARGE_MAX_OUTPUT_BYTES, UnsafeToolInvocationError, run_bounded
from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.engine.contracts.zones import FileZoneMap
from amussis.languages.python.detectors.bandit_adapter_helpers import (
    _SEVERITY_TO_CONFIDENCE,
    _SEVERITY_TO_TIER,
    BanditRunStatus,
    BanditScanResult,
    _batch_failure_result,
    _batch_timeout_result,
    _finalize_bandit_result,
    _ignored_low_confidence,
    _merge_bandit_entries,
    _owned_ini_error_result,
    _result_filename,
    _security_entry_payload,
    _zone_excludes_security_result,
)
from amussis.languages.python.detectors.bandit_noqa import NoqaIndex
from amussis.languages.python.detectors.bandit_run_helpers import (
    build_bandit_command,
    discard_owned_ini,
    empty_output_status,
    output_was_truncated,
    pack_target_batches,
    parse_bandit_report,
)

logger = logging.getLogger(__name__)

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

# Config-isolated for consent (owned --ini stub reads no project config),
# but the -P module launcher can resolve project-venv-installed code.
BANDIT_CAPABILITIES = ("executes_project_tool",)


def _to_security_entry(
    result: dict,
    zone_map: FileZoneMap | None,
    noqa_index: NoqaIndex | None = None,
) -> dict | None:
    """Convert a single bandit result dict to a security entry, or None to skip."""
    filepath = _result_filename(result)
    if not filepath:
        return None

    rel_path = rel(filepath)
    if _zone_excludes_security_result(rel_path, zone_map):
        return None

    test_id = result.get("test_id", "")
    if test_id in _CROSS_LANG_OVERLAP:
        return None

    line = result.get("line_number", 0)
    if noqa_index is None:
        noqa_index = NoqaIndex()
    if noqa_index.suppressed(filepath, line, test_id):
        return None
    if _ignored_low_confidence(result):
        return None
    return _security_entry_payload(result, rel_path)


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
        except OSError as cleanup_exc:
            log_best_effort_failure(
                logger, f"remove failed bandit ini stub {name}", cleanup_exc
            )
        raise
    return Path(name)


def _execute_bandit(
    cmd: list[str], timeout: int
) -> tuple[Any, BanditScanResult | None]:
    """Run the bandit command; the caller owns cleanup of the ini stub."""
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


def _refused_bandit_result() -> BanditScanResult | None:
    refusal = tool_execution_refusal(BANDIT_CAPABILITIES)
    if refusal is None:
        return None
    return BanditScanResult(
        entries=[],
        files_scanned=0,
        status=BanditRunStatus(state="refused", detail=refusal),
    )


def _incomplete_bandit_run(result: Any) -> BanditScanResult | None:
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
    return None


def _execute_bandit_with_ini(
    targets: list[Path],
    zone_map: FileZoneMap | None,
    owned_ini: Path,
    timeout: int | float,
    exclude_dirs: list[str] | None,
    skip_tests: list[str] | None,
    *,
    require_target_metrics: bool,
    recursive: bool,
    noqa_index: NoqaIndex | None,
) -> BanditScanResult:
    cmd = build_bandit_command(
        targets,
        owned_ini,
        exclude_dirs=exclude_dirs,
        skip_tests=skip_tests,
        recursive=recursive,
        render_exclude=_exclude_argument,
    )
    refused = _refused_bandit_result()
    if refused is not None:
        return refused

    result, failed = _execute_bandit(cmd, timeout)
    if failed is not None:
        return failed
    incomplete = _incomplete_bandit_run(result)
    if incomplete is not None:
        return incomplete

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

    return _finalize_bandit_result(
        report,
        returncode=returncode,
        fatal_returncode=fatal_returncode,
        targets=targets,
        zone_map=zone_map,
        require_target_metrics=require_target_metrics,
        noqa_index=noqa_index,
        entry_builder=_to_security_entry,
        get_root=get_project_root,
    )


def _run_bandit(
    targets: list[Path],
    zone_map: FileZoneMap | None,
    timeout: int = 120,
    exclude_dirs: list[str] | None = None,
    skip_tests: list[str] | None = None,
    require_target_metrics: bool = False,
    recursive: bool = False,
    noqa_index: NoqaIndex | None = None,
    *,
    owned_ini: Path | None = None,
) -> BanditScanResult:
    """Run Bandit for one non-empty set of explicit targets."""
    owns_ini = owned_ini is None
    if owned_ini is None:
        try:
            owned_ini = _owned_bandit_ini()
        except OSError as exc:
            return _owned_ini_error_result(exc)
    try:
        return _execute_bandit_with_ini(
            targets,
            zone_map,
            owned_ini,
            timeout,
            exclude_dirs,
            skip_tests,
            require_target_metrics=require_target_metrics,
            recursive=recursive,
            noqa_index=noqa_index,
        )
    finally:
        if owns_ini:
            discard_owned_ini(owned_ini)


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
    try:
        owned_ini = _owned_bandit_ini()
    except OSError as exc:
        return _owned_ini_error_result(exc)
    entries_by_name: dict[str, dict] = {}
    files_scanned = 0
    deadline = time.monotonic() + timeout
    try:
        for batch_number, batch in enumerate(batches, start=1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _batch_timeout_result(
                    entries_by_name,
                    files_scanned,
                    timeout=timeout,
                    batch_number=batch_number,
                    batch_count=len(batches),
                )
            result = _run_bandit(
                [Path(target) for target in batch],
                zone_map,
                timeout=remaining,
                exclude_dirs=exclude_dirs,
                skip_tests=skip_tests,
                require_target_metrics=True,
                noqa_index=noqa_index,
                owned_ini=owned_ini,
            )
            files_scanned += result.files_scanned
            _merge_bandit_entries(entries_by_name, result.entries)
            if result.status.state != "ok":
                return _batch_failure_result(
                    result,
                    entries_by_name,
                    files_scanned,
                    batch_number=batch_number,
                    batch_count=len(batches),
                )
        return BanditScanResult(
            list(entries_by_name.values()),
            files_scanned,
            BanditRunStatus("ok"),
        )
    finally:
        discard_owned_ini(owned_ini)
