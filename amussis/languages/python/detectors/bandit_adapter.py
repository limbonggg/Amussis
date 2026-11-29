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

import contextlib
import json
import logging
import os
import re
import subprocess  # nosec B404
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from amussis.base.discovery.file_paths import rel
from amussis.base.discovery.paths import get_project_root
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages._framework.generic_parts.tool_runner import (
    python_module_launcher,
)

logger = logging.getLogger(__name__)

_SEVERITY_TO_TIER = {"HIGH": 4, "MEDIUM": 3, "LOW": 3}
_SEVERITY_TO_CONFIDENCE = {"HIGH": "high", "MEDIUM": "medium", "LOW": "low"}
_TARGET_BYTES_PER_BATCH = 32768

# Bandit test IDs that overlap with the cross-language security detector
# (secret names, hardcoded passwords). Skip these to avoid duplicate issues.
_CROSS_LANG_OVERLAP = frozenset(
    {
        "B105",  # hardcoded_password_string
        "B106",  # hardcoded_password_funcarg
        "B107",  # hardcoded_password_default
        "B501",  # request_with_no_cert_validation  (covered by weak_crypto_tls)
        "B502",  # ssl_with_bad_version
        "B503",  # ssl_with_bad_defaults
        "B504",  # ssl_with_no_version
        "B505",  # weak_cryptographic_key
    }
)

_BANDIT_IMPACT_TEXT = (
    "Python-specific security checks were skipped; this can miss shell injection, "
    "unsafe deserialization, and risky SQL/subprocess patterns."
)

BanditRunState = Literal["ok", "missing_tool", "timeout", "error", "parse_error"]


@dataclass(frozen=True)
class BanditRunStatus:
    """Typed execution status for a Bandit adapter invocation."""

    state: BanditRunState
    detail: str = ""
    tool: str = "bandit"
    #: True when bandit produced usable results but did not scan everything
    #: (per-file errors, omitted targets, or a fatal exit after a report).
    #: ``coverage()`` must not claim checks were skipped for these runs.
    partial: bool = False

    def coverage(self) -> DetectorCoverageStatus | None:
        """Convert non-success statuses into detector coverage metadata."""
        if self.state == "ok":
            return None

        if self.state == "missing_tool":
            return DetectorCoverageStatus(
                detector="security",
                status="reduced",
                confidence=0.6,
                summary="bandit is not installed — Python-specific security checks were skipped.",
                impact=_BANDIT_IMPACT_TEXT,
                remediation="Install Bandit: pip install bandit",
                tool=self.tool,
                reason="missing_dependency",
            )

        if self.partial:
            # Bandit produced a report but did not cover every target: the
            # checks were not skipped, they are incomplete. This must precede
            # the per-state texts (timeout included): a batched timeout keeps
            # the batches already scanned, and saying "checks were skipped"
            # beside retained findings under-reports the coverage that ran.
            detail = f" ({self.detail})" if self.detail else ""
            return DetectorCoverageStatus(
                detector="security",
                status="reduced",
                confidence=0.8,
                summary=(
                    "bandit produced partial results"
                    f"{detail} — some Python files were not scanned."
                ),
                impact=(
                    "Some Python files were not scanned; shell injection, unsafe "
                    "deserialization, and risky SQL/subprocess patterns in those "
                    "files can be missed."
                ),
                remediation="Rerun scan or run `bandit -r -f json --quiet <path>` manually.",
                tool=self.tool,
                reason="execution_error",
            )

        if self.state == "timeout":
            return DetectorCoverageStatus(
                detector="security",
                status="reduced",
                confidence=0.75,
                summary="bandit timed out — Python-specific security checks were skipped this scan.",
                impact=_BANDIT_IMPACT_TEXT,
                remediation="Rerun scan or run `bandit -r -f json --quiet <path>` manually.",
                tool=self.tool,
                reason="timeout",
            )

        if self.state == "parse_error":
            return DetectorCoverageStatus(
                detector="security",
                status="reduced",
                confidence=0.75,
                summary="bandit output could not be parsed — Python-specific security checks were skipped this scan.",
                impact=_BANDIT_IMPACT_TEXT,
                remediation="Update/reinstall Bandit and rerun scan.",
                tool=self.tool,
                reason="parse_error",
            )

        return DetectorCoverageStatus(
            detector="security",
            status="reduced",
            confidence=0.75,
            summary="bandit failed to execute — Python-specific security checks were skipped this scan.",
            impact=_BANDIT_IMPACT_TEXT,
            remediation="Verify Bandit is runnable and rerun scan.",
            tool=self.tool,
            reason="execution_error",
        )


@dataclass(frozen=True)
class BanditScanResult:
    """Bandit issues plus typed execution status."""

    entries: list[dict]
    files_scanned: int
    status: BanditRunStatus


