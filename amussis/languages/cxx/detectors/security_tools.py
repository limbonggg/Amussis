"""C/C++ security tool backends: clang-tidy and cppcheck run, parse, merge."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.file_paths import rel
from amussis.base.exec_resolution import resolve_tool_path
from amussis.languages._framework.generic_parts.tool_runner import (
    ToolRunResult,
    run_tool_result,
)
from amussis.languages.cxx.detectors.security_results import (
    CxxToolScanResult,
    ToolState,
    _merge_tool_scan_results,
    _scan_deadline_exhausted,
    _scan_deadline_result,
)

from amussis.languages.cxx.cppcheck_diagnostics import configuration_checked_result
from amussis.languages.cxx.tool_argv import run_tool_argv
from amussis.languages.cxx.detectors.security_tools_helpers import (
    _UNSAFE_C_STRING_APIS,
    _command_injection_subject,
    _detail_text,
    _entry_identity,
    _fallback_dedupe_subject,
    _format_diagnostic_summary,
    _insecure_random_subject,
    _is_valid_security_entry,
    _resolve_security_kind,
    _unsafe_c_string_subject,
    _weak_crypto_subject,
)

# Consent declarations for --untrusted-project mode. clang-tidy loads the
# project's compile database (-p .) and .clang-tidy configuration and runs
# the compiler frontend over project sources; cppcheck runs with fixed
# arguments over source text only and reads no project configuration.
# Honest boundary: the phase runner passes --inline-suppr, so cppcheck
# suppression comments in the scanned sources are honoured there (no
# code executes; findings can be silenced by the source author). On
# Windows both tools spawn a literal argv list (see tool_argv) instead
# of a POSIX-quoted shell string, so a hostile repo filename stays one
# argument and no repo-local executable is selected.
CLANG_TIDY_CAPABILITIES = ("reads_project_config", "executes_project_build")
CPPCHECK_CAPABILITIES: tuple[str, ...] = ()

_SOURCE_SUFFIXES = frozenset({".c", ".cc", ".cpp", ".cxx"})



_HEADER_SUFFIXES = frozenset({".h", ".hpp"})



_CXX_SUFFIXES = _SOURCE_SUFFIXES | _HEADER_SUFFIXES



_PROJECT_MARKERS = ("compile_commands.json", "CMakeLists.txt", "Makefile")



_CLANG_TIDY_BATCH_SIZE = 10



_CPPCHECK_BATCH_SIZE = 25



_CLANG_TIDY_RE = re.compile(
    r"^(.+?):(\d+):(?:(\d+):)?\s*(warning|error|note):\s*(.+?)(?:\s+\[([^\]]+)\])?\s*$"
)



_CPPCHECK_RE = re.compile(r"^(.+?):(\d+):([^:]+):([^:]+):(.+)$")



_REMEDIATIONS = {
    "command_injection": "Avoid system(); use explicit process APIs with validated arguments.",
    "unsafe_c_string": (
        "Use bounded APIs or std::string/std::array with explicit size checks."
    ),
    "insecure_random": "Use a cryptographic RNG instead of rand() for secrets or tokens.",
    "weak_crypto_hash": (
        "Use a modern hash or password-hashing algorithm appropriate to the use case."
    ),
}



def _normalize_tool_path(raw_path: str, scan_root: Path) -> str:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = scan_root / candidate
    return str(candidate.resolve())



def _parse_clang_tidy_output(output: str, scan_path: Path) -> list[dict]:
    entries: list[dict] = []
    for line in output.splitlines():
        match = _CLANG_TIDY_RE.match(line.strip())
        if not match:
            continue
        severity = match.group(4).lower()
        if severity == "note":
            continue
        message = match.group(5).strip()
        check_id = (match.group(6) or "").strip()
        entries.append(
            {
                "file": _normalize_tool_path(match.group(1).strip(), scan_path),
                "line": int(match.group(2)),
                "severity": severity,
                "message": message,
                "check_id": check_id,
                "source": "clang-tidy",
            }
        )
    return entries



def _parse_cppcheck_output(output: str, scan_path: Path) -> list[dict]:
    entries: list[dict] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        match = _CPPCHECK_RE.match(line)
        if not match:
            continue
        filepath = match.group(1).strip()
        if filepath == "nofile":
            continue
        entries.append(
            {
                "file": _normalize_tool_path(filepath, scan_path),
                "line": int(match.group(2)),
                "severity": match.group(3).strip().lower(),
                "check_id": match.group(4).strip(),
                "message": match.group(5).strip(),
                "source": "cppcheck",
            }
        )
    return entries



def _normalize_kind(check_id: str, message: str) -> str | None:
    check = check_id.lower().strip()
    msg = message.lower().strip()
    text = f"{check} {msg}"

    if check in {"dangerousfunctionsystem", "cert-env33-c"} or re.search(
        r"\bsystem\b", msg
    ):
        return "command_injection"

    if any(re.search(rf"\b{re.escape(api)}\b", text) for api in _UNSAFE_C_STRING_APIS):
        return "unsafe_c_string"
    if "unsafebufferhandling" in check:
        return "unsafe_c_string"

    if check == "cert-msc30-c" or re.search(r"\brand\b", msg):
        return "insecure_random"

    if re.search(r"\bmd5\b|\bsha-?1\b", text):
        return "weak_crypto_hash"

    return None



def _looks_security_finding(source: str, check_id: str, message: str) -> bool:
    if source == "cppcheck" and check_id.lower() in {
        "missinginclude", "missingincludesystem", "syntaxerror", "unknownmacro",
        "preprocessorerrordirective", "unusedfunction",
    }:
        return False
    if _normalize_kind(check_id, message) is not None:
        return True

    text = f"{check_id} {message}".lower()
    if source == "clang-tidy":
        return bool(check_id.startswith("cert-") or check_id.startswith("clang-analyzer-security"))

    return any(
        token in text
        for token in (
            "overflow",
            "insecure",
            "unsafe",
            "crypto",
            "hash",
            "command",
            "injection",
            "deserial",
        )
    )



def _normalized_severity(kind: str | None, raw_severity: str) -> str:
    if kind in {"command_injection", "unsafe_c_string"}:
        return "high"
    if kind in {"insecure_random", "weak_crypto_hash"}:
        return "medium"
    if raw_severity in {"error", "critical"}:
        return "high"
    if raw_severity == "warning":
        return "medium"
    return "low"



def _normalized_confidence(source: str, raw_severity: str) -> str:
    if source == "clang-tidy":
        return "high"
    if raw_severity in {"error", "warning"}:
        return "high"
    return "medium"



def _unique_security_token(
    normalized_kind: str | None, check_id: str, kind: str, message: str
) -> str:
    dedupe_subject = normalized_kind and _dedupe_subject(
        {"kind": kind, "check_id": check_id or kind, "content": message[:200]}
    )
    return dedupe_subject or check_id or kind


def _normalize_tool_entry(entry: dict) -> dict | None:
    source, check_id, message, filepath, line, raw_severity = _entry_identity(entry)
    if not _is_valid_security_entry(filepath, line, message):
        return None
    if not _looks_security_finding(source, check_id, message):
        return None

    normalized_kind = _normalize_kind(check_id, message)
    kind = _resolve_security_kind(normalized_kind, check_id)
    severity = _normalized_severity(kind, raw_severity)
    confidence = _normalized_confidence(source, raw_severity)
    remediation = _REMEDIATIONS.get(
        kind,
        "Review the finding in context and replace the unsafe API or pattern with a safer alternative.",
    )
    summary = _format_diagnostic_summary(check_id, message)
    unique_token = _unique_security_token(normalized_kind, check_id, kind, message)
    return {
        "file": filepath,
        "name": f"security::{kind}::{unique_token}",
        "tier": 2,
        "confidence": confidence,
        "summary": summary,
        "detail": {
            "kind": kind,
            "severity": severity,
            "line": line,
            "content": message[:200],
            "remediation": remediation,
            "source": source,
            "check_id": check_id or kind,
        },
    }



def _normalize_tool_entries(entries: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for entry in entries:
        converted = _normalize_tool_entry(entry)
        if converted is not None:
            normalized.append(converted)
    return normalized



def _scan_root_from_files(files: list[str]) -> Path | None:
    if not files:
        return None
    try:
        parent_paths = [str(Path(filepath).resolve().parent) for filepath in files]
        common = Path(os.path.commonpath(parent_paths)).resolve()
    except (OSError, ValueError):
        return None
    for candidate in (common, *common.parents):
        if any((candidate / marker).exists() for marker in _PROJECT_MARKERS):
            return candidate
    return common



def _relative_tool_argv(files: list[str], scan_root: Path) -> list[str]:
    return [
        str(Path(filepath).resolve().relative_to(scan_root.resolve())).replace("\\", "/")
        for filepath in files
    ]



def _tool_result_state(result: ToolRunResult) -> ToolState:
    if result.status == "ok":
        return "ok"
    if result.status == "empty":
        return "empty"
    if result.error_kind == "tool_not_found":
        return "missing_tool"
    if result.error_kind == "tool_timeout":
        return "timeout"
    if result.error_kind == "parser_error":
        return "parse_error"
    return "error"



def _run_clang_tidy_invocation(
    scan_root: Path, source_files: list[str]
 ) -> CxxToolScanResult:
    argv_tail = [
        "-p", ".", "--quiet", "-checks=-*,clang-analyzer-security*,cert-*",
        *_relative_tool_argv(source_files, scan_root),
    ]
    if os.name == "nt":
        result = run_tool_argv(
            "clang-tidy", argv_tail, scan_root, _parse_clang_tidy_output,
            capabilities=CLANG_TIDY_CAPABILITIES,
        )
    else:
        result = run_tool_result(
            shlex.join(["clang-tidy", *argv_tail]),
            scan_root,
            _parse_clang_tidy_output,
            capabilities=CLANG_TIDY_CAPABILITIES,
        )
    state = _tool_result_state(result)
    return CxxToolScanResult(
        tool="clang-tidy",
        state=state,
        entries=_normalize_tool_entries(result.entries),
        detail=result.message or result.error_kind or "",
        covered_files=tuple(source_files) if state in {"ok", "empty"} else (),
    )



def _run_batch_entries(
    tool: str,
    batch: list[str],
    run_invocation: Callable[[list[str]], CxxToolScanResult],
) -> tuple[list[CxxToolScanResult], bool]:
    batch_result = run_invocation(batch)
    if batch_result.is_success() or len(batch) == 1:
        return [batch_result], False
    entries = [batch_result]
    for filepath in batch:
        if _scan_deadline_exhausted():
            # Remaining retries/batches are not spawned; the one
            # deadline result replaces the failed batch as the
            # recorded failure (successful singles already appended
            # keep their entries and covered files).
            entries[0] = _scan_deadline_result(tool)
            return entries, True
        entries.append(run_invocation([filepath]))
    return entries, False


def _run_batched_invocations(
    tool: str,
    files: list[str],
    batch_size: int,
    run_invocation: Callable[[list[str]], CxxToolScanResult],
) -> CxxToolScanResult:
    results: list[CxxToolScanResult] = []
    deadline_recorded = False
    for idx in range(0, len(files), batch_size):
        if _scan_deadline_exhausted():
            if not deadline_recorded:
                results.append(_scan_deadline_result(tool))
                deadline_recorded = True
            break
        batch = files[idx : idx + batch_size]
        entries, hit_deadline = _run_batch_entries(tool, batch, run_invocation)
        results.extend(entries)
        if hit_deadline:
            deadline_recorded = True
    return _merge_tool_scan_results(tool, results)


def _run_clang_tidy(scan_root: Path, files: list[str]) -> CxxToolScanResult:
    if resolve_tool_path("clang-tidy", scan_root) is None:
        return CxxToolScanResult(tool="clang-tidy", state="missing_tool", entries=[])

    source_files = [
        filepath for filepath in files if Path(filepath).suffix.lower() in _SOURCE_SUFFIXES
    ]
    if not source_files:
        return CxxToolScanResult(tool="clang-tidy", state="empty", entries=[])
    return _run_batched_invocations(
        "clang-tidy",
        source_files,
        _CLANG_TIDY_BATCH_SIZE,
        lambda batch: _run_clang_tidy_invocation(scan_root, batch),
    )



def _run_cppcheck_invocation(scan_root: Path, files: list[str]) -> CxxToolScanResult:
    argv_tail = [
        "--template={file}:{line}:{severity}:{id}:{message}",
        "--enable=all",
        "--quiet",
        *_relative_tool_argv(files, scan_root),
    ]
    if os.name == "nt":
        result = run_tool_argv(
            "cppcheck", argv_tail, scan_root, _parse_cppcheck_output,
            capabilities=CPPCHECK_CAPABILITIES,
        )
    else:
        result = run_tool_result(
            shlex.join(["cppcheck", *argv_tail]),
            scan_root,
            _parse_cppcheck_output,
            capabilities=CPPCHECK_CAPABILITIES,
        )
    result = configuration_checked_result(result)
    state = _tool_result_state(result)
    return CxxToolScanResult(
        tool="cppcheck",
        state=state,
        entries=_normalize_tool_entries(result.entries),
        detail=result.message or result.error_kind or "",
        covered_files=tuple(files) if state in {"ok", "empty"} else (),
    )



def _run_cppcheck(scan_root: Path, files: list[str]) -> CxxToolScanResult:
    if resolve_tool_path("cppcheck", scan_root) is None:
        return CxxToolScanResult(tool="cppcheck", state="missing_tool", entries=[])

    if not files:
        return CxxToolScanResult(tool="cppcheck", state="empty", entries=[])
    return _run_batched_invocations(
        "cppcheck",
        files,
        _CPPCHECK_BATCH_SIZE,
        lambda batch: _run_cppcheck_invocation(scan_root, batch),
    )



def _dedupe_subject(detail: dict) -> str:
    kind = _detail_text(detail, "kind")
    check_id = _detail_text(detail, "check_id")
    content = _detail_text(detail, "content")
    text = f"{check_id} {content}".lower()

    subject: str | None = None
    if kind == "command_injection":
        subject = _command_injection_subject(text, check_id, content, kind)
    elif kind == "unsafe_c_string":
        subject = _unsafe_c_string_subject(text)
    elif kind == "insecure_random":
        subject = _insecure_random_subject(text)
    elif kind == "weak_crypto_hash":
        subject = _weak_crypto_subject(text)
    return subject or _fallback_dedupe_subject(check_id, content, kind)

