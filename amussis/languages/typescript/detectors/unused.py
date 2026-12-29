"""Unused declarations detection via tsc TS6133/TS6192.

Includes a Deno/edge-functions fallback where `tsc` cannot model URL-based imports.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess  # nosec B404
import sys
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    resolve_tool_path,
)
from amussis.base.discovery.paths import get_project_root, is_within
from amussis.base.discovery.source import find_ts_and_tsx_files
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize, print_table
from amussis.base.process_runner import run_bounded
from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.languages.typescript.detectors.unused_config import (
    declares_root_files,
    ensure_external_temp_base,
    ensure_path_outside_roots,
    extract_references,
    has_no_references,
    parse_show_config,
    run_wrapper_check,
)
from amussis.languages.typescript.detectors.unused_fallback import (
    _contains_deno_markers,
    _extract_import_names,
    _has_deno_import_syntax,
    _identifier_occurrences,
    detect_unused_fallback,
    should_use_deno_fallback,
)
from amussis.languages.typescript.detectors.unused_helpers import (
    _ensure_complete_result,
    _located_diagnostics,
    _project_guard_roots,
    _raise_for_failed_check,
)
from amussis.languages.typescript.detectors.unused_source import (
    categorize_unused as _categorize_unused,
    find_tsconfigs as _find_tsconfigs,
)

TS6133_RE = re.compile(
    r"^(.+)\((\d+),(\d+)\): error TS6133: '(\S+)' is declared but its value is never read\."
)
TS6192_RE = re.compile(
    r"^(.+)\((\d+),(\d+)\): error TS6192: All imports in import declaration are unused\."
)
logger = logging.getLogger(__name__)

# tsc is project-installed code here (``node_modules/.bin/tsc`` wins, then
# ``npx --no-install tsc`` against the local install) and it interprets the
# project's tsconfig chain. Both capabilities are the operator consent an
# --untrusted-project scan needs before either tsc spawn below.
TSC_CAPABILITIES = ("executes_project_tool", "reads_project_config")

_detect_unused_fallback = detect_unused_fallback
_should_use_deno_fallback = should_use_deno_fallback


def _local_tsc_candidate(project_root: Path) -> Path | None:
    """Nearest ancestor's ``node_modules/.bin/tsc``, Windows shim first.

    On Windows npm installs ``tsc.CMD`` beside the extensionless POSIX
    launcher ``tsc``; preferring the extensionless file resolves a
    program ``CreateProcess`` cannot run (WinError 193), while the
    ``.CMD`` sibling is what the spawn shim wraps. Off Windows the
    extensionless script is the executable, so it stays first.
    """
    spellings = ["tsc.CMD", "tsc"] if os.name == "nt" else ["tsc"]
    for directory in (project_root, *project_root.parents):
        for spelling in spellings:
            candidate = directory / "node_modules" / ".bin" / spelling
            if candidate.is_file():
                return candidate
    return None


def _compiler_inside(
    candidate: Path, project_root: Path, allowed_root: Path | None
) -> bool:
    """True when *candidate*'s real path stays inside the allowed root.

    The allowed root defaults to *project_root*. An unresolvable root or
    candidate reads as outside: containment is never assumed.
    """
    root = allowed_root if allowed_root is not None else project_root
    try:
        resolved_root = Path(root).resolve(strict=True)
        resolved_candidate = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    return is_within(resolved_candidate, resolved_root)


def _tsc_prefix(
    project_root: Path, *, allowed_root: Path | None = None
) -> list[str]:
    """Resolve the compiler invocation.

    Order: local ``.bin/tsc``, ``npx --no-install tsc``, or bare ``tsc``.

    The project-local ``node_modules/.bin/tsc`` wins first only when its
    real path stays inside *allowed_root* (default: *project_root*): a
    compiler installed by an ancestor or an external referenced project
    is outside the tree this scan is allowed to execute and falls back to
    the PATH-resolved arms. Asking ``npx`` first could fetch and run an
    unpinned compiler from the registry, so the ``npx`` fallback carries
    ``--no-install``: npx considers only what is already installed
    locally and never downloads. Bare ``npx``/``tsc`` resolve outside
    *project_root*. The local arm is repo-local code the project itself
    installed — intentional trusted-code execution, like Cargo build
    scripts (see ``docs/reference/trust.md``); the bare-PATH arms never
    are.
    On Windows the local arm prefers the ``.bin/tsc.CMD`` sibling npm
    lays beside the extensionless POSIX launcher (the same hazard
    ``exec_resolution`` documents for PATH): ``CreateProcess`` cannot
    run the extensionless file (WinError 193), while the ``.CMD``
    sibling is exactly what the spawn shim wraps. Off Windows the
    extensionless script stays first.
    """
    local_tsc = _local_tsc_candidate(project_root)
    if local_tsc is not None and _compiler_inside(
        local_tsc, project_root, allowed_root
    ):
        return [str(local_tsc)]
    npx_path = resolve_tool_path("npx", project_root)
    if npx_path:
        return [npx_path, "--no-install", "tsc"]
    tsc_path = resolve_tool_path("tsc", project_root)
    if tsc_path:
        return [tsc_path]
    raise OSError("TypeScript compiler not found (npx/tsc)")


def _tsc_prefix_for(
    project_root: Path, allowed_root: Path | None
) -> list[str]:
    """Resolve the compiler, pinning *allowed_root* only when it narrows.

    ``_tsc_prefix`` already treats *project_root* as its allowed root, so
    an equal root is omitted; that keeps the plain single-argument call
    shape the compiler seam is stubbed with.
    """
    if allowed_root is None:
        return _tsc_prefix(project_root)
    try:
        narrows = (
            Path(allowed_root).resolve(strict=True)
            != Path(project_root).resolve(strict=True)
        )
    except (OSError, RuntimeError):
        narrows = True
    if not narrows:
        return _tsc_prefix(project_root)
    return _tsc_prefix(project_root, allowed_root=allowed_root)


def _run_tsc_unused_check(
    project_root: Path,
    tsconfig_path: Path,
    *,
    allowed_root: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the unused-symbol check for one project root.

    Prefers the nearest ancestor's `node_modules/.bin/tsc`, then
    `npx --no-install tsc`, then bare `tsc`. The local compiler is only
    used when it lives inside *allowed_root* (default: *project_root*).
    """
    refusal = tool_execution_refusal(TSC_CAPABILITIES)
    if refusal is not None:
        raise CommandError(refusal)
    guard_roots = (project_root, get_project_root())
    temp_base = ensure_external_temp_base(guard_roots)
    cmd = _tsc_prefix_for(project_root, allowed_root)

    with TemporaryDirectory(prefix="amussis-tsc-", dir=str(temp_base)) as scratch:
        ensure_path_outside_roots(
            Path(scratch), guard_roots, what="temporary build-info directory"
        )
        options = [
            "--noEmit",
            "--noUnusedLocals",
            "--noUnusedParameters",
            "--incremental",
            "--tsBuildInfoFile",
            str(Path(scratch) / "unused.tsbuildinfo"),
        ]
        full_cmd = [
            *cmd,
            "--project",
            str(tsconfig_path),
            "--pretty",
            "false",
            *options,
        ]
        # Bounded runner: direct argv (shim wrapping and env scrubbing
        # happen inside), per-stream caps, ambient scan deadline, and
        # process-tree termination on timeout. ``scan_root`` is the
        # project the compiler runs against, so Windows taskkill
        # resolves outside the scanned tree.
        return run_bounded(
            full_cmd,
            cwd=project_root,
            timeout=120,
            scan_root=project_root,
        )


