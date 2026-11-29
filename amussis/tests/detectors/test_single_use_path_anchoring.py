"""``sole_importer`` must not depend on the directory the scan was started from.

The dependency graph states its keys relative to the *project root*, so the
importer path it hands the detector is a discovery key, not a CWD-relative path.
Anchoring it at the CWD rewrites ``src/main.py`` as ``../root/src/main.py``: the
stored issue path escapes the project, and the importer's area is classified
from a path that does not exist. The other detector sites were converted to
``rel_to_project()``; this pins the single-use site to the same contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.engine.detectors.single_use import detect_single_use_abstractions

_BODY = "\n".join(f"line_{index} = {index}" for index in range(50))

class _Project:
    """A project root plus a directory outside it."""

    def __init__(self, root: Path, elsewhere: Path) -> None:
        self.root = root
        self.elsewhere = elsewhere

@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Project:
    root = tmp_path / "root"
    elsewhere = tmp_path / "elsewhere"
    (root / "src").mkdir(parents=True)
    elsewhere.mkdir()
    (root / "src" / "util.py").write_text(_BODY, encoding="utf-8")
    (root / "src" / "main.py").write_text("import util\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return _Project(root, elsewhere)

def _detect(project: _Project) -> list[dict]:
    graph = {
        "src/util.py": {
            "imports": set(),
            "importers": {"src/main.py"},
            "import_count": 0,
            "importer_count": 1,
        }
    }
    entries, _total = detect_single_use_abstractions(
        project.root, graph, barrel_names=set()
    )
    return entries

def test_sole_importer_is_project_relative_from_any_cwd(project, monkeypatch):
    monkeypatch.chdir(project.root)
    at_root = _detect(project)

    monkeypatch.chdir(project.elsewhere)
    outside = _detect(project)

    assert at_root, "the fixture must produce a single-use candidate"
    assert at_root[0]["sole_importer"] == "src/main.py"
    assert outside == at_root

def test_reason_names_the_same_project_relative_importer(project, monkeypatch):
    monkeypatch.chdir(project.elsewhere)

    entry = _detect(project)[0]

    assert entry["reason"] == "Only imported by src/main.py — consider inlining"
    assert ".." not in entry["sole_importer"]
