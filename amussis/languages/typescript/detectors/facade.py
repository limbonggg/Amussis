"""TypeScript facade detection helpers."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.languages._framework.facade_common import detect_reexport_facades_common

_TS_EXPORT_RE = re.compile(
    r"""^export\s+(?:\{[^}]*\}|\*)\s+from\s+['"]([^'"]+)['"]"""
)
_TS_REEXPORT_RE = re.compile(
    r"""^export\s+(?:type\s+)?\{[^}]*\}\s+from\s+['"]([^'"]+)['"]"""
)


def _read_facade_lines(filepath: str) -> list[str] | None:
    try:
        return Path(filepath).read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return None


def _is_ignorable_ts_facade_line(stripped: str) -> bool:
    return (
        not stripped
        or stripped.startswith("//")
        or stripped.startswith("/*")
    )


def _ts_facade_import_path(stripped: str) -> str | None:
    m = _TS_EXPORT_RE.match(stripped) or _TS_REEXPORT_RE.match(stripped)
    return m.group(1) if m else None


def detect_ts_facade(filepath: str) -> dict | None:
    """Return the re-export payload when *filepath* is a pure facade, else None."""
    lines = _read_facade_lines(filepath)
    if lines is None or not lines:
        return None

    imports_from: list[str] = []
    for line in lines:
        stripped = line.strip()
        if _is_ignorable_ts_facade_line(stripped):
            continue
        import_path = _ts_facade_import_path(stripped)
        if import_path is None:
            return None
        imports_from.append(import_path)

    if not imports_from:
        return None
    return {"imports_from": imports_from, "loc": len(lines)}


def detect_reexport_facades(
    graph: dict,
) -> tuple[list[dict], int]:
    """Detect TypeScript re-export facade files."""
    entries, total_checked = detect_reexport_facades_common(
        graph,
        is_facade_fn=detect_ts_facade,
    )

    return sorted(
        entries, key=lambda e: (e["kind"], e["importers"], -e["loc"])
    ), total_checked
