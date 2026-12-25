"""Tests for C# project-file discovery and XML parsing helpers.

The defusedxml fallback only exists on hosts without the optional
``csharp-xml`` extra, so it is exercised in a clean subprocess where the
import is blocked at ``builtins.__import__`` -- an in-process reload would
mutate the already-imported module every other test shares.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

import amussis.languages.csharp.detectors.deps_support_projects as support_projects

REPO_ROOT = Path(__file__).resolve().parents[4]

_CSPROJ = (
    '<Project Sdk="Microsoft.NET.Sdk">\n'
    "  <PropertyGroup><RootNamespace>App</RootNamespace></PropertyGroup>\n"
    '  <ItemGroup><ProjectReference Include="Other/Other.csproj" /></ItemGroup>\n'
    "</Project>\n"
)

_CSPROJ_WITH_DECL = (
    '<?xml version="1.0" encoding="{encoding}"?>\n' + _CSPROJ
)

_ENTITY_CSPROJ = (
    '<?xml version="1.0"?>\n'
    "<!DOCTYPE Project [\n"
    '  <!ENTITY injected "Injected">\n'
    "]>\n"
    '<Project Sdk="Microsoft.NET.Sdk">\n'
    "  <PropertyGroup><RootNamespace>&injected;</RootNamespace></PropertyGroup>\n"
    "</Project>\n"
)

_COMMENTED_CSPROJ = (
    '<?xml version="1.0"?>\n'
    '<!-- <!DOCTYPE Project [<!ENTITY ignored "x">]> -->\n'
    '<Project Sdk="Microsoft.NET.Sdk">\n'
    "  <PropertyGroup><RootNamespace>App</RootNamespace></PropertyGroup>\n"
    '  <ItemGroup><ProjectReference Include="Other/Other.csproj" />'
    "<Metadata><![CDATA[<!ENTITY ignored>]]></Metadata></ItemGroup>\n"
    "</Project>\n"
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _assets_payload() -> str:
    return json.dumps(
        {
            "libraries": {
                "Other/1.0.0": {
                    "type": "project",
                    "path": "../Other/Other.csproj",
                    "msbuildProject": "../Other/Other.csproj",
                }
            }
        }
    )


def _symlink_or_skip(link: Path, target: Path, *, is_dir: bool = False) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except (NotImplementedError, OSError):
        pytest.skip("filesystem does not support symlinks")


_PROBE = r'''
import builtins
import json
import logging
import sys
from pathlib import Path

_real_import = builtins.__import__


class _GuardedImport:
    def __call__(self, name, globals=None, locals=None, fromlist=(), level=0):
        if name == "defusedxml" or name.startswith("defusedxml."):
            raise ModuleNotFoundError(f"No module named {name!r}", name="defusedxml")
        return _real_import(name, globals, locals, fromlist, level)


builtins.__import__ = _GuardedImport()

records = []


class _Capture(logging.Handler):
    def emit(self, record):
        records.append([record.levelname, record.getMessage()])


logger = logging.getLogger(
    "amussis.languages.csharp.detectors.deps_support_projects"
)
logger.addHandler(_Capture())
logger.setLevel(logging.WARNING)

import amussis.languages.csharp.detectors.deps_support_projects as support_projects

import_records = list(records)
support_projects.parse_csproj_references(Path(sys.argv[1]))
support_projects.parse_csproj_references(Path(sys.argv[1]))
print("RESULT:", json.dumps({"import": import_records, "parse": records}))
'''


_FALLBACK_PARSE_PROBE = r'''
import builtins
import json
import sys
from pathlib import Path

_real_import = builtins.__import__


class _GuardedImport:
    def __call__(self, name, globals=None, locals=None, fromlist=(), level=0):
        if name == "defusedxml" or name.startswith("defusedxml."):
            raise ModuleNotFoundError(f"No module named {name!r}", name="defusedxml")
        return _real_import(name, globals, locals, fromlist, level)


builtins.__import__ = _GuardedImport()

from amussis.languages.csharp.detectors.deps_support_projects import (
    parse_csproj_references,
)

hostile, benign = (Path(arg) for arg in sys.argv[1:3])
hostile_refs, hostile_ns = parse_csproj_references(hostile)
benign_refs, benign_ns = parse_csproj_references(benign)
print(
    "RESULT:",
    json.dumps(
        {
            "hostile_refs": sorted(str(ref) for ref in hostile_refs),
            "hostile_ns": hostile_ns,
            "benign_refs": sorted(str(ref) for ref in benign_refs),
            "benign_ns": benign_ns,
        }
    ),
)
'''


def test_stdlib_xml_fallback_logs_warning_on_first_parse(tmp_path: Path) -> None:
    csproj = _write(tmp_path / "App.csproj", _CSPROJ)
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(csproj)],
        cwd=tmp_path,
        # The child is rooted in tmp_path; PYTHONPATH only makes the
        # checkout importable without rooting the process there.
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert "RESULT:" in result.stdout
    payload = json.loads(result.stdout.split("RESULT:", 1)[1].strip())
    assert payload["import"] == []
    warnings = [
        message for level, message in payload["parse"] if level == "WARNING"
    ]
    assert len(warnings) == 1
    assert "defusedxml" in warnings[0]


def test_stdlib_xml_fallback_rejects_entity_declaration(tmp_path: Path) -> None:
    hostile = _write(tmp_path / "Hostile.csproj", _ENTITY_CSPROJ)
    benign = _write(tmp_path / "Benign.csproj", _CSPROJ)

    result = subprocess.run(
        [sys.executable, "-c", _FALLBACK_PARSE_PROBE, str(hostile), str(benign)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert "RESULT:" in result.stdout
    payload = json.loads(result.stdout.split("RESULT:", 1)[1].strip())
    assert payload["hostile_refs"] == []
    assert payload["hostile_ns"] is None
    assert payload["benign_refs"] == [
        str((tmp_path / "Other" / "Other.csproj").resolve())
    ]
    assert payload["benign_ns"] == "App"


def test_stdlib_xml_fallback_rejects_utf16_entity_declaration(
    tmp_path: Path,
) -> None:
    utf16_xml = (
        '<?xml version="1.0" encoding="utf-16"?>\n'
        "<!DOCTYPE Project [\n"
        '  <!ENTITY injected "Injected">\n'
        "]>\n"
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        "  <PropertyGroup><RootNamespace>&injected;</RootNamespace></PropertyGroup>\n"
        "</Project>\n"
    )
    hostile = tmp_path / "Hostile.csproj"
    hostile.write_bytes(utf16_xml.encode("utf-16"))
    benign = _write(tmp_path / "Benign.csproj", _CSPROJ)

    result = subprocess.run(
        [sys.executable, "-c", _FALLBACK_PARSE_PROBE, str(hostile), str(benign)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert "RESULT:" in result.stdout
    payload = json.loads(result.stdout.split("RESULT:", 1)[1].strip())
    assert payload["hostile_refs"] == []
    assert payload["hostile_ns"] is None
    assert payload["benign_refs"] == [
        str((tmp_path / "Other" / "Other.csproj").resolve())
    ]
    assert payload["benign_ns"] == "App"


@pytest.mark.parametrize(
    ("encoding", "declared"),
    [("utf-16", "utf-16"), ("utf-32", "utf-32")],
)
def test_stdlib_xml_fallback_accepts_benign_utf16_and_utf32(
    tmp_path: Path, encoding: str, declared: str
) -> None:
    hostile = _write(tmp_path / "Hostile.csproj", _ENTITY_CSPROJ)
    benign = tmp_path / "Benign.csproj"
    benign.write_bytes(
        _CSPROJ_WITH_DECL.format(encoding=declared).encode(encoding)
    )

    result = subprocess.run(
        [sys.executable, "-c", _FALLBACK_PARSE_PROBE, str(hostile), str(benign)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert "RESULT:" in result.stdout
    payload = json.loads(result.stdout.split("RESULT:", 1)[1].strip())
    assert payload["hostile_refs"] == []
    assert payload["hostile_ns"] is None
    assert payload["benign_refs"] == [
        str((tmp_path / "Other" / "Other.csproj").resolve())
    ]
    assert payload["benign_ns"] == "App"


def test_stdlib_xml_fallback_accepts_markup_in_comment_and_cdata(
    tmp_path: Path,
) -> None:
    hostile = _write(tmp_path / "Hostile.csproj", _ENTITY_CSPROJ)
    benign = _write(tmp_path / "Benign.csproj", _COMMENTED_CSPROJ)

    result = subprocess.run(
        [sys.executable, "-c", _FALLBACK_PARSE_PROBE, str(hostile), str(benign)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert "RESULT:" in result.stdout
    payload = json.loads(result.stdout.split("RESULT:", 1)[1].strip())
    assert payload["hostile_refs"] == []
    assert payload["hostile_ns"] is None
    assert payload["benign_refs"] == [
        str((tmp_path / "Other" / "Other.csproj").resolve())
    ]
    assert payload["benign_ns"] == "App"


def test_defusedxml_rejection_degrades_to_empty_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csproj = _write(tmp_path / "App.csproj", _ENTITY_CSPROJ)

    class _RejectingTree:
        ParseError = support_projects.ET.ParseError

        @staticmethod
        def fromstring(raw, **kwargs):
            del raw, kwargs
            raise ValueError("DTDForbidden")

    monkeypatch.setattr(support_projects, "_DEFUSED_XML", True)
    monkeypatch.setattr(support_projects, "ET", _RejectingTree)

    assert support_projects.parse_csproj_references(csproj) == (set(), None)


def test_find_csproj_files_skips_symlink_outside_scan_root(tmp_path: Path) -> None:
    outside = _write(tmp_path / "outside" / "Escaped.csproj", _CSPROJ)
    root = tmp_path / "project"
    inside = _write(root / "App.csproj", _CSPROJ)
    _symlink_or_skip(root / "Escaped.csproj", outside)

    found = support_projects.find_csproj_files(root)

    assert found == [inside.resolve()]


def test_find_csproj_files_skips_non_regular_entries(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "Directory.csproj").mkdir(parents=True)
    inside = _write(root / "App.csproj", _CSPROJ)

    assert support_projects.find_csproj_files(root) == [inside.resolve()]


def test_symlinked_project_assets_file_is_ignored(tmp_path: Path) -> None:
    project = tmp_path / "project"
    csproj = _write(project / "App.csproj", _CSPROJ)
    outside = _write(
        tmp_path / "outside" / "project.assets.json", _assets_payload()
    )
    assets = project / "obj" / "project.assets.json"
    _symlink_or_skip(assets, outside)

    assert support_projects.parse_project_assets_references(csproj) == set()


def test_assets_file_under_symlinked_obj_outside_project_is_ignored(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    csproj = _write(project / "App.csproj", _CSPROJ)
    outside_obj = tmp_path / "outside" / "obj"
    _write(outside_obj / "project.assets.json", _assets_payload())
    _symlink_or_skip(project / "obj", outside_obj, is_dir=True)

    assert support_projects.parse_project_assets_references(csproj) == set()


def test_assets_file_references_inside_project_are_parsed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    csproj = _write(project / "App.csproj", _CSPROJ)
    other = _write(project / "Other" / "Other.csproj", _CSPROJ)
    _write(project / "obj" / "project.assets.json", _assets_payload())

    assert support_projects.parse_project_assets_references(csproj) == {
        other.resolve()
    }


def test_symlinked_assets_file_inside_project_is_parsed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    csproj = _write(project / "App.csproj", _CSPROJ)
    other = _write(project / "Other" / "Other.csproj", _CSPROJ)
    real_assets = _write(project / "real" / "project.assets.json", _assets_payload())
    link = project / "obj" / "project.assets.json"
    _symlink_or_skip(link, real_assets)

    assert support_projects.parse_project_assets_references(csproj) == {
        other.resolve()
    }


def test_oversized_project_assets_file_is_ignored(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    csproj = _write(tmp_path / "App.csproj", _CSPROJ)
    assets = tmp_path / "obj" / "project.assets.json"
    assets.parent.mkdir(parents=True)
    with assets.open("wb") as handle:
        handle.write(b" " * (support_projects.MAX_PROJECT_ASSETS_BYTES + 1))
        handle.write(_assets_payload().encode("utf-8"))

    with caplog.at_level(logging.WARNING, logger=support_projects.__name__):
        assert support_projects.parse_project_assets_references(csproj) == set()

    assert any(
        "oversized assets file" in record.getMessage() for record in caplog.records
    )


def test_csproj_with_entity_declaration_is_rejected(tmp_path: Path) -> None:
    csproj = _write(tmp_path / "App.csproj", _ENTITY_CSPROJ)

    refs, root_ns = support_projects.parse_csproj_references(csproj)

    assert refs == set()
    assert root_ns is None


def test_oversized_csproj_is_ignored(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    csproj = tmp_path / "App.csproj"
    with csproj.open("wb") as handle:
        handle.write(b" " * (support_projects.MAX_CSPROJ_BYTES + 1))
        handle.write(_CSPROJ.encode("utf-8"))

    with caplog.at_level(logging.WARNING, logger=support_projects.__name__):
        refs, root_ns = support_projects.parse_csproj_references(csproj)

    assert refs == set()
    assert root_ns is None
    assert any(
        "oversized project file" in record.getMessage() for record in caplog.records
    )