def _show_config(
    project_root: Path,
    tsconfig_path: Path,
    *,
    allowed_root: Path | None = None,
) -> str | None:
    """Ask tsc to resolve JSONC/extends for one config, best effort.

    *allowed_root* bounds which local compiler may be executed; see
    :func:`_tsc_prefix`.
    """
    if tool_execution_refusal(TSC_CAPABILITIES) is not None:
        return None
    try:
        shown = run_bounded(
            [
                *_tsc_prefix_for(project_root, allowed_root),
                "--project",
                str(tsconfig_path),
                "--showConfig",
            ],
            cwd=project_root,
            timeout=120,
            scan_root=project_root,
        )
    except (subprocess.SubprocessError, OSError, UnsafeToolInvocationError):
        return None
    # A truncated config is not a resolved config: best effort already
    # degrades a failed --showConfig to no references, so a cut stream
    # takes the same path instead of feeding partial JSON downstream.
    if getattr(shown, "truncated", False):
        return None
    return getattr(shown, "stdout", "") or ""


def _should_run_direct_check(effective: dict[str, object] | None) -> bool:
    return (
        effective is None
        or has_no_references(effective)
        or not declares_root_files(effective)
    )


def _project_diagnostics(
    config: Path, scan_root: Path | None = None
) -> tuple[list[str], list[Path]]:
    """Run the unused-symbol check for *config* without writing inside its tree."""
    refusal = tool_execution_refusal(TSC_CAPABILITIES)
    if refusal is not None:
        raise CommandError(refusal)
    allowed_root = (scan_root or get_project_root()).resolve()
    guard_roots = _project_guard_roots(config, scan_root)
    temp_base = ensure_external_temp_base(guard_roots)
    shown = _show_config(config.parent, config, allowed_root=allowed_root)
    effective = parse_show_config(shown)
    # An out-of-root reference raises here, before any compiler runs for
    # this config: the wrapper extends the original config, so skipping the
    # reference silently would still let tsc follow it.
    references = extract_references(config, effective, allowed_root=allowed_root)
    # tsc's own program is the authority unless showConfig named a root file
    # set for a reference-bearing config: an unreadable effective config, a
    # config without references and a solution-style root (``files: []`` plus
    # references) all run the original project directly, so no file set is
    # ever guessed here. A wrapper exists only to compile a reference-bearing
    # root program whose referenced projects were never built.
    try:
        if _should_run_direct_check(effective):
            result = _run_tsc_unused_check(
                config.parent, config, allowed_root=allowed_root
            )
        else:
            assert effective is not None
            result = run_wrapper_check(
                config,
                effective,
                guard_roots=guard_roots,
                temp_base=temp_base,
                run_check=lambda project_dir, wrapper: _run_tsc_unused_check(
                    project_dir, wrapper, allowed_root=allowed_root
                ),
            )
    except CommandError:
        raise
    except (subprocess.SubprocessError, OSError, UnsafeToolInvocationError) as exc:
        raise CommandError(
            f"Cannot check unused declarations in TypeScript project {config}: {exc}"
        ) from exc
    # Truncated compiler output is an incomplete diagnostic set: the
    # located lines in the kept prefix would read as a measured subset
    # (or a clean zero), so fail through the same CommandError channel
    # as an invocation failure instead of extracting partial findings.
    _ensure_complete_result(result, config)
    lines = result.stdout.splitlines() + result.stderr.splitlines()
    located = _located_diagnostics(lines)
    # A compiler invocation that never ran the compiler — ``npx
    # --no-install tsc`` reporting it could not determine the executable,
    # a crashed shim, a nonzero exit with no output — produces no located
    # TS diagnostics at all. Filtering those lines to zero findings would
    # present an unread tree as a measured clean result, so fail through
    # the same CommandError channel as the missing-compiler (OSError) and
    # config-error branches above: the scan's phase isolation turns the
    # raise into the reduced-coverage record. A run that did produce
    # located diagnostics ran, whatever its exit code (tsc exits 1 when
    # it reports errors), so it keeps the extraction path below. The npm
    # marker arm is output-defined as well: an ``npx`` wrapper failure is
    # recognisable from its own error lines even on a result carrying no
    # usable returncode. A clean run (exit 0, no output, no diagnostics)
    # trips neither arm and stays a clean zero.
    _raise_for_failed_check(result, lines, located, config)
    return lines, references


