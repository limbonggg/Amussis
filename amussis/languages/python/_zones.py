"""Zone/path classification rules for Python."""

from __future__ import annotations

import os

from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule

def is_test_basename(basename: str) -> bool:
    """True when a file basename marks a test module."""
    return basename.startswith("test_") or basename.endswith("_test.py")

def is_test_file(filepath: str) -> bool:
    """True when a file path clearly points to test code."""
    normalized = filepath.replace("\\", "/")
    if is_test_basename(os.path.basename(normalized)):
        return True
    markers = ("/tests/", "/test/", "/__tests__/", "/fixtures/")
    padded = f"/{normalized}/"
    return any(marker in padded for marker in markers)

def is_in_tests_dir(filepath: str) -> bool:
    """True when a path lives under a tests directory."""
    normalized = filepath.replace("\\", "/")
    return normalized.startswith("tests/") or "/tests/" in normalized

PY_ZONE_RULES = [
    ZoneRule(Zone.GENERATED, ["/migrations/", "_pb2.py", "_pb2_grpc.py"]),
    ZoneRule(Zone.TEST, ["test_", "_test.py", "conftest.py", "/factories/"]),
    ZoneRule(
        Zone.CONFIG,
        [
            "setup.py",
            "setup.cfg",
            "pyproject.toml",
            "manage.py",
            "wsgi.py",
            "asgi.py",
            "settings.py",
            "config.py",
        ],
    ),
    ZoneRule(Zone.SCRIPT, ["__main__.py", "/commands/"]),
] + COMMON_ZONE_RULES

__all__ = ["PY_ZONE_RULES", "is_in_tests_dir", "is_test_basename", "is_test_file"]
