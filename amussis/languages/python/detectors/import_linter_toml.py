"""Import-linter TOML config recognition helpers.

import-linter 2.18 reads ``pyproject.toml`` and ``importlinter.toml``; both
accept ``[tool.importlinter]``, and ``importlinter.toml`` also accepts a flat
top-level config with ``root_package``/``root_packages``, ``contracts`` or
``contract_types``.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any


def toml_config_section(
    data: dict[str, Any], filename: str
) -> dict[str, Any] | None:
    """Return the import-linter mapping a TOML file exposes, if any."""
    tool = data.get("tool")
    if isinstance(tool, dict) and "importlinter" in tool:
        section = tool.get("importlinter")
        return section if isinstance(section, dict) and section else None
    if filename != "pyproject.toml" and (
        "root_package" in data
        or "root_packages" in data
        or "contracts" in data
        or "contract_types" in data
    ):
        return data
    return None


def toml_has_importlinter_section(file_path: Path) -> bool:
    """Whether a TOML config file declares import-linter options."""
    try:
        data = tomllib.loads(file_path.read_text(encoding="utf-8", errors="replace"))
    except (tomllib.TOMLDecodeError, OSError):
        return False
    return toml_config_section(data, file_path.name) is not None