def _parse_unused_diagnostic(line: str) -> tuple[str, int, int, str] | None:
    m = TS6133_RE.match(line)
    if m is not None:
        name = m.group(4)
        if name.startswith("_"):
            return None
        return m.group(1), int(m.group(2)), int(m.group(3)), name
    m2 = TS6192_RE.match(line)
    if m2 is None:
        return None
    return m2.group(1), int(m2.group(2)), int(m2.group(3)), "(entire import)"


def _collect_unused_entries(
    config: Path,
    lines: list[str],
    scan_files: set[Path],
    entries: dict[tuple[str, int, int, str], dict],
    category: str,
) -> None:
    for line in lines:
        parsed = _parse_unused_diagnostic(line)
        if parsed is None:
            continue
        filepath, lineno, col, name = parsed
        full = (config.parent / filepath).resolve()
        if full not in scan_files:
            continue
        rel_path = rel(full)
        cat = _categorize_unused(rel_path, lineno)
        if category != "all" and cat != category:
            continue
        entries[(rel_path, lineno, col, name)] = {
            "file": rel_path,
            "line": lineno,
            "col": col,
            "name": name,
            "category": cat,
        }


def detect_unused(path: Path, category: str = "all") -> tuple[list[dict], int]:
    ts_files = find_ts_and_tsx_files(path)
    total_files = len(ts_files)
    if not ts_files:
        return [], 0
    if _should_use_deno_fallback(path, ts_files):
        return _detect_unused_fallback(path, category)

    configs = _find_tsconfigs(ts_files)
    if not configs:
        logger.warning(
            "No TypeScript project configuration found; using source-based unused detection"
        )
        return _detect_unused_fallback(path, category)

    scan_files = {Path(resolve_path(filepath)) for filepath in ts_files}
    entries: dict[tuple[str, int, int, str], dict] = {}
    checked: set[Path] = set()
    while configs:
        config = configs.pop(0).resolve()
        if config in checked:
            continue
        checked.add(config)
        lines, references = _project_diagnostics(config, path)
        configs.extend(references)
        _collect_unused_entries(config, lines, scan_files, entries, category)
    return list(entries.values()), total_files


