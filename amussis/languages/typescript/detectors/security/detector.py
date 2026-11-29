"""TypeScript-specific security detectors."""

from __future__ import annotations

import logging

from amussis.base.discovery.source import read_file_text_result
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.signal_patterns import is_server_only_path
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages.typescript.detectors.contracts import DetectorResult
from amussis.languages.typescript.detectors.security.entries import (
    _make_security_entry,
)
from amussis.languages.typescript.detectors.security.file_checks import (
    _file_level_security_issues,
)
from amussis.languages.typescript.detectors.security.line_checks import (
    _line_security_issues,
)

logger = logging.getLogger(__name__)


def detect_ts_security(
    files: list[str],
    zone_map: FileZoneMap | None,
) -> DetectorResult[dict]:
    """Detect TypeScript-specific security issues with explicit population semantics."""
    entries: list[dict] = []
    scanned = 0

    for filepath in files:
        if zone_map is not None:
            zone = zone_map.get(filepath)
            if zone in (Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR):
                continue

        # A discovery key is relative to the PROJECT ROOT, which is not the
        # process CWD for ``scan --path <subdir>``, ``AMUSSIS_ROOT`` or a
        # ``--state``-inferred root. Reading it at the CWD raised ``OSError``
        # for every key outside the CWD subtree, so the file's real checks
        # never ran and the scan reported only a generic ``scan_read_error``
        # entry for it.
        result = read_file_text_result(filepath)
        if not result.ok:
            error_kind = result.error_kind or "unreadable"
            log_best_effort_failure(
                logger,
                f"read TypeScript security source {filepath}",
                OSError(error_kind),
            )
            entries.append(
                _make_security_entry(
                    filepath,
                    1,
                    f"<unreadable: {error_kind}>",
                    check_id="scan_read_error",
                    summary="Failed to read file during TypeScript security scan",
                    severity="low",
                    confidence="high",
                    remediation="Ensure file is readable and rerun security scan.",
                )
            )
            continue

        content = result.content or ""
        scanned += 1
        normalized_path = filepath.replace("\\", "/")
        is_server_only = is_server_only_path(normalized_path)
        lines = content.splitlines()
        has_dev_guard = "__IS_DEV_ENV__" in content or "isDev" in content

        # SQL text is not TypeScript. A migration that happens to contain
        # ``eval(``, ``atob(`` or ``JSON.parse(`` would be reported by a
        # TypeScript rule against a line the reader cannot fix as TypeScript,
        # so the line pass is skipped entirely and ``_file_level_security_issues``
        # dispatches to the one check that speaks SQL.
        if not normalized_path.endswith(".sql"):
            in_block_comment = False
            for line_num, line in enumerate(lines, 1):
                stripped = line.lstrip()
                # Whole-line comments are prose, not code: skip `//` lines and the
                # lines of a `/* ... */` or JSDoc block, so wording like
                # "allow eval (HMR)" in a doc comment isn't reported as a call.
                if in_block_comment:
                    if "*/" in line:
                        in_block_comment = False
                    continue
                if stripped.startswith("//"):
                    continue
                if stripped.startswith("/*"):
                    in_block_comment = "*/" not in stripped[2:]
                    continue
                entries.extend(
                    _line_security_issues(
                        filepath=filepath,
                        normalized_path=normalized_path,
                        lines=lines,
                        line_num=line_num,
                        line=line,
                        is_server_only=is_server_only,
                        has_dev_guard=has_dev_guard,
                    )
                )

        entries.extend(
            _file_level_security_issues(
                filepath=filepath,
                normalized_path=normalized_path,
                lines=lines,
                content=content,
            )
        )

    return DetectorResult(entries=entries, population_kind="files", population_size=scanned)


__all__ = [
    "detect_ts_security",
]
