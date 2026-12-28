"""Python smell detection via ruff (B/BLE/E/F/PGH/PLW/RUF/W-series rules).

Runs ``ruff check`` with a targeted rule set and maps each ruff code to a
amussis smell ID. Produces smell entries in the same format as detect_smells()
so they flow through make_smell_issues() without any plumbing changes.

Returns ``None`` when ruff did not report a result -- missing tool, timeout,
non-zero exit, unreadable output -- so a skipped run is never mistaken for a
clean tree.

Rules (non-overlapping with remaining custom smells in smells.py):
  B006     – mutable default argument (replaces regex in smells.py)
  B007     – unused loop control variable
  B023     – function definition does not bind loop variable
  B026     – star-arg after keyword argument
  B904     – raise inside except without ``from err``
  BLE001   – blind exception catch (replaces broad_except regex)
  E711     – comparison to None with == / !=
  E712     – comparison to True/False with == / !=
  E722     – bare except (replaces bare_except regex)
  F403     – star import (replaces star_import regex; keep star_import_no_all AST)
  PGH003   – blanket type: ignore (replaces type_ignore regex)
  PLW0603  – global keyword (replaces global_keyword regex)
  RUF012   – mutable class variable (replaces AST mutable_class_var)
  W605     – invalid escape sequence (e.g. "\\d" instead of r"\\d")
"""

from __future__ import annotations

import importlib.util
import logging
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.source import collect_exclude_dirs as _collect_exclude_dirs
from amussis.base.discovery.paths import get_project_root
from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages._framework.generic_parts.tool_exclusions import (
    drop_excluded_entries,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    python_module_launcher,
)
from amussis.languages.python.detectors import ruff_cli
from amussis.languages.python.detectors.ruff_cli import RuffReport

logger = logging.getLogger(__name__)

_RULE_MAP: dict[str, tuple[str, str, str]] = {
    "B006": ("mutable_default", "Mutable default argument (list/dict/set literal)", "high"),
    "B007": ("unused_loop_var", "Unused loop control variable", "medium"),
    "B023": ("func_in_loop", "Function definition doesn't bind loop variable", "high"),
    "B026": ("star_after_keyword", "Star-arg unpacking after keyword argument", "high"),
    "B904": ("raise_without_from", "Raise inside except without `from err`", "medium"),
    "BLE001": ("broad_except", "Broad except — check library exceptions before narrowing", "medium"),
    "E711": ("none_comparison", "Comparison to None with == / !=  (use `is`)", "medium"),
    "E712": ("bool_comparison", "Comparison to True/False with == / != (use `is`)", "low"),
    "E722": ("bare_except", "Bare except clause (catches everything including SystemExit)", "high"),
    "F403": ("star_import", "Star import (from X import *)", "medium"),
    "PGH003": ("type_ignore", "type: ignore comment", "medium"),
    "PLW0603": ("global_keyword", "Global keyword usage", "medium"),
    "RUF012": ("mutable_class_var", "Class-level mutable default (shared across instances)", "high"),
    "W605": ("invalid_escape", "Invalid escape sequence (use raw string or \\\\)", "medium"),
}

_SELECT = ",".join(_RULE_MAP)

_SMELLS_DETECTOR = "smells"
_RUFF_TOOL = "ruff"

_RUFF_SMELLS_IMPACT = (
    "Supplemental ruff smell rule families (B/BLE/E/F/PGH/PLW/RUF/W) were not "
    "checked; the custom smell detectors still ran, so ruff-only findings are "
    "unknown for this scan."
)


@dataclass(frozen=True)
class RuffSmellsResult:
    """One supplemental-ruff run: mapped entries plus the decoded report.

    ``entries`` follows the tolerant contract of
    :func:`detect_with_ruff_smells`: ``None`` when ruff did not report, and a
    possibly empty list otherwise. ``report`` carries the same run's typed
    outcome, so a caller can tell a clean empty list from a refusal without
    invoking ruff a second time.
    """

    entries: list[dict] | None
    report: RuffReport

    def coverage(self) -> DetectorCoverageStatus | None:
        """Reduced ``smells`` coverage for a refusal, ``None`` when ruff ran.

        Ruff is supplemental to the custom smell detectors: a refusal keeps
        their findings and potential, and the record's summary says they still
        ran, because only the ruff-only rule families are unknown.
        """
        return _ruff_smells_coverage(self.report)