def _print_unused_mode(path: Path) -> None:
    if _should_use_deno_fallback(path, find_ts_and_tsx_files(path)):
        print(
            colorize(
                "Deno/edge TypeScript context detected — using source-based unused scan",
                "dim",
            ),
            file=sys.stderr,
        )
    else:
        print(
            colorize("Running tsc... (this may take a moment)", "dim"), file=sys.stderr
        )


def _category_counts(entries: list[dict]) -> dict[str, int]:
    by_cat: dict[str, int] = defaultdict(int)
    for entry in entries:
        by_cat[entry["category"]] += 1
    return by_cat


def _unused_table_rows(entries: list[dict], top: int) -> list[list[str]]:
    by_file: dict[str, list] = defaultdict(list)
    for entry in entries:
        by_file[entry["file"]].append(entry)
    sorted_files = sorted(by_file.items(), key=lambda item: -len(item[1]))
    rows: list[list[str]] = []
    for filepath, file_entries in sorted_files[:top]:
        names = ", ".join(entry["name"] for entry in file_entries[:5])
        if len(file_entries) > 5:
            names += f", ... (+{len(file_entries) - 5})"
        rows.append([rel(filepath), str(len(file_entries)), names])
    return rows


def cmd_unused(args: argparse.Namespace) -> None:
    path = Path(args.path)
    _print_unused_mode(path)

    entries, _ = detect_unused(path, args.category)
    if args.json:
        print(json.dumps({"count": len(entries), "entries": entries}, indent=2))
        return

    if not entries:
        print(colorize("No unused declarations found.", "green"))
        return

    by_cat = _category_counts(entries)
    file_count = len({entry["file"] for entry in entries})
    print(
        colorize(
            f"\nUnused declarations: {len(entries)} across {file_count} files\n",
            "bold",
        )
    )

    print(colorize("By category:", "cyan"))
    for cat, count in sorted(by_cat.items(), key=lambda item: -item[1]):
        print(f"  {cat}: {count}")
    print()

    print(colorize("Top files:", "cyan"))
    rows = _unused_table_rows(entries, args.top)
    print_table(["File", "Count", "Names"], rows, [55, 6, 50])


__all__ = [
    "TS6133_RE",
    "TS6192_RE",
    "_categorize_unused",
    "_contains_deno_markers",
    "_detect_unused_fallback",
    "_extract_import_names",
    "_has_deno_import_syntax",
    "_identifier_occurrences",
    "_should_use_deno_fallback",
    "cmd_unused",
    "detect_unused",
]
