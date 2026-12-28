"""Shared project fixture for zone-override resolution tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.engine.contracts.zones import FileZoneMap, Zone

ZONE_OVERRIDES = {"src/real.py": "vendor"}


def build_zone_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> SimpleNamespace:
    """Project root with src/vendor/sub trees, plus a CWD outside the root."""
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "vendor" / "lib").mkdir(parents=True)
    (root / "sub").mkdir()
    (root / "src" / "real.py").write_text("x = 1\n", encoding="utf-8")
    (root / "vendor" / "lib" / "dep.py").write_text("y = 2\n", encoding="utf-8")
    (root / "sub" / "helper.py").write_text("z = 3\n", encoding="utf-8")

    outside = tmp_path / "elsewhere"
    outside.mkdir()

    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return SimpleNamespace(root=root, outside=outside, sub=root / "sub")


def assert_zone_overrides(zone_map: FileZoneMap | None) -> None:
    """Assert the shared project's overrides classify vendor and production."""
    assert zone_map is not None
    assert zone_map.get("src/real.py") is Zone.VENDOR
    assert zone_map.get("sub/helper.py") is Zone.PRODUCTION
