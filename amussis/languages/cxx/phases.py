"""C/C++ detector phase runners."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import tempfile

from amussis.base.output.terminal import log
from amussis.base.runtime_state import current_runtime_context
from amussis.engine.detectors.base import ComplexitySignal
from amussis.engine.contracts.issues import make_issue
from amussis.languages._framework.base.shared_phases import (
    run_coupling_phase,
    run_structural_phase,
 )
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.generic_parts.parsers import PARSERS
from amussis.languages._framework.generic_parts.tool_factories import _record_tool_failure_coverage
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult, run_tool_result
from amussis.languages.cxx._helpers import build_cxx_dep_graph
from amussis.languages.cxx.detectors.security_tools import CPPCHECK_CAPABILITIES
from amussis.languages.cxx.extractors import (
    CXX_EXTENSIONS,
    CXX_HEADER_EXTENSIONS,
    find_cxx_files,
)
from amussis.languages.cxx.tool_argv import run_tool_argv, tool_path_arg
from amussis.state_io import Issue

CXX_COMPLEXITY_SIGNALS = [
    ComplexitySignal("includes", r"(?m)^\s*#include\s+", weight=1, threshold=20),
    ComplexitySignal("TODOs", r"(?m)//\s*(?:TODO|FIXME|HACK|XXX)", weight=2, threshold=0),
    ComplexitySignal(
        "types",
        r"(?m)^\s*(?:class|struct|enum)\s+[A-Za-z_]\w*",
        weight=2,
        threshold=6,
    ),
    ComplexitySignal("namespaces", r"(?m)^\s*namespace\s+[A-Za-z_]\w*", weight=1, threshold=4),
]


_CPPCHECK_BATCH_SIZE = 25
_CPPCHECK_SMELL_ID = "cppcheck_issue"
_CPPCHECK_ARGV_PREFIX = [
    "--template={file}:{line}: {severity}: {message}",
    "--enable=all",
    "--check-level=exhaustive",
    "--inline-suppr",
    "--language=c++",
    "--std=c++17",
    "--suppress=missingIncludeSystem",
    "--quiet",
]


def _cppcheck_file_argv(files: list[str]) -> list[str]:
    return [tool_path_arg(filepath) for filepath in files]


def _cppcheck_include_argv(files: list[str], extra_dirs: list[str] | None = None) -> list[str]:
    include_dirs = sorted(
        {
            str(Path(filepath.replace('\\', '/')).parent)
            for filepath in files
            if Path(filepath).suffix in CXX_HEADER_EXTENSIONS
        }
    )
    if extra_dirs:
        include_dirs = sorted(set(include_dirs) | set(extra_dirs))
    return [f"-I{include_dir}" for include_dir in include_dirs]


def _compile_db_include_dirs(scan_root: Path, files: list[str]) -> list[str]:
    """Return include dirs the project's own compile database records for scanned files.

    C++ projects routinely include headers that live outside the scanned tree
    (vendored or sibling-package sources).  compile_commands.json records the
    real -I paths the project's build uses, so harvesting them lets cppcheck
    resolve those headers instead of emitting missingInclude noise.
    """
    database = scan_root / "compile_commands.json"
    if not database.is_file():
        return []
    try:
        entries = json.loads(database.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(entries, list):
        return []
    wanted = {Path(filepath.replace("\\", "/")).name for filepath in files}
    include_dirs: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        entry_file = str(entry.get("file", "")).replace("\\", "/")
        if Path(entry_file).name not in wanted:
            continue
        arguments = entry.get("arguments")
        if isinstance(arguments, list):
            tokens = [str(token) for token in arguments]
        else:
            tokens = shlex.split(str(entry.get("command", "")))
        for idx, token in enumerate(tokens):
            if token == "-I" and idx + 1 < len(tokens):
                include_dirs.add(tokens[idx + 1])
            elif token.startswith("-I") and len(token) > 2:
                include_dirs.add(token[2:])
    return sorted(include_dirs)


def _scan_deadline_exhausted() -> bool:
    remaining = current_runtime_context().remaining_child_process_seconds()
    return remaining is not None and remaining <= 0


def _scan_deadline_failure() -> ToolRunResult:
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="tool_timeout",
        message="scan child-process deadline exhausted before cppcheck",
    )


def _run_cppcheck_batch(scan_root: Path, files: list[str], include_argv: list[str]):
    argv_tail = [*_CPPCHECK_ARGV_PREFIX, *include_argv, *_cppcheck_file_argv(files)]
    # Windows: cmd.exe cannot parse the POSIX single-quoted string the
    # POSIX route builds, so a metacharacter in a repo filename would
    # become a shell operator. Spawn the literal argv list there.
    if os.name == "nt":
        return run_tool_argv(
            "cppcheck", argv_tail, scan_root, PARSERS["gnu"],
            capabilities=CPPCHECK_CAPABILITIES,
        )
    return run_tool_result(
        shlex.join(["cppcheck", *argv_tail]),
        scan_root,
        PARSERS["gnu"],
        capabilities=CPPCHECK_CAPABILITIES,
    )


def _is_unused_function(entry: dict) -> bool:
    fields = entry["message"].split(": ", 2)
    return len(fields) == 3 and fields[1] == "unusedFunction"


def _run_cppcheck_whole_program(scan_root: Path, files: list[str]):
    try:
        with tempfile.TemporaryDirectory(prefix="amussis-cppcheck-") as temporary:
            database = Path(temporary) / "compile_commands.json"
            database.write_text(json.dumps([
                {"directory": str(scan_root.resolve()), "file": str((scan_root / file).resolve()),
                 "arguments": ["cc", "-x", "c" if Path(file).suffix.lower() == ".c" else "c++",
                               "-c", str((scan_root / file).resolve())]}
                for file in files
            ]), encoding="utf-8")
            argv_tail = [
                "--template={file}:{line}: {severity}: {id}: {message}",
                "--enable=unusedFunction,information",
                "--quiet",
                f"--project={database}",
            ]
            if os.name == "nt":
                return run_tool_argv(
                    "cppcheck", argv_tail, scan_root, PARSERS["gnu"],
                    capabilities=CPPCHECK_CAPABILITIES,
                )
            return run_tool_result(
                shlex.join(["cppcheck", *argv_tail]),
                scan_root, PARSERS["gnu"],
                capabilities=CPPCHECK_CAPABILITIES,
            )
    except OSError as error:
        return ToolRunResult(
            entries=[], status="error", error_kind="tool_io_error", message=str(error)
        )


def _is_header_unused_diagnostic(entry: dict) -> bool:
    filepath = str(entry.get("file", ""))
    message = str(entry.get("message", ""))
    return Path(filepath).suffix in CXX_HEADER_EXTENSIONS and " is never used" in message


def _is_information_record(entry: dict) -> bool:
    """Classify cppcheck ``information`` records as non-actionable.

    The information category carries project-level notes (missing include
    paths, checker reports, normalization notices) rather than per-line
    source diagnostics, so they must not surface as findings.
    """
    return str(entry.get("message", "")).startswith("information: ")


def _cppcheck_scope_files(files: list[str]) -> list[str]:
    """Files cppcheck actually analyzes: C/C++ sources and headers.

    cppcheck reports project-level diagnostics and checks headers included
    from translation units; its native file scope is the source set.
    """
    return [f for f in files if Path(f).suffix.lower() in CXX_EXTENSIONS]


def phase_cppcheck_issue(
    path: Path,
    lang: LangRuntimeContract,
 ) -> tuple[list[Issue], dict[str, int]]:
    """Run cppcheck in batches with per-file retry on timeout/error."""
    files = find_cxx_files(path)
    if not files:
        return [], {}
    zone_map = getattr(lang, "zone_map", None)
    if zone_map is not None:
        from amussis.engine.contracts.zones import EXCLUDED_ZONE_VALUES

        def _scored(filepath: str) -> bool:
            zone = getattr(zone_map.get(filepath), "value", zone_map.get(filepath))
            return str(zone) not in EXCLUDED_ZONE_VALUES
        scope_files = _cppcheck_scope_files([f for f in files if _scored(f)])
        if not scope_files:
            return [], {}
        files = scope_files
    else:
        files = _cppcheck_scope_files(files)
    include_argv = _cppcheck_include_argv(files, _compile_db_include_dirs(path, files))
    entries: list[dict] = []
    failure_result = _scan_deadline_failure() if _scan_deadline_exhausted() else None
    for idx in range(0, len(files), _CPPCHECK_BATCH_SIZE):
        if _scan_deadline_exhausted():
            if failure_result is None:
                failure_result = _scan_deadline_failure()
            break
        batch = files[idx : idx + _CPPCHECK_BATCH_SIZE]
        batch_result = _run_cppcheck_batch(path, batch, include_argv)
        if batch_result.status != "error" or len(batch) == 1:
            entries.extend(batch_result.entries)
            if batch_result.status == "error" and failure_result is None:
                failure_result = batch_result
            continue

        if _scan_deadline_exhausted():
            if failure_result is None:
                failure_result = batch_result
            continue
        recovered = True
        for filepath in batch:
            if _scan_deadline_exhausted():
                recovered = False
                if failure_result is None:
                    failure_result = batch_result
                break
            single_result = _run_cppcheck_batch(path, [filepath], include_argv)
            if single_result.status == "error":
                recovered = False
                if failure_result is None:
                    failure_result = single_result
                continue
            entries.extend(single_result.entries)
        if not recovered and failure_result is None:
            failure_result = batch_result

    if _scan_deadline_exhausted() and failure_result is None and entries:
        failure_result = _scan_deadline_failure()
    if any(_is_unused_function(entry) for entry in entries):
        # Per-file unusedFunction hits are provisional until the
        # whole-program run confirms them; drop them unconditionally
        # here so a skipped whole-program run (deadline) cannot emit
        # unconfirmed diagnostics.
        entries = [entry for entry in entries if not _is_unused_function(entry)]
        if not _scan_deadline_exhausted():
            whole = _run_cppcheck_whole_program(path, files)
            configuration_ids = {"missingInclude", "missingIncludeSystem", "syntaxError", "unknownMacro", "preprocessorErrorDirective"}
            incomplete = any(
                len(fields := entry["message"].split(": ", 2)) == 3 and fields[1] in configuration_ids
                for entry in whole.entries
            )
            if whole.status == "error" or incomplete:
                if failure_result is None:
                    failure_result = whole if whole.status == "error" else ToolRunResult(
                        entries=[], status="error", error_kind="tool_configuration",
                        message="Whole-program unused-function analysis has configuration/parser notices",
                    )
            else:
                entries.extend(entry for entry in whole.entries if _is_unused_function(entry))

    if failure_result is not None:
        _record_tool_failure_coverage(
            lang,
            detector=_CPPCHECK_SMELL_ID,
            label="cppcheck",
            result=failure_result,
        )

    entries = [
        entry
        for entry in entries
        if not _is_header_unused_diagnostic(entry) and not _is_information_record(entry)
    ]
    potential = len(files)
    if failure_result is not None:
        if not entries:
            return [], {}
        return _cppcheck_issues(entries), {_CPPCHECK_SMELL_ID: potential}
    if not entries:
        if potential <= 0:
            return [], {}
        return [], {_CPPCHECK_SMELL_ID: potential}

    return _cppcheck_issues(entries), {_CPPCHECK_SMELL_ID: potential}


def _cppcheck_issues(entries: list[dict]) -> list[Issue]:
    return [
        make_issue(
            _CPPCHECK_SMELL_ID,
            entry["file"],
            f"{_CPPCHECK_SMELL_ID}::{hashlib.md5(entry['message'].encode('utf-8'), usedforsecurity=False).hexdigest()[:8]}",
            tier=2,
            confidence="medium",
            summary=entry["message"],
            detail={"line": entry["line"]},
        )
        for entry in entries
    ]


def phase_structural(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Run structural analysis for C/C++ files."""
    return run_structural_phase(
        path,
        lang,
        complexity_signals=CXX_COMPLEXITY_SIGNALS,
        log_fn=log,
    )


def phase_coupling(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Run graph-backed coupling analysis for C/C++ files."""
    return run_coupling_phase(
        path,
        lang,
        build_dep_graph_fn=build_cxx_dep_graph,
        log_fn=log,
    )