# Ruff's flake8-bandit (`S`) codes map one-to-one onto Bandit's `B` tests:
# the numeric part is identical (`S608` ⇄ `B608`, `S310` ⇄ `B310`). A line that a
# ruff-based project has already reviewed and suppressed with `noqa: S608`
# expresses the same accepted-risk decision as Bandit's `nosec`.
_NOQA_RE = re.compile(
    r"#\s*noqa(?::\s*(?P<codes>[A-Z]+[0-9]+(?:[,\s]+[A-Z]+[0-9]+)*))?",
    re.IGNORECASE,
)


def _line_suppressed_by_ruff_noqa(
    filepath: str, line_number: int, test_id: str
) -> bool:
    """Return True if the flagged source line carries a ruff ``noqa`` for *test_id*.

    Honors ruff's flake8-bandit suppressions the way Bandit honors its own
    ``nosec``: a bare ``noqa`` suppresses every check on the line, and
    ``noqa: S608`` (optionally among other codes) suppresses the Bandit test
    whose number matches — ``B608``. Without this, every ruff-suppressed site is
    reported twice: silenced by ruff, re-flagged by Bandit. Bandit strips its own
    ``nosec`` lines before results reach this adapter, so only the ruff form is
    handled here.
    """
    if line_number <= 0 or not (test_id.startswith("B") and test_id[1:].isdigit()):
        return False
    path = Path(filepath)
    if not path.is_absolute():
        path = get_project_root() / filepath
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            line = next(
                (text for i, text in enumerate(handle, start=1) if i == line_number),
                "",
            )
    except OSError:
        return False
    match = _NOQA_RE.search(line)
    if match is None:
        return False
    codes = match.group("codes")
    if codes is None:
        return True  # bare ``noqa`` suppresses every check on the line
    ruff_code = f"S{test_id[1:]}"  # ``B608`` -> ``S608``
    return ruff_code.casefold() in {
        token.casefold() for token in re.split(r"[,\s]+", codes.strip()) if token
    }


def _to_security_entry(
    result: dict,
    zone_map: FileZoneMap | None,
) -> dict | None:
    """Convert a single bandit result dict to a security entry, or None to skip."""
    filepath = str(result.get("filename", "") or "")
    if not filepath:
        return None

    rel_path = rel(filepath)

    # Apply zone filtering — only GENERATED and VENDOR are excluded for security.
    if zone_map is not None:
        zone = zone_map.get(rel_path)
        if zone in (Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR):
            return None

    test_id = result.get("test_id", "")
    if test_id in _CROSS_LANG_OVERLAP:
        return None

    line = result.get("line_number", 0)
    if _line_suppressed_by_ruff_noqa(filepath, line, test_id):
        return None

    raw_severity = result.get("issue_severity", "MEDIUM").upper()
    raw_confidence = result.get("issue_confidence", "MEDIUM").upper()

    # Suppress noisy low-signal combinations:
    # - LOW severity + LOW confidence (very noisy, low signal)
    # - MEDIUM severity + LOW confidence (e.g. "tokenizer_name" flagged as hardcoded secret)
    if raw_confidence == "LOW" and raw_severity in ("LOW", "MEDIUM"):
        return None

    tier = _SEVERITY_TO_TIER.get(raw_severity, 3)
    confidence = _SEVERITY_TO_CONFIDENCE.get(raw_severity, "medium")

    summary = result.get("issue_text", "")
    test_name = result.get("test_name", test_id)
    return {
        "file": rel_path,
        "name": f"security::{test_id}::{rel_path}::{line}",
        "tier": tier,
        "confidence": confidence,
        "summary": f"[{test_id}] {summary}",
        "detail": {
            "kind": test_id,
            "severity": raw_severity.lower(),
            "line": line,
            "content": result.get("code", "")[:200],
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


def _run_bandit(
    targets: list[Path],
    zone_map: FileZoneMap | None,
    timeout: int = 120,
    exclude_dirs: list[str] | None = None,
    skip_tests: list[str] | None = None,
    require_target_metrics: bool = False,
    recursive: bool = False,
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

    cmd = [
        *python_module_launcher("bandit"),
        "--ini",
        str(owned_ini),
        "-f",
        "json",
        "--quiet",
    ]
    if exclude_dirs:
        cmd.extend(["--exclude", ",".join(_exclude_argument(exclude_dirs))])
    if skip_tests:
        cmd.extend(["--skip", ",".join(skip_tests)])
    if recursive:
        cmd.extend(["-r", str(targets[0])])
    else:
        cmd.extend(str(target) for target in targets)

    try:
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                cwd=get_project_root(),
                timeout=timeout,
            )  # nosec B603
        finally:
            with contextlib.suppress(OSError):
                owned_ini.unlink()
    except FileNotFoundError:
        logger.debug("bandit: not installed — Python-specific security checks will be skipped")
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="missing_tool"),
        )
    except subprocess.TimeoutExpired:
        logger.debug("bandit: timed out after %ds", timeout)
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="timeout", detail=f"timeout={timeout}s"),
        )
    except OSError as exc:
        logger.debug("bandit: OSError: %s", exc)
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="error", detail=str(exc)),
        )

    returncode = getattr(result, "returncode", 0)
    fatal_returncode = isinstance(returncode, int) and returncode > 1
    stdout = result.stdout.strip()
    if not stdout:
        if fatal_returncode or returncode != 0:
            # ``python -m bandit`` with the module absent exits 1 with nothing
            # on stdout; a non-zero exit with no report is a failed run, never
            # "nothing to scan" (that case exits 0). Reading it as ok would let
            # an uninstalled tool report a clean tree.
            status = BanditRunStatus(
                state="error",
                detail=f"bandit exited with status {returncode}",
            )
        elif require_target_metrics:
            status = BanditRunStatus(
                state="error",
                detail=f"bandit produced no output for {len(targets)} target(s)",
            )
        else:
            # Bandit exits 0 with no output when a legacy recursive call has
            # nothing to scan.
            status = BanditRunStatus(state="ok")
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=status,
        )

    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        logger.debug("bandit: JSON parse error: %s", exc)
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="parse_error", detail=str(exc)),
        )

    raw_results = data.get("results", [])
    metrics = data.get("metrics", {})
    errors = data.get("errors", [])
    if not isinstance(raw_results, list):
        raw_results = []
    if not isinstance(metrics, dict):
        metrics = {}

    # Count scanned files from metrics (bandit reports per-file stats).
    files_scanned = sum(
        1
        for key in metrics
        if key != "_totals" and not key.endswith("_totals")
    )

    entries: list[dict] = []
    for res in raw_results:
        if not isinstance(res, dict):
            continue
        entry = _to_security_entry(res, zone_map)
        if entry is not None:
            entries.append(entry)

    status = BanditRunStatus(state="ok")
    if fatal_returncode:
        status = BanditRunStatus(
            state="error",
            detail=f"bandit exited with status {returncode}",
            partial=True,
        )
    elif errors:
        error_count = len(errors) if isinstance(errors, list) else 1
        status = BanditRunStatus(
            state="error",
            detail=f"bandit reported {error_count} file error(s)",
            partial=True,
        )
    elif require_target_metrics:
        project_root = get_project_root()
        metric_paths = {
            (Path(path) if Path(path).is_absolute() else project_root / path).resolve()
            for path in metrics
            if path != "_totals" and not path.endswith("_totals")
        }
        missing_targets = [target for target in targets if target.resolve() not in metric_paths]
        if missing_targets:
            status = BanditRunStatus(
                state="error",
                detail=f"bandit omitted metrics for {len(missing_targets)} target(s)",
                partial=True,
            )

    logger.debug(
        "bandit: %d issues from %d files (%s)",
        len(entries),
        files_scanned,
        status.state,
    )
    return BanditScanResult(
        entries=entries,
        files_scanned=files_scanned,
        status=status,
    )

