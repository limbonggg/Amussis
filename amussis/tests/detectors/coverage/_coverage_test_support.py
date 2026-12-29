"""Shared fixtures for test-coverage detector tests."""

from __future__ import annotations

from amussis.base.discovery.file_paths import rel_to_project, safe_write_text
from amussis.engine.contracts.zones import FileZoneMap, Zone, ZoneRule

_TEST_ZONE_RULES = [
    ZoneRule(Zone.TEST, ["test_", ".test.", ".spec.", "/tests/", "/__tests__/"])
]


def make_zone_map(file_list: list[str]) -> FileZoneMap:
    """Build a FileZoneMap using production's relative-path test rules."""
    return FileZoneMap(file_list, _TEST_ZONE_RULES, rel_fn=rel_to_project)


def write_file(tmp_path, relpath: str, content: str = "") -> str:
    """Write a file under tmp_path and return its absolute path."""
    path = tmp_path / relpath
    safe_write_text(path, content)
    return str(path)


def transitive_fixture(
    tmp_path, *, helper_importers: int = 1, helper_tail: str = "# code\n" * 13
):
    """Build a.py -> b.py, test_a.py -> a.py and return its graph and zone map."""
    prod_a = write_file(
        tmp_path, "a.py", "import b\ndef run():\n    pass\n" + "# code\n" * 13
    )
    prod_b = write_file(tmp_path, "b.py", "def helper():\n    pass\n" + helper_tail)
    test_a = write_file(
        tmp_path,
        "test_a.py",
        "def test_a():\n    assert True\n    assert True\n    assert True\n",
    )
    zone_map = make_zone_map([prod_a, prod_b, test_a])
    graph = {
        prod_a: {"imports": {prod_b}, "importer_count": 0},
        prod_b: {"imports": set(), "importer_count": helper_importers},
        test_a: {"imports": {prod_a}},
    }
    return prod_a, prod_b, test_a, graph, zone_map
