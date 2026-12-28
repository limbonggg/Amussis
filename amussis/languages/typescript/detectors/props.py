"""Bloated prop interface detection (>14 props = prop drilling signal)."""

from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path

from amussis.base.discovery.file_paths import rel

from amussis.base.discovery.source import find_ts_and_tsx_files
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize, print_table
from amussis.base.discovery.paths import get_project_root
from amussis.languages._framework.commands._shared import emit_json_envelope

logger = logging.getLogger(__name__)

_BLOAT_SUFFIXES = r"(?:Props|Context|ContextValue|ContextType|State|StateValue)\w*"
_INTERFACE_RE = re.compile(
    rf"(?:export\s+)?(?:interface|type)\s+(\w+{_BLOAT_SUFFIXES})\s*(?:=\s*)?{{",
    re.MULTILINE,
)


def _interface_file_path(filepath: str) -> Path:
    path = Path(filepath)
    if path.is_absolute():
        return path
    return get_project_root() / filepath


def _is_prop_line(line: str) -> bool:
    if not line or line == "}":
        return False
    return not line.startswith(("//", "*", "/**"))


def _line_at(content: str, pos: int) -> str:
    line_start = pos + 1
    line_end = content.find("\n", line_start)
    if line_end == -1:
        line_end = len(content)
    return content[line_start:line_end].strip()


def _is_top_level_line_break(ch: str, brace_depth: int) -> bool:
    return ch == "\n" and brace_depth == 1


def _count_interface_props(content: str, start: int) -> int:
    brace_depth = 1
    pos = start
    prop_count = 0
    while pos < len(content) and brace_depth > 0:
        ch = content[pos]
        if _is_top_level_line_break(ch, brace_depth):
            if _is_prop_line(_line_at(content, pos)):
                prop_count += 1
        elif ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth -= 1
        pos += 1
    return prop_count


def _interface_kind(name: str) -> str:
    if "Context" in name:
        return "context"
    if "State" in name:
        return "state"
    return "props"


def _interface_entries(
    filepath: str,
    content: str,
    threshold: int,
) -> tuple[list[dict], int]:
    entries: list[dict] = []
    total_interfaces = 0
    for match in _INTERFACE_RE.finditer(content):
        total_interfaces += 1
        name = match.group(1)
        prop_count = _count_interface_props(content, match.end())
        if prop_count > threshold:
            entries.append(
                {
                    "file": filepath,
                    "interface": name,
                    "prop_count": prop_count,
                    "line": content[: match.start()].count("\n") + 1,
                    "kind": _interface_kind(name),
                }
            )
    return entries, total_interfaces


def detect_prop_interface_bloat(
    path: Path, *, threshold: int = 14
) -> tuple[list[dict], int]:
    """Find interfaces/types with >threshold properties — signals need for composition or context.

    Returns (entries, total_interfaces_checked).
    """
    entries = []
    total_interfaces = 0
    for filepath in find_ts_and_tsx_files(path):
        try:
            content = _interface_file_path(filepath).read_text()
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(
                logger, f"read TypeScript interface file {filepath}", exc
            )
            continue
        file_entries, file_total = _interface_entries(
            filepath, content, threshold
        )
        entries.extend(file_entries)
        total_interfaces += file_total
    return sorted(entries, key=lambda e: -e["prop_count"]), total_interfaces


def cmd_props(args: argparse.Namespace) -> None:
    entries, _ = detect_prop_interface_bloat(Path(args.path))
    if emit_json_envelope(args, entries):
        return
    if not entries:
        print(colorize("No bloated prop interfaces found.", "green"))
        return
    print(colorize(f"\nBloated prop interfaces (>14 props): {len(entries)}\n", "bold"))
    rows = []
    for e in entries[: args.top]:
        rows.append(
            [e["interface"], rel(e["file"]), str(e["prop_count"]), str(e["line"])]
        )
    print_table(["Interface", "File", "Props", "Line"], rows, [35, 50, 6, 6])