def detect_with_ruff_smells_result(path: Path) -> RuffSmellsResult:
    """Run ruff once on the supplemental rules and return entries plus report.

    Availability is checked here, and only here. The detector launches the ruff
    *module* under this interpreter, so the gate avoids a known-absent
    dependency. If parent and isolated-child importability diverge, the decoder
    classifies the child's missing-module message as ``missing_tool``.
    :func:`detect_with_ruff_smells` deliberately keeps the ungated launch so
    subprocess-level callers observe the old attempt.
    """
    if not _ruff_available():
        return RuffSmellsResult(
            entries=None,
            report=RuffReport("missing_tool", detail="ruff module is not importable"),
        )
    return _run_ruff_smells(path)


def detect_with_ruff_smells(path: Path) -> list[dict] | None:
    """Run ruff on supplemental B/E/W rules and return smell entries, or None on failure.

    Each entry matches the format expected by make_smell_issues():
        {
            "id": smell_id,
            "label": label,
            "severity": "high"|"medium"|"low",
            "matches": [{"file": str, "line": int}, ...],
        }

    The launch stays unconditional: callers (and subprocess-level tests) keep
    observing the attempt even where the ruff module is absent.
    """
    return _run_ruff_smells(path).entries


def _ruff_available() -> bool:
    """Whether ``python -P -m ruff`` can run under this interpreter."""
    try:
        return importlib.util.find_spec(_RUFF_TOOL) is not None
    except (ImportError, ValueError):
        return False


def _run_ruff_smells(path: Path) -> RuffSmellsResult:
    """Launch ruff unconditionally and return its entries plus typed report.

    Shared by the tolerant function and the status seam so the two can never
    disagree about how ruff is invoked; only the seam checks availability.
    """
    report = ruff_cli.run_check(
        python_module_launcher(_RUFF_TOOL),
        select=_SELECT,
        exclude_dirs=_collect_exclude_dirs(path),
        path=path,
        cwd=get_project_root(),
    )
    return RuffSmellsResult(entries=_entries_from_report(report), report=report)


def _diagnostic_candidate(diag: dict) -> dict | None:
    code = diag.get("code", "")
    if code not in _RULE_MAP:
        return None
    filepath = diag.get("filename", "")
    if not filepath:
        return None
    location = diag.get("location", {})
    line = location.get("row", 0) if isinstance(location, dict) else 0
    return {"file": filepath, "code": code, "line": line}


def _candidate_entries(diagnostics: list[dict]) -> list[dict]:
    candidates = []
    for diag in diagnostics:
        candidate = _diagnostic_candidate(diag)
        if candidate is not None:
            candidates.append(candidate)
    return candidates


def _matches_by_code(candidates: list[dict]) -> dict[str, list[dict]]:
    by_code_file: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for entry in drop_excluded_entries(candidates, get_project_root()):
        by_code_file[(entry["code"], entry["file"])].append(
            {"file": entry["file"], "line": entry["line"]}
        )

    by_code: dict[str, list[dict]] = {}
    for (code, _filepath), matches in by_code_file.items():
        by_code.setdefault(code, []).extend(matches)
    return by_code


def _entries_from_report(report: RuffReport) -> list[dict] | None:
    """Map one decoded report to supplemental smell entries.

    ``None`` means ruff did not report; an empty list means it ran and found
    nothing in the selected rule families.
    """
    diagnostics = report.diagnostics
    if diagnostics is None:
        return None

    matches_by_code = _matches_by_code(_candidate_entries(diagnostics))
    entries: list[dict] = []
    for code, matches in matches_by_code.items():
        smell_id, label, severity = _RULE_MAP[code]
        entries.append(
            {
                "id": smell_id,
                "label": label,
                "severity": severity,
                "matches": matches,
            }
        )

    logger.debug("ruff smells: %d supplemental smell entries", len(entries))
    return entries


