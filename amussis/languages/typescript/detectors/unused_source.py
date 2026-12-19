"""Source-level helpers for TypeScript unused detection.

Project discovery from source files and diagnostic categorization, kept out
of the ``unused`` facade so the facade stays within the module-size
convention. The facade re-exports both names under their historical private
aliases.
"""

from __future__ import annotations

import logging
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.paths import get_project_root

logger = logging.getLogger(__name__)

__all__ = ["categorize_unused", "find_tsconfigs"]


def find_tsconfigs(ts_files: list[str]) -> list[Path]:
    """Use each source file's nearest project, including nested workspace packages."""
    root = get_project_root().resolve()
    configs: set[Path] = set()
    unconfigured = 0
    for filepath in ts_files:
        directory = Path(resolve_path(filepath)).parent
        while True:
            config = next(
                (
                    directory / name
                    for name in ("tsconfig.json", "tsconfig.app.json", "jsconfig.json")
                    if (directory / name).is_file()
                ),
                None,
            )
            if config is not None:
                configs.add(config)
                break
            if directory == root or directory.parent == directory:
                unconfigured += 1
                break
            directory = directory.parent
    if configs and unconfigured:
        logger.warning(
            "Unused compiler check skips %s file(s) without a TypeScript project configuration",
            unconfigured,
        )
    return sorted(configs)


def categorize_unused(filepath: str, lineno: int) -> str:
    """Classify one diagnostic line as ``imports`` or ``vars`` from its source."""
    try:
        p = (
            Path(filepath)
            if Path(filepath).is_absolute()
            else get_project_root() / filepath
        )
        lines = p.read_text().splitlines()
        if lineno <= len(lines):
            src_line = lines[lineno - 1].strip()
            if (
                src_line.startswith("import ")
                or "from '" in src_line
                or 'from "' in src_line
            ):
                return "imports"
            if src_line.startswith(
                (
                    "const ",
                    "let ",
                    "var ",
                    "export ",
                    "function ",
                    "class ",
                    "type ",
                    "interface ",
                )
            ):
                return "vars"
            for back in range(1, 10):
                idx = lineno - 1 - back
                if idx < 0:
                    break
                prev = lines[idx].strip()
                if prev.startswith("import "):
                    return "imports"
                if not prev or (
                    not prev.startswith("{")
                    and not prev.startswith(",")
                    and "," not in prev
                ):
                    break
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("Unable to read %s for unused categorization: %s", filepath, exc)
        return "imports"
    return "imports"
