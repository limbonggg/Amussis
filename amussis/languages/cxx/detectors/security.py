"""C/C++ security detection with clang-tidy/cppcheck normalization."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.coercions import coerce_mapping
from amussis.base.text_utils import mask_string_literals, strip_c_style_comments
from amussis.engine.detectors.security import rules as security_detector_mod
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    LangSecurityResult,
)

from amussis.languages.cxx.detectors.security_tools import (
    _CXX_SUFFIXES,
    _REMEDIATIONS,
    _dedupe_subject,
    _run_clang_tidy,
    _run_cppcheck,
    _scan_root_from_files,
    CxxToolScanResult,
)

logger = logging.getLogger(__name__)



_TOOL_PRIORITY = {"clang-tidy": 0, "cppcheck": 1, "regex": 2}



_COMMAND_INJECTION_RE = re.compile(r"\b(?:std::)?system\s*\(")



_UNSAFE_C_STRING_RE = re.compile(
    r"\b(?:strcpy|strcat|sprintf|vsprintf|gets|scanf|sscanf|fscanf)\s*\("
)



_INSECURE_RANDOM_CALL_RE = re.compile(r"\b(?:std::)?rand\s*\(")

_SECURITY_CONTEXT_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])|(?-i:(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])))"
    r"(?:token|password|secret|key|nonce|salt|otp)(?![A-Za-z0-9])",
    re.IGNORECASE,
)



_WEAK_HASH_RE = re.compile(r"\b(?:MD5|SHA1)\b", re.IGNORECASE)



_REGEX_RULES = {
    "command_injection": security_detector_mod.SecurityRule(
        check_id="command_injection",
        summary="Shell command execution may enable command injection",
        severity="high",
        confidence="high",
        remediation=_REMEDIATIONS["command_injection"],
    ),
    "unsafe_c_string": security_detector_mod.SecurityRule(
        check_id="unsafe_c_string",
        summary="Unsafe C string API may cause buffer overflow",
        severity="high",
        confidence="high",
        remediation=_REMEDIATIONS["unsafe_c_string"],
    ),
    "insecure_random": security_detector_mod.SecurityRule(
        check_id="insecure_random",
        summary="Insecure random used in a security-sensitive context",
        severity="medium",
        confidence="medium",
        remediation=_REMEDIATIONS["insecure_random"],
    ),
    "weak_crypto_hash": security_detector_mod.SecurityRule(
        check_id="weak_crypto_hash",
        summary="Weak hash algorithm detected",
        severity="medium",
        confidence="medium",
        remediation=_REMEDIATIONS["weak_crypto_hash"],
    ),
}


_TOOL_IMPACT_TEXT = (
    "C/C++-specific security coverage is reduced; regex fallback can miss findings "
    "that depend on compile flags, include paths, or AST-level semantics."
)



def _make_security_entry(
    filepath: str,
    line: int,
    content: str,
    rule: security_detector_mod.SecurityRule,
    *,
    source: str,
    check_id: str | None = None,
) -> dict:
    entry = security_detector_mod.make_security_entry(filepath, line, content, rule)
    detail = dict(coerce_mapping(entry.get("detail")))
    detail["source"] = source
    detail["check_id"] = check_id or rule.check_id
    entry["detail"] = detail
    return entry



def _regex_line_entry(
    filepath: str,
    line_num: int,
    line: str,
    *,
    check_id: str,
) -> dict:
    rule = _REGEX_RULES[check_id]
    return _make_security_entry(
        filepath,
        line_num,
        line,
        rule,
        source="regex",
    )


def _regex_line_entries(
    filepath: str,
    line_num: int,
    line: str,
    code_line: str,
) -> list[dict]:
    entries: list[dict] = []
    if _COMMAND_INJECTION_RE.search(code_line):
        entries.append(
            _regex_line_entry(
                filepath,
                line_num,
                line,
                check_id="command_injection",
            )
        )
    if _UNSAFE_C_STRING_RE.search(code_line):
        entries.append(
            _regex_line_entry(
                filepath,
                line_num,
                line,
                check_id="unsafe_c_string",
            )
        )
    if _INSECURE_RANDOM_CALL_RE.search(code_line) and _SECURITY_CONTEXT_RE.search(line):
        entries.append(
            _regex_line_entry(
                filepath,
                line_num,
                line,
                check_id="insecure_random",
            )
        )
    if _WEAK_HASH_RE.search(line):
        entries.append(
            _regex_line_entry(
                filepath,
                line_num,
                line,
                check_id="weak_crypto_hash",
            )
        )
    return entries


def _iter_regex_security_entries(filepath: str, content: str) -> list[dict]:
    entries: list[dict] = []
    code_lines = mask_string_literals(strip_c_style_comments(content)).splitlines()
    for line_num, line in enumerate(content.splitlines(), 1):
        if line.lstrip().startswith("//"):
            continue
        code_line = code_lines[line_num - 1] if line_num <= len(code_lines) else line
        entries.extend(_regex_line_entries(filepath, line_num, line, code_line))
    return entries



def _cxx_files_in_scope(files: list[str], zone_map: FileZoneMap | None) -> list[str]:
    scoped: list[str] = []
    for filepath in files:
        suffix = Path(filepath).suffix.lower()
        if suffix not in _CXX_SUFFIXES:
            continue
        if zone_map is not None and zone_map.get(filepath) in (Zone.GENERATED, Zone.VENDOR):
            continue
        scoped.append(str(Path(filepath).resolve()))
    return scoped



def _dedupe_entries(entries: list[dict]) -> list[dict]:
    best: dict[tuple[str, str, int, str], dict] = {}
    for entry in entries:
        detail = coerce_mapping(entry.get("detail"))
        kind = str(detail.get("kind") or detail.get("check_id") or entry.get("name", ""))
        file_key = str(entry.get("file", ""))
        line = int(detail.get("line", 0) or 0)
        key = (kind, file_key, line, _dedupe_subject(detail))
        source = str(detail.get("source", "")).strip()
        current = best.get(key)
        if current is None:
            best[key] = entry
            continue
        current_source = str((coerce_mapping(current.get("detail"))).get("source", "")).strip()
        if _TOOL_PRIORITY.get(source, 99) < _TOOL_PRIORITY.get(current_source, 99):
            best[key] = entry

    return sorted(
        best.values(),
        key=lambda item: (
            str(item.get("file", "")),
            int((coerce_mapping(item.get("detail"))).get("line", 0) or 0),
            _TOOL_PRIORITY.get(str((coerce_mapping(item.get("detail"))).get("source", "")), 99),
            str((coerce_mapping(item.get("detail"))).get("kind", "")),
            str((coerce_mapping(item.get("detail"))).get("check_id", "")),
        ),
    )



def _regex_fallback(files: list[str]) -> list[dict]:
    entries: list[dict] = []
    for filepath in files:
        try:
            content = Path(filepath).read_text(errors="replace")
        except OSError as exc:
            logger.debug("Skipping unreadable C/C++ file %s in security detector: %s", filepath, exc)
            continue
        entries.extend(_iter_regex_security_entries(filepath, content))
    return entries



def _fallback_coverage(results: list[CxxToolScanResult]) -> DetectorCoverageStatus:
    tools = "/".join(result.tool for result in results) or "clang-tidy/cppcheck"
    states = {result.state for result in results}
    reason = "missing_dependency"
    if "timeout" in states:
        reason = "timeout"
    elif "parse_error" in states:
        reason = "parse_error"
    elif "error" in states:
        reason = "execution_error"

    if reason == "missing_dependency":
        summary = f"{tools} unavailable — C++ security fell back to regex heuristics."
    else:
        summary = f"{tools} could not complete — C++ security fell back to regex heuristics."

    return DetectorCoverageStatus(
        detector="security",
        status="reduced",
        confidence=0.65,
        summary=summary,
        impact=_TOOL_IMPACT_TEXT,
        remediation=(
            "Install clang-tidy/cppcheck and rerun scan, or verify the tool output manually "
            "if they are already installed."
        ),
        tool=tools,
        reason=reason,
    )



def _scan_root_failure_coverage() -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector="security",
        status="reduced",
        confidence=0.65,
        summary="C++ security fell back to regex heuristics because a common scan root could not be determined.",
        impact=_TOOL_IMPACT_TEXT,
        remediation="Scan files from a single checkout root or rerun the detector on one project tree at a time.",
        tool="clang-tidy/cppcheck",
        reason="execution_error",
    )



def _run_tool_scans(
    scan_root: Path, scoped_files: list[str]
) -> list[CxxToolScanResult]:
    tool_results: list[CxxToolScanResult] = []
    if (scan_root / "compile_commands.json").is_file():
        tool_results.append(_run_clang_tidy(scan_root, scoped_files))
    tool_results.append(_run_cppcheck(scan_root, scoped_files))
    return tool_results


def _entries_in_scope(
    tool_results: list[CxxToolScanResult], scoped_files: list[str]
) -> list[dict]:
    scoped_file_set = {str(Path(filepath).resolve()) for filepath in scoped_files}
    return [
        entry
        for result in tool_results
        for entry in result.entries
        if str(Path(str(entry.get("file", ""))).resolve()) in scoped_file_set
    ]


def _covered_files(tool_results: list[CxxToolScanResult]) -> set[str]:
    return {
        filepath
        for result in tool_results
        for filepath in result.covered_files
    }


def detect_cxx_security(
    files: list[str],
    zone_map: FileZoneMap | None,
 ) -> LangSecurityResult:
    """Detect C/C++ security issues with tool-backed normalization and regex fallback."""
    scoped_files = _cxx_files_in_scope(files, zone_map)
    if not scoped_files:
        return LangSecurityResult(entries=[], files_scanned=0)

    scan_root = _scan_root_from_files(scoped_files)
    if scan_root is None:
        fallback_entries = _dedupe_entries(_regex_fallback(scoped_files))
        return LangSecurityResult(
            entries=fallback_entries,
            files_scanned=len(scoped_files),
            coverage=_scan_root_failure_coverage(),
        )

    tool_results = _run_tool_scans(scan_root, scoped_files)
    tool_entries = _entries_in_scope(tool_results, scoped_files)
    covered_files = _covered_files(tool_results)
    uncovered_files = [filepath for filepath in scoped_files if filepath not in covered_files]
    any_failure = any(not result.is_success() for result in tool_results)

    if uncovered_files:
        merged_entries = _dedupe_entries(tool_entries + _regex_fallback(uncovered_files))
        return LangSecurityResult(
            entries=merged_entries,
            files_scanned=len(scoped_files),
            coverage=_fallback_coverage(tool_results),
        )

    if tool_entries:
        return LangSecurityResult(
            entries=_dedupe_entries(tool_entries),
            files_scanned=len(scoped_files),
            coverage=_fallback_coverage(tool_results) if any_failure else None,
        )

    fallback_entries = _dedupe_entries(_regex_fallback(scoped_files))
    return LangSecurityResult(
        entries=fallback_entries,
        files_scanned=len(scoped_files),
        coverage=_fallback_coverage(tool_results),
    )



__all__ = ["detect_cxx_security"]