def _refused_ruff_coverage(
    report: RuffReport, detail: str
) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector=_SMELLS_DETECTOR,
        status="reduced",
        confidence=0.6,
        summary=(
            "ruff was refused under --untrusted-project consent — "
            "supplemental ruff smell rules were not checked; the custom "
            f"smell detectors still ran{detail}."
        ),
        impact=_RUFF_SMELLS_IMPACT,
        remediation=(
            report.detail
            or "Rerun with --allow-tool-execution executes_project_tool "
            "to allow the ruff module launcher."
        ),
        tool=_RUFF_TOOL,
        reason=TOOL_EXECUTION_REFUSED_KIND,
    )


def _missing_tool_ruff_coverage() -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector=_SMELLS_DETECTOR,
        status="reduced",
        confidence=0.6,
        summary=(
            "ruff is not installed — supplemental ruff smell rules were not "
            "checked; the custom smell detectors still ran."
        ),
        impact=_RUFF_SMELLS_IMPACT,
        remediation="Install ruff: pip install ruff",
        tool=_RUFF_TOOL,
        reason="missing_dependency",
    )


def _timeout_ruff_coverage(detail: str) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector=_SMELLS_DETECTOR,
        status="reduced",
        confidence=0.75,
        summary=(
            f"ruff timed out{detail} — supplemental ruff smell rules were "
            "not checked this scan; the custom smell detectors still ran."
        ),
        impact=_RUFF_SMELLS_IMPACT,
        remediation=(
            "Rerun scan or run `ruff check --isolated --no-cache` manually "
            "to see why it is slow."
        ),
        tool=_RUFF_TOOL,
        reason="timeout",
    )


def _parse_error_ruff_coverage(detail: str) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector=_SMELLS_DETECTOR,
        status="reduced",
        confidence=0.75,
        summary=(
            "ruff did not report a parseable result — supplemental ruff "
            "smell rules were not checked this scan; the custom smell "
            f"detectors still ran{detail}."
        ),
        impact=_RUFF_SMELLS_IMPACT,
        remediation=(
            "Run `ruff check --isolated --output-format json` manually and "
            "report its output if it looks valid."
        ),
        tool=_RUFF_TOOL,
        reason="parse_error",
    )


def _execution_error_ruff_coverage(detail: str) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector=_SMELLS_DETECTOR,
        status="reduced",
        confidence=0.75,
        summary=(
            "ruff failed to execute — supplemental ruff smell rules were not "
            f"checked; the custom smell detectors still ran{detail}."
        ),
        impact=_RUFF_SMELLS_IMPACT,
        remediation="Verify `ruff check` runs manually, then rerun scan.",
        tool=_RUFF_TOOL,
        reason="execution_error",
    )


def _ruff_smells_coverage(report: RuffReport) -> DetectorCoverageStatus | None:
    """Map a non-reporting ruff run to one reduced ``smells`` record.

    ``ran`` returns ``None`` -- a clean empty report and a report full of
    findings are both complete coverage. Every refusal names its own reason so
    the user can tell an absent install from a timeout or a broken output, and
    every summary says the custom smell detectors still ran, because that is
    what keeps the ``smells`` potential and findings. Confidence follows the
    other optional-tool adapters (bandit, import-linter, knip): a known-absent
    dependency is 0.6, a run that failed after the tool answered is 0.75.
    A consent refusal shares the missing-tool confidence (the same
    supplemental set went unchecked) but its remediation is the refusal's own
    detail, which names the exact ``--allow-tool-execution`` flag.
    """
    if report.status == "ran":
        return None

    detail = f" ({report.detail})" if report.detail else ""
    if report.status == TOOL_EXECUTION_REFUSED_KIND:
        return _refused_ruff_coverage(report, detail)
    if report.status == "missing_tool":
        return _missing_tool_ruff_coverage()
    if report.status == "timeout":
        return _timeout_ruff_coverage(detail)
    if report.status == "parse_error":
        return _parse_error_ruff_coverage(detail)
    return _execution_error_ruff_coverage(detail)