def detect_with_bandit(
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
    if files is not None:
        return _detect_discovered_targets(
            files,
            zone_map,
            timeout=timeout,
            exclude_dirs=exclude_dirs,
            skip_tests=skip_tests,
        )
    return _run_bandit(
        [path.resolve()],
        zone_map,
        timeout=timeout,
        exclude_dirs=exclude_dirs,
        skip_tests=skip_tests,
        recursive=True,
    )


def _detect_discovered_targets(
    files: Iterable[str | Path],
    zone_map: FileZoneMap | None,
    *,
    timeout: int,
    exclude_dirs: list[str] | None,
    skip_tests: list[str] | None,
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
    project_root = get_project_root()
    targets = sorted({str((project_root / filename).resolve()) for filename in files})
    if not targets:
        return BanditScanResult([], 0, BanditRunStatus("ok"))

    batches: list[list[str]] = []
    batch: list[str] = []
    size = 0
    for filename in targets:
        length = len(filename.encode()) + 1
        if batch and size + length > _TARGET_BYTES_PER_BATCH:
            batches.append(batch)
            batch, size = [], 0
        batch.append(filename)
        size += length
    if batch:
        batches.append(batch)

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
                    # Earlier batches were scanned; calling this a total skip
                    # would hide results that were actually produced.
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
        )
        files_scanned += result.files_scanned
        for entry in result.entries:
            entries_by_name.setdefault(str(entry["name"]), entry)
        if result.status.state != "ok":
            detail = result.status.detail or result.status.state
            return BanditScanResult(
                list(entries_by_name.values()),
                files_scanned,
                BanditRunStatus(
                    state=result.status.state,
                    detail=f"batch {batch_number}/{len(batches)}: {detail}",
                    # Earlier batches were scanned and retained; a mid-run
                    # timeout/failure is partial coverage, never "checks were
                    # skipped".
                    partial=result.status.partial
                    or bool(entries_by_name or files_scanned),
                ),
            )
    return BanditScanResult(
        list(entries_by_name.values()),
        files_scanned,
        BanditRunStatus("ok"),
    )
