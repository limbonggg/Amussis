"""make_issue() stores project-root-relative paths regardless of the CWD.

The issue ``file`` (and therefore the issue ID) is a discovery key: detectors
and file discovery hand it over already relative to the project root. Anchoring
it at the process CWD turned ``"app/a.js"`` into ``"../app/a.js"`` whenever the
project root was not the CWD, which broke zone lookup, report paths, and the
``file_deleted`` auto-resolution verifier.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.base.discovery.file_paths import rel
from amussis.engine._state.filtering import make_issue
from amussis.engine.contracts.zones import COMMON_ZONE_RULES, FileZoneMap, Zone


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Project root with source/test files, and a CWD outside the root."""
    root = tmp_path / "root"
    elsewhere = tmp_path / "elsewhere"
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
    (root / "tests" / "a.test.js").write_text("test();\n", encoding="utf-8")
    elsewhere.mkdir()
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.chdir(elsewhere)
    return root


def _issue(file: str, name: str = "unused-export") -> dict:
    return make_issue(
        "unused",
        file,
        name,
        tier=2,
        confidence="high",
        summary="unused export",
    )


def test_make_issue_stores_project_relative_path_when_cwd_differs(project: Path):
    issue = _issue("app/a.js")
    assert issue["file"] == "app/a.js"
    assert issue["id"] == "unused::app/a.js::unused-export"


def test_issue_id_is_independent_of_cwd(project: Path, monkeypatch: pytest.MonkeyPatch):
    from_outside = _issue("app/a.js")
    monkeypatch.chdir(project)
    from_root = _issue("app/a.js")
    assert from_outside["file"] == from_root["file"] == "app/a.js"
    assert from_outside["id"] == from_root["id"]


def test_absolute_and_relative_spellings_produce_the_same_issue(project: Path):
    from_relative = _issue("app/a.js")
    from_absolute = _issue(str(project / "app" / "a.js"))
    assert from_absolute["file"] == from_relative["file"] == "app/a.js"
    assert from_absolute["id"] == from_relative["id"]


def test_issue_zone_resolves_when_cwd_differs(project: Path):
    # Same construction as engine/planning/scan.py::_build_zone_map.
    files = [
        str(project / "app" / "a.js"),
        str(project / "tests" / "a.test.js"),
    ]
    zone_map = FileZoneMap(files, COMMON_ZONE_RULES, rel_fn=rel)

    prod_issue = _issue("app/a.js")
    test_issue = _issue("tests/a.test.js")
    assert zone_map.get(prod_issue["file"]) is Zone.PRODUCTION
    assert zone_map.get(test_issue["file"]) is Zone.TEST


def test_path_outside_project_root_falls_back_without_raising(
    project: Path, tmp_path: Path
):
    outside = str(tmp_path / "other" / "b.js")
    issue = _issue(outside, name="")
    assert not Path(issue["file"]).is_absolute()
    assert issue["file"].startswith("..")
    assert issue["id"] == f"unused::{issue['file']}"
