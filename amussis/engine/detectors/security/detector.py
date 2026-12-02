"""Cross-language security detector entrypoint."""

from __future__ import annotations

import logging
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_scan_file
from amussis.base.text_utils import mask_string_literals
from amussis.engine.contracts.zones import FileZoneMap

from .filters import _is_test_file, _should_scan_file, _should_skip_line
from .scanner import _scan_line_for_security_entries

logger = logging.getLogger(__name__)

class SecurityScanCount(int):
    """Scanned-file count that also carries how many files were skipped.

    ``detect_security_issues`` returns ``(entries, scanned)`` and is injected as
    a callable into the shared phase, so the arity cannot change. An ``int``
    subclass keeps every existing consumer working (``scanned == 3``,
    ``max(scanned, other)``) while letting the phase see that the denominator
    is incomplete: an unreadable file used to leave no trace at all, so the
    phase stamped full coverage over a tree it never opened. A plain ``int``
    from a test double reads as "nothing skipped".
    """

    skipped: int

    def __new__(cls, scanned: int, skipped: int = 0) -> SecurityScanCount:
        count = super().__new__(cls, scanned)
        count.skipped = skipped
        return count

def detect_security_issues(
    files: list[str],
    zone_map: FileZoneMap | None,
    lang_name: str,
    *,
    scan_root: Path | None = None,
) -> tuple[list[dict], int]:
    """Detect cross-language security issues in source files."""
    _ = lang_name
    entries: list[dict] = []
    scanned = 0
    skipped = 0

    resolved_scan_root = scan_root.resolve() if isinstance(scan_root, Path) else Path.cwd()

    for filepath in files:
        if not _should_scan_file(filepath, zone_map):
            continue

        try:
            resolved_path = resolve_scan_file(filepath, scan_root=resolved_scan_root)
            content = resolved_path.read_text(errors="replace")
        except OSError as exc:
            # coverage instead of reporting a clean tree it could not read.
            logger.debug(
                "Skipping unreadable file in security detector: %s (%s)", filepath, exc
            )
            skipped += 1
            continue

        scanned += 1
        lines = content.splitlines()
        code_lines = mask_string_literals(content).splitlines()
        is_test = _is_test_file(filepath, zone_map)

        for line_num, line in enumerate(lines, 1):
            if _should_skip_line(line):
                continue
            code_line = code_lines[line_num - 1] if line_num <= len(code_lines) else line
            entries.extend(
                _scan_line_for_security_entries(
                    filepath=filepath,
                    line_num=line_num,
                    line=line,
                    is_test=is_test,
                    code_line=code_line,
                )
            )

    return entries, SecurityScanCount(scanned, skipped)
