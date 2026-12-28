"""Mixed concerns detection (UI + data fetching + transforms in one file)."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel

from amussis.base.discovery.source import find_tsx_files
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize, print_table
from amussis.languages._framework.commands._shared import emit_json_envelope
from amussis.languages.typescript.detectors.io import resolve_typescript_source

logger = logging.getLogger(__name__)


def _read_tsx_candidate(filepath: str) -> str | None:
    try:
        return resolve_typescript_source(filepath).read_text()
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(
            logger, f"read TSX concern candidate {filepath}", exc
        )
        return None


def _concerns_for_content(content: str) -> list[str]:
    concerns: list[str] = []
    if re.search(r"return\s*\(?\s*<", content):
        concerns.append("jsx_rendering")
    if re.search(r"useQuery|useMutation|supabase\.|fetch\(|axios", content):
        concerns.append("data_fetching")
    if re.search(r"supabase\.\w+\.\w+\.\w+", content):
        concerns.append("direct_supabase")
    transform_patterns = len(
        re.findall(r"\.(map|filter|reduce|sort|flatMap)\s*\(", content)
    )
    if transform_patterns >= 3:
        concerns.append(f"data_transforms({transform_patterns})")
    handler_count = len(re.findall(r"(?:const|function)\s+handle\w+", content))
    if handler_count >= 5:
        concerns.append(f"handlers({handler_count})")
    return concerns


def detect_mixed_concerns(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Find files that mix UI rendering with data fetching, state management, and business logic.

    Heuristic: a .tsx file that has both JSX returns AND direct API/supabase calls
    or both UI components AND heavy data transformation.

    Returns (entries, total_files_checked).
    """
    files = find_tsx_files(path)
    entries = []
    for filepath in files:
        content = _read_tsx_candidate(filepath)
        if content is None:
            continue
        loc = len(content.splitlines())
        if loc < 100:
            continue
        concerns = _concerns_for_content(content)
        if len(concerns) >= 3:
            entries.append(
                {
                    "file": filepath,
                    "loc": loc,
                    "concerns": concerns,
                    "concern_count": len(concerns),
                }
            )
    return sorted(entries, key=lambda e: -e["concern_count"]), len(files)


def cmd_concerns(args: Any) -> None:
    entries, _ = detect_mixed_concerns(Path(args.path))
    if emit_json_envelope(args, entries):
        return
    if not entries:
        print(colorize("No mixed-concern files found.", "green"))
        return
    print(colorize(f"\nMixed concerns: {len(entries)} files\n", "bold"))
    rows = []
    for e in entries[: args.top]:
        rows.append([rel(e["file"]), str(e["loc"]), ", ".join(e["concerns"])])
    print_table(["File", "LOC", "Concerns"], rows, [55, 5, 50])
