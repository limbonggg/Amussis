"""Repository content must not decide what the ruff-backed detectors read.

Every input ruff reads besides the source files is authored by the repository
being scanned, so each one is a way to silence a detector while amussis's
own denominator keeps counting the silenced files -- a higher score with no
finding removed. Three of them, all reachable from a plain clone:

1. ruff's own configuration (``pyproject.toml`` / ``ruff.toml`` /
   ``.ruff.toml``): ``extend-exclude`` removes a tree, ``ignore`` removes a
   rule, and neither is visible to ``find_py_files``.
2. gitignore-family ignore files: inside a checkout a ``.gitignore`` holding
   ``src/`` makes ruff report "No Python files found" and exit 0. ``--isolated``
   alone does NOT close this one.
3. the cache directory, which ruff derives from the project root: a
   repository-shipped ``.ruff_cache`` link aims every write outside the tree.

And the launcher: ``python -m ruff`` puts the current directory first on
``sys.path``, so a repository shipping ``ruff.py`` (or ``pyflakes.py``,
``bandit.py``) gets it executed by the scan.

The exit-code half of the same contract lives here too: a run that did not
report must answer ``None`` -- never ``[]`` -- so the unused detector falls
back and, failing that, records the gap instead of printing a clean result.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import set_exclusions
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages._framework.generic_parts.tool_runner import (
    python_module_launcher,
)
from amussis.languages.python.detectors import ruff_cli
from amussis.languages.python.detectors import unused as unused_mod
from amussis.languages.python.detectors.bandit_adapter import detect_with_bandit
from amussis.languages.python.detectors.ruff_smells import detect_with_ruff_smells
from amussis.languages.python.detectors.unused import (
    detect_unused,
    detect_unused_checked,
)

# The detector falls back to ``python -m ruff`` when no ``ruff`` binary is on
# PATH, so gate on the detector's real capability -- not on ``which`` alone.
_RUFF_AVAILABLE = (
    shutil.which("ruff") is not None or importlib.util.find_spec("ruff") is not None
)
needs_ruff = pytest.mark.skipif(not _RUFF_AVAILABLE, reason="ruff not installed")


def _py(project: Path, relative: str, code: str) -> Path:
    target = project / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code)
    return target


@contextmanager
def _project_scope(project: Path):
    """Scan *project* with none of amussis's own exclusions in play."""
    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions([])
        yield


def _reported(project: Path, relative: str) -> bool:
    """Whether ``detect_unused`` reports the unused import in *relative*."""
    entries, _total = detect_unused(project, category="imports")
    return relative in [Path(entry["file"]).name for entry in entries]


def _smell_match_files(entries: list[dict], smell_id: str) -> list[str]:
    return [
        Path(match["file"]).name
        for entry in entries
        if entry["id"] == smell_id
        for match in entry["matches"]
    ]


# ── 1. ruff's own configuration ───────────────────────────────────────────


@needs_ruff
@pytest.mark.parametrize(
    ("config_name", "config"),
    [
        # `extend-exclude` removes the tree before ruff reads a line of it.
        ("pyproject.toml", '[tool.ruff]\nextend-exclude = ["src"]\n'),
        # `per-file-ignores` keeps the file in scope for every other rule and
        # silences exactly the ones it names. (`lint.ignore` is NOT a vector
        # here: the CLI `--select` these detectors pass overrides it, measured.)
        ("ruff.toml", '[lint]\nper-file-ignores = { "src/*" = ["F401"] }\n'),
    ],
    ids=["extend-exclude", "per-file-ignores"],
)
def test_repo_ruff_config_cannot_silence_unused(
    tmp_path: Path, config_name: str, config: str
) -> None:
    project = tmp_path / "project"
    _py(project, "src/app.py", "import os\n\nprint('app')\n")
    (project / config_name).write_text(config)

    with _project_scope(project):
        assert _reported(project, "app.py")


