"""Non-TS asset smell checks used by TypeScript smell detection."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_source_files
from amussis.base.output.fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)


def _script_is_documented(readme_text: str, script_name: str) -> bool:
    escaped = re.escape(script_name)
    command_patterns = [
        rf"\bnpm\s+(?:run\s+)?{escaped}\b",
        rf"\bpnpm\s+{escaped}\b",
        rf"\byarn\s+{escaped}\b",
        rf"\bbun\s+run\s+{escaped}\b",
    ]
    if any(re.search(pattern, readme_text, flags=re.IGNORECASE) for pattern in command_patterns):
        return True
    return bool(re.search(rf"`{escaped}`", readme_text))


def _check_css_file(filepath: str, smell_counts: dict[str, list[dict]]) -> None:
    try:
        full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
        content = full.read_text()
        lines = content.splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(logger, f"read stylesheet smell candidate {filepath}", exc)
        return

    if len(lines) >= 300:
        smell_counts["css_monolith"].append(
            {
                "file": filepath,
                "line": 1,
                "content": f"{len(lines)} LOC stylesheet",
            }
        )

    important_count = content.count("!important")
    if important_count >= 8:
        first_line = next(
            (idx + 1 for idx, line in enumerate(lines) if "!important" in line),
            1,
        )
        smell_counts["css_important_overuse"].append(
            {
                "file": filepath,
                "line": first_line,
                "content": f"{important_count} !important declarations",
            }
        )


def _read_package_readme(
    readme_path: Path, package_path: Path
) -> tuple[str, Any] | None:
    try:
        readme_text = readme_path.read_text()
        package_payload = json.loads(package_path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        log_best_effort_failure(logger, "read package/readme for docs drift smell", exc)
        return None
    return readme_text, package_payload


def _record_docs_scripts_drift(
    readme_text: str,
    package_payload: object,
    smell_counts: dict[str, list[dict]],
) -> None:
    if not isinstance(package_payload, dict):
        return
    scripts = package_payload.get("scripts")
    if not isinstance(scripts, dict):
        return

    key_scripts = [
        script for script in ("dev", "build", "test", "lint", "typecheck") if script in scripts
    ]
    if len(key_scripts) < 2:
        return

    missing = [script for script in key_scripts if not _script_is_documented(readme_text, script)]
    if len(missing) >= 2:
        smell_counts["docs_scripts_drift"].append(
            {
                "file": "README.md",
                "line": 1,
                "content": f"Missing script docs: {', '.join(missing[:5])}",
            }
        )


def detect_non_ts_asset_smells(path: Path, smell_counts: dict[str, list[dict]]) -> int:
    """Scan adjacent non-TS assets (CSS/docs) for repo-health smells."""
    scanned_files = 0
    css_files = find_source_files(path, [".css", ".scss", ".sass", ".less"])
    scanned_files += len(css_files)

    for filepath in css_files:
        _check_css_file(filepath, smell_counts)

    readme_path = get_project_root() / "README.md"
    package_path = get_project_root() / "package.json"
    if not readme_path.is_file() or not package_path.is_file():
        return scanned_files

    scanned_files += 1
    inputs = _read_package_readme(readme_path, package_path)
    if inputs is None:
        return scanned_files
    readme_text, package_payload = inputs
    _record_docs_scripts_drift(readme_text, package_payload, smell_counts)
    return scanned_files


__all__ = ["detect_non_ts_asset_smells"]
