"""Tagged console.log('[Tag]') detection.

Catches:
- Direct tags: console.log('[Tag] ...')
- Emoji-prefixed tags: console.log('🔍 [Tag] ...')
- Template-literal tags: console.log(`${TAG_VAR} ...`) where TAG_VAR = '[Tag]'
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.base.discovery.source import find_ts_and_tsx_files
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize, print_table
from amussis.base.search.grep import grep_files
from amussis.languages._framework.commands._shared import emit_json_envelope
from amussis.languages.typescript.detectors.contracts import DetectorResult

logger = logging.getLogger(__name__)


TAG_EXTRACT_RE = re.compile(r"\[([^\]]+)\]")

_PAT1 = r"console\.(log|warn|info|debug)\s*\(\s*['\"`].{0,4}\["
_PAT2 = r"console\.(log|warn|info|debug)\s*\(\s*`\$\{\w*(TAG|DEBUG|LOG)\w*\}"


def detect_logs_result(path: Path) -> DetectorResult[dict]:
    """Detect tagged logs with explicit population semantics."""
    ts_files = find_ts_and_tsx_files(path)
    total_files = len(ts_files)

    hits1 = grep_files(_PAT1, ts_files)
    hits2 = grep_files(_PAT2, ts_files, flags=re.IGNORECASE)

    seen: set[tuple[str, int]] = set()
    entries = []
    for filepath, lineno, content in hits1 + hits2:
        key = (filepath, lineno)
        if key in seen:
            continue
        seen.add(key)
        tag_match = TAG_EXTRACT_RE.search(content)
        tag = tag_match.group(1) if tag_match else "unknown"
        entries.append(
            {"file": filepath, "line": lineno, "tag": tag, "content": content.strip()}
        )

    return DetectorResult(entries=entries, population_kind="files", population_size=total_files)


def _entries_by_file(entries: list[dict]) -> dict[str, list]:
    by_file: dict[str, list] = defaultdict(list)
    for entry in entries:
        by_file[entry["file"]].append(entry)
    return by_file


def _entry_counts_by_tag(entries: list[dict]) -> dict[str, int]:
    by_tag: dict[str, int] = defaultdict(int)
    for entry in entries:
        by_tag[entry["tag"]] += 1
    return by_tag


def _print_logs_summary(
    entries: list[dict], by_file: dict[str, list], *, top: int
) -> None:
    by_tag = _entry_counts_by_tag(entries)
    print(
        colorize(
            f"\nTagged console.logs: {len(entries)} across {len(by_file)} files\n",
            "bold",
        )
    )
    print(colorize("Top tags:", "cyan"))
    for tag, count in sorted(by_tag.items(), key=lambda x: -x[1])[:10]:
        print(f"  [{tag}] × {count}")
    print()
    print(colorize("Top files:", "cyan"))
    rows = []
    for filepath, file_entries in sorted(by_file.items(), key=lambda x: -len(x[1]))[
        :top
    ]:
        rows.append([rel(filepath), str(len(file_entries))])
    print_table(["File", "Count"], rows, [70, 6])


def _prompt_fix_logs(entries: list[dict], by_file: dict[str, list]) -> None:
    print(colorize(f"\n--fix: Will remove {len(entries)} tagged log lines.", "yellow"))
    confirm = input("Proceed? [y/N] ").strip().lower()
    if confirm == "y":
        _fix_logs(by_file)
    else:
        print("Aborted.")


def cmd_logs(args: argparse.Namespace) -> None:
    result = detect_logs_result(Path(args.path))
    entries = result.entries
    if emit_json_envelope(args, entries):
        return

    if not entries:
        print(colorize("No tagged console.logs found.", "green"))
        return

    by_file = _entries_by_file(entries)
    _print_logs_summary(entries, by_file, top=args.top)
    if args.fix:
        _prompt_fix_logs(entries, by_file)


def _fix_logs(by_file: dict[str, list]):
    removed = 0
    failed = 0
    for filepath, file_entries in by_file.items():
        lines_to_remove = {e["line"] for e in file_entries}
        p = Path(filepath) if Path(filepath).is_absolute() else Path(resolve_path(filepath))
        tmp = p.with_suffix(p.suffix + ".tmp")
        try:
            # Tagged console.log lines are source text: read and rewrite them as
            # UTF-8 regardless of the process locale, so a C/POSIX environment
            # neither fails to decode accented content nor rewrites the file in
            # the wrong codec. A file whose bytes are not UTF-8 is reported and
            # skipped on its own, leaving every other file's edits intact.
            original = p.read_text(encoding="utf-8")
            new_lines = []
            file_removed = 0
            for i, line in enumerate(original.splitlines(keepends=True), start=1):
                if i not in lines_to_remove:
                    new_lines.append(line)
                else:
                    file_removed += 1
            tmp.write_text("".join(new_lines), encoding="utf-8")
            os.replace(str(tmp), str(p))
            removed += file_removed
        except (OSError, UnicodeError) as e:
            failed += 1
            print(colorize(f"  Failed to fix {filepath}: {e}", "red"), file=sys.stderr)
            try:
                tmp.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                log_best_effort_failure(
                    logger, f"clean temporary log fixer file {tmp}", cleanup_exc
                )
    msg = f"Removed {removed} lines across {len(by_file)} files."
    if failed:
        msg += f" ({failed} files failed.)"
    print(colorize(msg, "green"))