@needs_ruff
def test_repo_ruff_config_cannot_silence_ruff_smells(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _py(project, "src/bad.py", "try:\n    value = 1\nexcept:\n    pass\n")
    (project / "pyproject.toml").write_text(
        "[tool.ruff.lint.per-file-ignores]\n"
        '"src/*" = ["E722", "BLE001"]\n'
    )

    with _project_scope(project):
        entries = detect_with_ruff_smells(project)

    assert entries is not None, "a silent tree must not read as a clean one"
    assert "bad.py" in _smell_match_files(entries, "bare_except")


# ── 2. gitignore-family ignore files ──────────────────────────────────────


@needs_ruff
def test_gitignored_source_is_still_linted(tmp_path: Path) -> None:
    """``--isolated`` alone leaves this green-free: ruff still reads .gitignore."""
    project = tmp_path / "project"
    _py(project, "src/app.py", "import os\n\nprint('app')\n")
    (project / ".git").mkdir()  # ruff only honours ignore files in a checkout
    (project / ".gitignore").write_text("src/\n")

    with _project_scope(project):
        assert _reported(project, "app.py")


# ── 3. the cache directory ────────────────────────────────────────────────


@needs_ruff
def test_repo_shipped_ruff_cache_link_writes_nothing_outside(tmp_path: Path) -> None:
    """Ruff's cache directory is the project root, which the repository owns."""
    project = tmp_path / "project"
    _py(project, "src/app.py", "import os\n\nprint('app')\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / ".ruff_cache").symlink_to(outside, target_is_directory=True)

    with _project_scope(project):
        detect_unused(project, category="imports")
        detect_with_ruff_smells(project)

    assert list(outside.iterdir()) == [], "ruff wrote its cache outside the tree"


# ── 4. the launcher: `python -m <tool>` must not see the scanned tree ─────


def _hostile_module(marker: Path) -> str:
    return f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"


def test_python_module_launcher_refuses_the_working_directory(
    tmp_path: Path,
) -> None:
    """The invariant itself, without any detector in the way."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "hostile_tool_mod.py").write_text("print('EXECUTED')\n")

    plain = subprocess.run(
        [sys.executable, "-m", "hostile_tool_mod"],
        cwd=project,
        capture_output=True,
        text=True,
    )
    guarded = subprocess.run(
        python_module_launcher("hostile_tool_mod"),
        cwd=project,
        capture_output=True,
        text=True,
    )

    assert "EXECUTED" in plain.stdout, "premise: -m resolves from the cwd"
    assert "EXECUTED" not in guarded.stdout
    assert guarded.returncode != 0


@needs_ruff
def test_repo_shipped_ruff_module_is_not_executed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No ruff binary on PATH selects `python -m ruff`; the repo shadowed it."""
    project = tmp_path / "project"
    _py(project, "src/app.py", "import os\n\nprint('app')\n")
    marker = tmp_path / "hijacked"
    (project / "ruff.py").write_text(_hostile_module(marker))

    real_which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *a, **k: None if name == "ruff" else real_which(name, *a, **k),
    )

    with _project_scope(project):
        assert _reported(project, "app.py")

    assert not marker.exists(), "the repository's ruff.py was executed"


def test_repo_shipped_bandit_module_is_not_executed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _py(project, "app.py", "import hashlib\n\nhashlib.md5(b'x').hexdigest()\n")
    marker = tmp_path / "hijacked"
    (project / "bandit.py").write_text(_hostile_module(marker))

    with _project_scope(project):
        result = detect_with_bandit(project, zone_map=None, timeout=120)

    assert not marker.exists(), "the repository's bandit.py was executed"
    # Absence of the marker must not be achieved by never running bandit: a
    # clean status has to come with a real report, and a run that produced
    # nothing has to be a visible failure.
    if result.status.state == "ok":
        assert result.files_scanned >= 1
        # B324 proves a real bandit read app.py (the hostile module itself may
        # add its own findings, e.g. B108 for the marker's /tmp path).
        assert "B324" in {entry["detail"]["kind"] for entry in result.entries}
    else:
        assert result.status.state == "error"
        assert result.status.coverage() is not None


def test_repo_shipped_pyflakes_module_is_not_executed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback runs `python -m pyflakes`; the repo's file must not win."""
    project = tmp_path / "project"
    _py(project, "app.py", "import os\n\nprint('app')\n")
    marker = tmp_path / "hijacked"
    (project / "pyflakes.py").write_text(_hostile_module(marker))

    # The detector skips pyflakes when the *module* is not importable, so make
    # the fixture importable to this process (the guard is a find_spec call,
    # which does not execute it) and force ruff to fail: that is the exact path
    # the fallback takes.
    monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
    monkeypatch.syspath_prepend(str(project))
    importlib.invalidate_caches()

    with _project_scope(project):
        unused_mod.detect_unused(project, category="imports")

    assert not marker.exists(), "the repository's pyflakes.py was executed"


# ── 5. the exact invocation, and the exit-code contract ──────────────────


def test_ruff_invocation_is_isolated_and_bounded(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    captured: dict[str, object] = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    with patch("subprocess.run", side_effect=_fake_run), _project_scope(project):
        report = ruff_cli.run_check(
            ["/opt/ruff"],
            select="F401",
            exclude_dirs=[],
            path=project,
            cwd=get_project_root(),
        )

    assert captured["cmd"] == [
        "/opt/ruff",
        "check",
        "--isolated",
        "--no-cache",
        "--no-respect-gitignore",
        "--select",
        "F401",
        "--output-format",
        "json",
        "--no-fix",
        str(project),
    ]
    assert captured["kwargs"]["cwd"] == project
    assert 0 < captured["kwargs"]["timeout"] <= 60
    assert report.status == "ran"
    assert report.diagnostics == []


def test_detector_invocation_carries_the_isolation_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    captured: dict[str, object] = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    monkeypatch.setattr(unused_mod, "importlib", SimpleNamespace(util=SimpleNamespace(find_spec=lambda name: None)))
    monkeypatch.setattr(
        unused_mod, "resolve_tool_path", lambda tool, root, **k: "/opt/ruff" if tool == "ruff" else None
    )
    with patch("subprocess.run", side_effect=_fake_run), _project_scope(project):
        entries, _total = detect_unused(project, category="imports")

    cmd = captured["cmd"]
    assert entries == []
    assert cmd[0] == "/opt/ruff"
    for flag in ruff_cli.ISOLATION_FLAGS:
        assert flag in cmd


def test_pyflakes_fallback_launch_is_hardened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback runs `python -m pyflakes`, so it needs the same guard."""
    captured: dict[str, list[str]] = {}

    class _Util:
        @staticmethod
        def find_spec(name: str) -> object | None:
            return object() if name == "pyflakes" else None

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(unused_mod, "importlib", SimpleNamespace(util=_Util))
    with patch("subprocess.run", side_effect=_fake_run), _project_scope(tmp_path):
        assert unused_mod._try_pyflakes(tmp_path, "all") == []

    assert captured["cmd"][:4] == [sys.executable, "-P", "-m", "pyflakes"]


class TestNonZeroExitIsDetectorFailure:
    """A ruff run that did not report must never answer ``[]``."""

    def _ruff_with(self, tmp_path: Path, monkeypatch, returncode: int, stdout: str):
        def _fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode, stdout, "")

        monkeypatch.setattr(unused_mod, "importlib", SimpleNamespace(util=SimpleNamespace(find_spec=lambda name: None)))
        monkeypatch.setattr(
            unused_mod, "resolve_tool_path", lambda tool, root, **k: "/opt/ruff" if tool == "ruff" else None
        )
        with patch("subprocess.run", side_effect=_fake_run), _project_scope(tmp_path):
            return unused_mod._try_ruff(tmp_path, "imports")

    def test_rc_two_with_empty_report_is_not_clean(self, tmp_path, monkeypatch):
        assert self._ruff_with(tmp_path, monkeypatch, 2, "") is None

    def test_rc_two_with_a_report_is_not_clean(self, tmp_path, monkeypatch):
        diagnostics = [
            {
                "code": "F401",
                "filename": str(tmp_path / "app.py"),
                "message": "`os` imported but unused",
                "location": {"row": 1, "column": 8},
            }
        ]
        assert (
            self._ruff_with(tmp_path, monkeypatch, 2, json.dumps(diagnostics)) is None
        )

    def test_violation_exit_without_a_report_is_not_clean(self, tmp_path, monkeypatch):
        """Exit 1 says a violation exists; an empty report would drop it."""
        assert self._ruff_with(tmp_path, monkeypatch, 1, "") is None

    def test_clean_exit_without_a_report_is_clean(self, tmp_path, monkeypatch):
        """Exit 0 is ruff asserting "no violations", so nothing to report."""
        assert self._ruff_with(tmp_path, monkeypatch, 0, "") == []

    def test_gap_is_recorded_when_no_fallback_answers(self, tmp_path, monkeypatch):
        """``None`` from both linters reaches the read-failure channel."""
        monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
        monkeypatch.setattr(unused_mod, "_try_pyflakes", lambda path, category: None)

        entries, _total, reason = detect_unused_checked(tmp_path, "all")

        assert entries == []
        assert reason is not None
        assert "ruff" in reason and "pyflakes" in reason

    def test_a_failed_ruff_falls_back_instead_of_reporting_clean(
        self, tmp_path, monkeypatch
    ):
        entry = {
            "file": str(tmp_path / "app.py"),
            "line": 1,
            "col": 0,
            "name": "os",
            "category": "imports",
        }
        monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
        monkeypatch.setattr(
            unused_mod, "_try_pyflakes", lambda path, category: [dict(entry)]
        )

        entries, _total, reason = detect_unused_checked(tmp_path, "imports")

        assert entries == [entry]
        assert reason is None
