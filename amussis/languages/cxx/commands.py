"""C/C++ detect command registry."""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from amussis.base.discovery.file_paths import rel
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize, print_table
from amussis.languages._framework.commands.base import (
    make_cmd_complexity,
    make_cmd_large,
)
from amussis.languages._framework.commands.registry import (
    build_standard_detect_registry,
    compose_detect_registry,
    make_cmd_cycles,
    make_cmd_deps,
    make_cmd_dupes,
    make_cmd_orphaned,
)
from amussis.languages._framework.generic_parts.parsers import PARSERS
from amussis.languages._framework.generic_parts.tool_runner import (
    ToolRunResult,
    run_tool_result,
)
from amussis.languages.cxx._helpers import build_cxx_dep_graph
from amussis.languages.cxx.detectors.security_tools import (
    CLANG_TIDY_CAPABILITIES,
    CPPCHECK_CAPABILITIES,
)
from amussis.languages.cxx.compile_commands import load_compile_commands
from amussis.languages.cxx.extractors import CXX_EXTENSIONS, CXX_SOURCE_EXTENSIONS, extract_all_cxx_functions, find_cxx_files
from amussis.languages.cxx.phases import CXX_COMPLEXITY_SIGNALS
from amussis.languages.cxx.tool_argv import run_tool_argv

cmd_large = make_cmd_large(
    find_cxx_files,
    default_threshold=500,
    module_name=__name__,
)
cmd_complexity = make_cmd_complexity(
    find_cxx_files,
    CXX_COMPLEXITY_SIGNALS,
    default_threshold=15,
    module_name=__name__,
)
cmd_deps = make_cmd_deps(
    build_dep_graph_fn=build_cxx_dep_graph,
    empty_message="No C/C++ dependencies detected.",
    import_count_label="Includes",
    top_imports_label="Top includes",
    module_name=__name__,
)
cmd_cycles = make_cmd_cycles(build_dep_graph_fn=build_cxx_dep_graph, module_name=__name__)
cmd_orphaned = make_cmd_orphaned(
    build_dep_graph_fn=build_cxx_dep_graph,
    extensions=CXX_EXTENSIONS,
    extra_entry_patterns=["/main.c", "/main.cc", "/main.cpp", "/main.cxx"],
    extra_barrel_names=set(),
    module_name=__name__,
)
cmd_dupes = make_cmd_dupes(
    extract_functions_fn=extract_all_cxx_functions,
    module_name=__name__,
)


def _refusal_detail_and_advice(
    label: str, kind: str, result: ToolRunResult
) -> tuple[str, str]:
    if kind == "tool_not_found":
        return (
            f"`{label}` is not installed (nothing named `{label}` is on PATH)",
            f"install {label}, then re-run",
        )
    if kind == "tool_configuration":
        return (
            result.message or "the tool was not given what it needs",
            "the tool was not given what it needs to check this tree",
        )
    return (
        result.message or "the tool produced no detail",
        f"see the message above; {label} did not finish",
    )


def _tool_refusal_message(label: str, result: ToolRunResult) -> str:
    """Explain a failed tool run so it cannot be read as a clean result."""
    kind = result.error_kind or "error"
    detail, advice = _refusal_detail_and_advice(label, kind, result)
    message = (
        f"{label} did not run to completion ({kind}): {detail}\n"
        f"  This is NOT a clean result: {advice}."
    )
    if result.entries:
        count = len(result.entries)
        if count == 1:
            noun, verb = "finding", "comes"
        else:
            noun, verb = "findings", "come"
        message += (
            f"\n  The {count} parsed {noun} above "
            f"{verb} from the incomplete run."
        )
    return message

def _refusal_if_nonzero_exit(result: ToolRunResult) -> ToolRunResult:
    """Treat a tool that exited non-zero on its own as a refusal.

    `run_tool_result` keeps ``status="ok"`` whenever diagnostics parse, so a
    tool that failed *after* printing some -- `clang-tidy` exits 1 on compiler
    errors, which stop the checks it had left to run -- would print its findings
    and exit 0. The findings are real and stay displayed; the exit status must
    not claim the check passed.
    """
    if result.status == "error" or result.returncode in (0, None):
        return result
    count = len(result.entries)
    return replace(
        result,
        status="error",
        error_kind="tool_failed",
        message=(
            f"the tool exited with code {result.returncode}"
            + (f" after printing {count} diagnostics" if count else "")
        ),
    )

def _emit_tool_entries(args, *, label: str, result: ToolRunResult) -> None:
    """Print a tool result, refusing on the error channel when it did not run.

    A yellow line on stdout exited 0, so `--lang cxx detect <tool>` read as a
    passing check to every caller that looks at the exit status. Findings parsed
    from an incomplete run are still shown (they are real), but the refusal
    travels on stderr with a non-zero exit.
    """
    result = _refusal_if_nonzero_exit(result)
    failed = result.status == "error"
    as_json = bool(getattr(args, "json", False))
    if as_json:
        payload = {
            "count": len(result.entries),
            "entries": result.entries,
            "status": result.status,
            "error_kind": result.error_kind,
        }
        if failed:
            payload["message"] = result.message
        print(json.dumps(payload, indent=2))
        if failed:
            raise CommandError(
                _tool_refusal_message(label, result), document_emitted=True
            )
        return

    if result.entries:
        print(colorize(f"\n{label}: {len(result.entries)} findings\n", "bold"))
        top = getattr(args, "top", 20)
        rows = [
            [rel(entry["file"]), str(entry["line"]), entry["message"]]
            for entry in result.entries[:top]
        ]
        print_table(["File", "Line", "Message"], rows, [60, 6, 70])
    elif not failed:
        print(colorize(f"\nNo {label} findings.", "green"))
        return
    if failed:
        raise CommandError(_tool_refusal_message(label, result))


