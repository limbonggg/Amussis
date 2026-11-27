"""``detect unused --json`` speaks project-relative paths, like the human form.

Python's unused detector returns the spelling its linter reported: ruff emits
an absolute ``filename`` (and pyflakes whatever directory it ran under), while
the human branch prints ``rel()`` and the TypeScript detector already stores
project-relative files.  So for one request the two channels described the
same finding with two different paths and a harness could reconcile neither
with the other.  Normalization lives at the CLI serialization boundary
(``languages/python/commands.cmd_unused``): the payload's ``file`` is stated
relative to the project root, the source entry is copied rather than rewritten
(the scan consumes the same dicts), and every other field -- ``line``,
``col``, ``name``, ``category`` -- plus ``count`` passes through untouched.

These are real-CLI pins: ``cli.main`` parses the invocation, resolves the
language and dispatches the registered ``cmd_unused``.  Only the external
linter invocation (``_try_ruff``) is faked, because the entry contract being
pinned starts after the linter has answered and the interpreter here need not
have ruff or pyflakes installed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import amussis.cli as cli_mod
import amussis.languages.python.detectors.unused as unused_mod


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fresh scannable python project with the CWD at its root."""
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "proj"\n', encoding="utf-8")
    (root / "src" / "app.py").write_text("import os\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.setenv("AMUSSIS_NO_BADGE", "1")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def ruff_reports_absolute(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the linter seam answer exactly as ruff spells a finding: absolute."""

    def fake_try_ruff(path: Path, category: str) -> list[dict]:
        del path, category
        return [
            {
                "file": str(project / "src" / "app.py"),
                "line": 1,
                "col": 8,
                "name": "os",
                "category": "imports",
            }
        ]

    monkeypatch.setattr(unused_mod, "_try_ruff", fake_try_ruff)


@pytest.fixture
def invoke(project: Path, capsys):
    """Run the real CLI in *project*; return ``(exit_code, stdout, stderr)``."""
    original = sys.argv

    def _run(*argv: str) -> tuple[int, str, str]:
        sys.argv = ["amussis", *argv]
        try:
            try:
                cli_mod.main()
                code = 0
            except SystemExit as exc:
                code = int(exc.code or 0)
        finally:
            sys.argv = original
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


@pytest.mark.parametrize(
    "path_args", [(), ("--path", ".")], ids=["default-path", "explicit-path"]
)
def test_human_and_json_agree_on_the_project_relative_path(
    invoke,
    ruff_reports_absolute: None,
    project: Path,
    path_args: tuple[str, ...],
) -> None:
    code, human, human_err = invoke("--lang", "python", "detect", "unused", *path_args)
    assert code == 0, human_err
    assert "Unused symbols: 1" in human
    assert "src/app.py:1  imports: os" in human
    # The human channel never showed the linter's absolute spelling, and the
    # machine channel must not either.
    absolute = str(project / "src" / "app.py")
    assert absolute not in human

    code, out, err = invoke(
        "--lang", "python", "detect", "unused", "--json", *path_args
    )
    assert code == 0, err
    document = json.loads(out)
    assert document["count"] == 1
    entry = document["entries"][0]
    assert entry == {
        "file": "src/app.py",
        "line": 1,
        "col": 8,
        "name": "os",
        "category": "imports",
    }
    # The agreement is the contract: the path the JSON reports is the path
    # the human line printed.
    assert f"  {entry['file']}:{entry['line']}  " in human
    assert absolute not in out
