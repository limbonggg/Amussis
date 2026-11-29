"""Detector output must not depend on the directory the scan was started from.

A scan whose project root differs from the process CWD is a supported
configuration (``AMUSSIS_ROOT`` or a runtime project root). Discovery keys
are stated relative to the *project root*, so re-anchoring them at the CWD
rewrites ``"app/x.py"`` as ``"../elsewhere/app/x.py"``: the stored issue file
escapes the project and issue IDs churn between runs.

Each test below runs a real detector twice — once with CWD == project root and
once with CWD outside it — and requires byte-identical, project-relative output.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import amussis.languages._framework.base.shared_phases_review as shared_review
from amussis.base.discovery.source import find_py_files
from amussis.engine.detectors.dupes import detect_duplicates
from amussis.engine.detectors.jscpd_adapter import _parse_jscpd_report
from amussis.engine.detectors.naming import detect_naming_inconsistencies
from amussis.engine.detectors.security.detector import detect_security_issues
from amussis.languages._framework.base.shared_phases_review import (
    phase_boilerplate_duplication,
    phase_security,
)
from amussis.languages._framework.base.types import LangSecurityResult
from amussis.languages._framework.issue_factories import make_dupe_issues
from amussis.languages.python._helpers import py_extract_functions
from amussis.languages.python.detectors.unused_enums import detect_unused_enums

_DUPE_BODY = (
    "def compute(values):\n"
    "    total = 0\n"
    "    for value in values:\n"
    "        if value > 0:\n"
    "            total += value\n"
    "        else:\n"
    "            total -= value\n"
    "    total *= 2\n"
    "    total += 7\n"
    "    total -= 3\n"
    "    total = abs(total)\n"
    "    return total\n"
)

_ENUM_SOURCE = (
    "from enum import Enum\n\n\nclass Colour(Enum):\n    RED = 1\n    BLUE = 2\n"
)

_SECRET_SOURCE = "def load():\n    password = 'supersecret123'\n    return password\n"


class _Project:
    """A project root plus a directory outside it, with detector fixtures."""

    def __init__(self, root: Path, elsewhere: Path) -> None:
        self.root = root
        self.elsewhere = elsewhere


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Project:
    """Create a project whose root is *not* the CWD, and pin it as the root."""
    root = tmp_path / "root"
    elsewhere = tmp_path / "elsewhere"
    app = root / "app"
    names = root / "names"
    app.mkdir(parents=True)
    names.mkdir()
    elsewhere.mkdir()

    # Naming: 15 kebab-case vs 6 PascalCase in one directory.
    for index in range(15):
        (names / f"comp-{index}.py").write_text("x = 1\n", encoding="utf-8")
    for index in range(6):
        (names / f"Comp{index}.py").write_text("x = 1\n", encoding="utf-8")

    # Unused enum: defined but never imported elsewhere.
    (app / "enums.py").write_text(_ENUM_SOURCE, encoding="utf-8")
    (app / "consumer.py").write_text("y = 2\n", encoding="utf-8")

    # Security: one hardcoded secret.
    (app / "sec.py").write_text(_SECRET_SOURCE, encoding="utf-8")

    # Dupes: the same function body in two files.
    (app / "dup_a.py").write_text(_DUPE_BODY, encoding="utf-8")
    (app / "dup_b.py").write_text(_DUPE_BODY, encoding="utf-8")

    # A relative input is resolved against the project root, never the CWD.
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return _Project(root, elsewhere)


def _run_from(
    project: _Project,
    monkeypatch: pytest.MonkeyPatch,
    cwd: Path,
    run,
):
    monkeypatch.chdir(cwd)
    return run()


def _both_runs(project: _Project, monkeypatch: pytest.MonkeyPatch, run):
    """Run ``run`` from the project root and from outside it."""
    at_root = _run_from(project, monkeypatch, project.root, run)
    outside = _run_from(project, monkeypatch, project.elsewhere, run)
    return at_root, outside


class _SecurityLang:
    """Minimal LangRuntimeContract surface used by ``phase_security``."""

    name = "python"
    zone_map = None
    review_cache = None
    runtime_cache: dict = {}
    file_finder = staticmethod(find_py_files)

    def __init__(self) -> None:
        self.detector_coverage: dict = {}

    def detect_lang_security_detailed(self, files, zone_map):
        return LangSecurityResult(entries=[], files_scanned=len(files), coverage=None)


class _BoilerplateLang:
    """Minimal LangRuntimeContract surface used by the boilerplate phase."""

    name = "python"
    zone_map = None
    review_cache = None
    runtime_cache: dict = {}
    file_finder = staticmethod(find_py_files)
    boilerplate_min_lines = 4


def test_naming_directory_is_project_relative(project, monkeypatch):
    at_root, outside = _both_runs(
        project,
        monkeypatch,
        lambda: detect_naming_inconsistencies(project.root, find_py_files),
    )
    assert [entry["directory"] for entry in at_root[0]] == ["names"]
    assert outside[0] == at_root[0]


def test_unused_enum_file_is_project_relative(project, monkeypatch):
    at_root, outside = _both_runs(
        project, monkeypatch, lambda: detect_unused_enums(project.root)
    )
    assert [entry["file"] for entry in at_root[0]] == ["app/enums.py"]
    assert outside[0] == at_root[0]


def test_security_issue_id_is_project_relative(project, monkeypatch):
    def run():
        return phase_security(project.root, _SecurityLang())

    at_root, outside = _both_runs(project, monkeypatch, run)
    ids = [issue["id"] for issue in at_root[0]]
    assert ids == [
        "security::app/sec.py::security::hardcoded_secret_name::app/sec.py::2"
    ]
    assert [issue["id"] for issue in outside[0]] == ids
    assert [issue["file"] for issue in outside[0]] == ["app/sec.py"]


def test_security_entry_name_is_project_relative(project, monkeypatch):
    def run():
        entries, _ = detect_security_issues(
            find_py_files(project.root), None, "python", scan_root=project.root
        )
        return entries

    at_root, outside = _both_runs(project, monkeypatch, run)
    assert at_root[0]["name"] == "security::hardcoded_secret_name::app/sec.py::2"
    assert outside == at_root


def test_dupe_issue_id_is_project_relative(project, monkeypatch):
    def run():
        entries, _ = detect_duplicates(py_extract_functions(project.root))
        return make_dupe_issues(entries, lambda *args, **kwargs: None)

    at_root, outside = _both_runs(project, monkeypatch, run)
    assert [issue["id"] for issue in at_root] == [
        "dupes::app/dup_a.py::compute::app/dup_b.py::compute"
    ]
    assert [issue["id"] for issue in outside] == [issue["id"] for issue in at_root]
    assert [issue["summary"] for issue in outside] == [
        issue["summary"] for issue in at_root
    ]


def test_boilerplate_summary_is_project_relative(project, monkeypatch):
    app = project.root / "app"
    report = {
        "duplicates": [
            {
                "format": "python",
                "lines": 8,
                "fragment": "def shared_block():\n"
                + "".join(f"    v{index} = {index}\n" for index in range(8)),
                "firstFile": {"name": str(app / "dup_a.py"), "start": 1},
                "secondFile": {"name": str(app / "dup_b.py"), "start": 1},
            }
        ]
    }
    # Real jscpd report parsing; only the external jscpd process is replaced.
    parsed = _parse_jscpd_report(report, project.root)
    monkeypatch.setattr(shared_review, "detect_with_jscpd", lambda path: parsed)

    def run():
        issues, _ = phase_boilerplate_duplication(project.root, _BoilerplateLang())
        return issues

    at_root, outside = _both_runs(project, monkeypatch, run)
    assert [issue["file"] for issue in at_root] == ["app/dup_a.py"]
    assert "app/dup_a.py:1, app/dup_b.py:1" in at_root[0]["summary"]
    assert [issue["summary"] for issue in outside] == [
        issue["summary"] for issue in at_root
    ]
    assert [issue["id"] for issue in outside] == [issue["id"] for issue in at_root]