_COMPILATION_DATABASE_NAMES = ("compile_commands.json", "compile_flags.txt")

def _find_compilation_database(scan_root: Path) -> Path | None:
    """Locate the database clang-tidy's `-p .` would load.

    `autoDetectFromDirectory` walks the given directory and then its parents
    looking for these two names, so a database above the scan root configures
    the run and must not be reported as missing.
    """
    root = scan_root.resolve()
    for directory in (root, *root.parents):
        for name in _COMPILATION_DATABASE_NAMES:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None

def _uncovered_sources(database: Path, files: list[str]) -> list[str]:
    """Scanned sources the database has no compile command for.

    With an explicit `-p` database, clang-tidy skips a source that has no entry
    ("Skipping <file>. Compile command not found") instead of falling back to
    default flags, so every such file is left unanalysed while the run still
    exits 0. `compile_flags.txt` is a fixed database that clang applies to every
    unit, so it covers all of them by construction.
    """
    if database.name != "compile_commands.json":
        return []
    listed = {
        os.path.normcase(str(Path(command.source).resolve()))
        for command in load_compile_commands(database.parent)
    }
    return [
        filepath
        for filepath in files
        if os.path.normcase(str(Path(filepath).resolve())) not in listed
    ]

def _unconfigured_reason(scan_root: Path, files: list[str]) -> str | None:
    """Explain what a clang-tidy run could not analyse, or return ``None``.

    Decided from the filesystem rather than the tool's output: clang-tidy
    writes "no compilation database" notices to stderr but its parse errors to
    stdout, and `run_tool_result` parses stdout alone when it has content, so an
    unconfigured run full of ``'string' file not found`` errors looks like a
    successful run with findings.
    """
    database = _find_compilation_database(scan_root)
    if database is None:
        return (
            "no compilation database was found: neither compile_commands.json nor "
            "compile_flags.txt exists at the scan root or any directory above it, "
            "so `-p .` ran without the include paths and macro definitions this "
            "code needs (generate one with "
            "`cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON`, then copy "
            "compile_commands.json to the scan root)"
        )
    uncovered = _uncovered_sources(database, files)
    if not uncovered:
        return None
    if len(uncovered) == len(files):
        return (
            f"{rel(str(database))} lists no compile command for any scanned "
            "source, so clang-tidy skipped every file (regenerate it after adding "
            "those sources)"
        )
    named = ", ".join(rel(filepath) for filepath in uncovered[:3])
    more = f" and {len(uncovered) - 3} more" if len(uncovered) > 3 else ""
    pronoun = "it" if len(uncovered) == 1 else "them"
    return (
        f"{rel(str(database))} has no compile command for {len(uncovered)} of "
        f"{len(files)} scanned sources ({named}{more}), so clang-tidy skipped "
        f"{pronoun} and left {pronoun} unanalysed "
        "(regenerate the database after adding those sources)"
    )

def cmd_cppcheck(args) -> None:
    argv_tail = [
        "--template={file}:{line}: {severity}: {message}",
        "--enable=all",
        "--quiet",
        ".",
    ]
    if os.name == "nt":
        result = run_tool_argv(
            "cppcheck", argv_tail, Path(args.path), PARSERS["gnu"],
            capabilities=CPPCHECK_CAPABILITIES,
        )
    else:
        result = run_tool_result(
            shlex.join(["cppcheck", *argv_tail]),
            Path(args.path),
            PARSERS["gnu"],
            capabilities=CPPCHECK_CAPABILITIES,
        )
    _emit_tool_entries(args, label="cppcheck", result=result)


def cmd_clang_tidy(args) -> None:
    scan_root = Path(args.path)
    files = [
        filepath
        for filepath in find_cxx_files(scan_root)
        if Path(filepath).suffix.lower() in set(CXX_SOURCE_EXTENSIONS)
    ]
    if not files:
        _emit_tool_entries(
            args, label="clang-tidy", result=ToolRunResult(entries=[], status="empty")
        )
        return

    argv_tail = [
        "-p", ".", "--quiet",
        *(
            str(Path(filepath).resolve().relative_to(scan_root.resolve())).replace("\\", "/")
            for filepath in files
        ),
    ]
    if os.name == "nt":
        result = run_tool_argv(
            "clang-tidy", argv_tail, scan_root, PARSERS["gnu"],
            capabilities=CLANG_TIDY_CAPABILITIES,
        )
    else:
        result = run_tool_result(
            shlex.join(["clang-tidy", *argv_tail]),
            scan_root,
            PARSERS["gnu"],
            capabilities=CLANG_TIDY_CAPABILITIES,
        )
    if result.status != "error":
        reason = _unconfigured_reason(scan_root, files)
        if reason is not None:
            result = ToolRunResult(
                entries=result.entries,
                status="error",
                error_kind="tool_configuration",
                message=reason,
                returncode=result.returncode,
            )
    _emit_tool_entries(args, label="clang-tidy", result=result)


def get_detect_commands() -> dict[str, Callable[..., None]]:
    """Return the canonical detect command registry for C/C++."""
    return compose_detect_registry(
        base_registry=build_standard_detect_registry(
            cmd_deps=cmd_deps,
            cmd_cycles=cmd_cycles,
            cmd_orphaned=cmd_orphaned,
            cmd_dupes=cmd_dupes,
            cmd_large=cmd_large,
            cmd_complexity=cmd_complexity,
        ),
        extra_registry={
            "cppcheck": cmd_cppcheck,
            "clang_tidy": cmd_clang_tidy,
        },
    )
