"""Shared regex pattern-scan loop for language smell detectors."""

from __future__ import annotations

import re

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}

def line_number(content: str, offset: int) -> int:
    """Convert character offset to 1-based line number."""
    return content.count("\n", 0, offset) + 1

def line_preview(content: str, line_number: int) -> str:
    """Get stripped preview of a specific line."""
    lines = content.splitlines()
    if 1 <= line_number <= len(lines):
        return lines[line_number - 1].strip()[:100]
    return ""

def scan_pattern_smells(
    checks: list[dict],
    filepath: str,
    raw_content: str,
    stripped_content: str,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Run regex-based smell checks for one file."""
    for check in checks:
        pattern = check.get("pattern")
        if pattern is None:
            continue
        for match in re.finditer(pattern, stripped_content):
            line = line_number(stripped_content, match.start())
            smell_counts[check["id"]].append(
                {
                    "file": filepath,
                    "line": line,
                    "content": line_preview(raw_content, line),
                }
            )

def build_sorted_entries(
    checks: list[dict],
    smell_counts: dict[str, list[dict]],
    severity_order: dict[str, int],
) -> list[dict]:
    """Build sorted smell output entries from aggregate counts."""
    entries: list[dict] = []
    for check in checks:
        matches = smell_counts[check["id"]]
        if not matches:
            continue
        entries.append(
            {
                "id": check["id"],
                "label": check["label"],
                "severity": check["severity"],
                "count": len(matches),
                "files": len({match["file"] for match in matches}),
                "matches": matches[:50],
            }
        )
    entries.sort(
        key=lambda entry: (severity_order.get(entry["severity"], 9), -entry["count"])
    )
    return entries

__all__ = [
    "SEVERITY_ORDER",
    "build_sorted_entries",
    "line_number",
    "line_preview",
    "scan_pattern_smells",
]
