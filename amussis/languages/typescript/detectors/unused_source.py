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
from amussis.languages.typescript.detectors.source_lines import read_source_lines

logger = logging.getLogger(__name__)

__all__ = ["categorize_unused", "find_tsconfigs"]


_TSCONFIG_NAMES = ("tsconfig.json", "tsconfig.app.json", "jsconfig.json")
_VAR_PREFIXES = (
    "const ",
    "let ",
    "var ",
    "export ",
    "function ",
    "class ",
    "type ",
    "interface ",
)


def _tsconfig_in(directory: Path) -> Path | None:
    return next(
        (
            directory / name
            for name in _TSCONFIG_NAMES
            if (directory / name).is_file()
        ),
        None,
    )


def _project_config_for(filepath: str, root: Path) -> Path | None:
    directory = Path(resolve_path(filepath)).parent
    while True:
        config = _tsconfig_in(directory)
        if config is not None:
            return config
        if directory == root or directory.parent == directory:
            return None
        directory = directory.parent


def find_tsconfigs(ts_files: list[str]) -> list[Path]:
    """Use each source file's nearest project, including nested workspace packages."""
    root = get_project_root().resolve()
    configs: set[Path] = set()
    unconfigured = 0
    for filepath in ts_files:
        config = _project_config_for(filepath, root)
        if config is not None:
            configs.add(config)
        else:
            unconfigured += 1
    if configs and unconfigured:
        logger.warning(
            "Unused compiler check skips %s file(s) without a TypeScript project configuration",
            unconfigured,
        )
    return sorted(configs)


def _is_import_line(src_line: str) -> bool:
    return (
        src_line.startswith("import ")
        or "from '" in src_line
        or 'from "' in src_line
    )


def _is_vars_line(src_line: str) -> bool:
    return src_line.startswith(_VAR_PREFIXES)


def _continues_import(line: str) -> bool:
    if not line:
        return False
    return line.startswith("{") or line.startswith(",") or "," in line


def _has_preceding_import(lines: list[str], lineno: int) -> bool:
    for back in range(1, 10):
        idx = lineno - 1 - back
        if idx < 0:
            break
        prev = lines[idx].strip()
        if prev.startswith("import "):
            return True
        if not _continues_import(prev):
            break
    return False


def categorize_unused(filepath: str, lineno: int) -> str:
    """Classify one diagnostic line as ``imports`` or ``vars`` from its source."""
    lines = read_source_lines(
        filepath, logger, f"Unable to read {filepath} for unused categorization"
    )
    if lines is None:
        return "imports"
    if lineno <= len(lines):
        src_line = lines[lineno - 1].strip()
        if _is_import_line(src_line):
            return "imports"
        if _is_vars_line(src_line):
            return "vars"
        if _has_preceding_import(lines, lineno):
            return "imports"
    return "imports"
