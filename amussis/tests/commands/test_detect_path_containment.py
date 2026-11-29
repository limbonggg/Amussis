"""Fail-closed contract for ``detect --path`` outside the active project.

``detect`` is read-only, but its parsing paths share the scan's parse cache.
Today the cache boundary is the unbound fallback (the project root), so an
existing target outside it is handled inconsistently and never as a refusal:

* ``detect dupes --lang rust`` refuses every file inside the cache, the
  extractor returns an empty list, and the command prints
  "No duplicate functions found." and exits 0 — a refusal rendered as success.
* ``detect deps`` and ``detect orphaned`` do not consult the cache at all
  (their Rust builders read text directly), so they walk the outside tree and
  print a real graph / clean verdict, exiting 0.

Both outcomes tell the caller the tree is clean when nothing about the
boundary was decided. This module pins the contract Main chose: an outside
``--path`` is refused like ``scan`` refuses one — ``TargetOutsideProjectError``
(``EXIT_USAGE``, exit 2), "outside the active project root" on stderr with the
target and project named, and no success-shaped verdict on stdout. The refusal
must happen before the detector runs, so it applies to every ``detect`` command,
cache-backed or not.

The per-file logger warnings on stderr are NOT the contract: today the dupes
path already prints "the path resolves outside the scanned tree" while still
exiting 0 with a clean verdict, so the assertions anchor on the exit code and
the absence of the success line, with the refusal text as an additional
condition.

The assertions are on the process observable surface only (exit code, stdout,
stderr) and drive ``python -m amussis`` as a real subprocess, the same way
``tests/security/test_exit_codes_end_to_end.py`` does.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.base.exception_sets import EXIT_USAGE

#: Repository root, prepended to ``PYTHONPATH`` so the child imports this
#: checkout rather than whatever ``amussis`` happens to be installed.
REPO_ROOT = Path(__file__).resolve().parents[3]


def _rust_project(tmp_path: Path) -> Path:
    """A minimal project that is the active root for the child process."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "lib.rs").write_text("pub fn in_tree() {}\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "containment"\n', encoding="utf-8"
    )
    return root


def _outside_trees(tmp_path: Path) -> dict[str, Path]:
    """Two outside targets: one with duplicate bodies, one with a real edge."""
    outside = tmp_path / "outside"
    dupes = outside / "dupes"
    dupes.mkdir(parents=True)
    (dupes / "one.rs").write_text(
        "pub fn same_name() {\n    let value = 1;\n    value;\n}\n",
        encoding="utf-8",
    )
    (dupes / "two.rs").write_text(
        "pub fn other_name() {\n    let value = 1;\n    value;\n}\n",
        encoding="utf-8",
    )

    linked = outside / "linked"
    linked.mkdir()
    (linked / "main.rs").write_text(
        "mod helper;\nfn main() { helper::run(); }\n", encoding="utf-8"
    )
    (linked / "helper.rs").write_text("pub fn run() {}\n", encoding="utf-8")
    return {"dupes": dupes, "linked": linked}


def _invoke(*argv: str, cwd: Path, operator_config: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["NO_COLOR"] = "1"
    env["AMUSSIS_ROOT"] = str(cwd)
    # The operator config lives outside the project so nothing the child does
    # can read or write a developer's real operator settings.
    env["AMUSSIS_OPERATOR_CONFIG"] = str(operator_config)
    return subprocess.run(
        [sys.executable, "-m", "amussis", *argv],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def _assert_refused(
    proc: subprocess.CompletedProcess[str],
    *,
    target: Path,
    project: Path,
    success_markers: tuple[str, ...],
) -> None:
    """The one contract: usage exit, boundary named on stderr, no clean verdict."""
    assert proc.returncode == EXIT_USAGE, (
        f"expected exit {EXIT_USAGE} for an outside --path, got "
        f"{proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    stderr = proc.stderr.lower()
    assert "outside the active project root" in stderr, (
        f"refusal must use the scan refusal vocabulary:\n{proc.stderr}"
    )
    assert str(target.resolve()) in proc.stderr, (
        f"refusal must name the target:\n{proc.stderr}"
    )
    assert str(project.resolve()) in proc.stderr, (
        f"refusal must name the active project:\n{proc.stderr}"
    )
    for marker in success_markers:
        assert marker not in proc.stdout, (
            f"a refused target must not print a clean verdict:\n{proc.stdout}"
        )


def test_detect_dupes_refuses_a_path_outside_the_project(tmp_path: Path) -> None:
    """Today: every file is refused by the cache, the extractor returns [], and
    the command prints "No duplicate functions found." with exit 0."""
    project = _rust_project(tmp_path)
    target = _outside_trees(tmp_path)["dupes"]

    proc = _invoke(
        "--lang",
        "rust",
        "detect",
        "dupes",
        "--path",
        str(target),
        cwd=project,
        operator_config=tmp_path / "operator-config.json",
    )

    _assert_refused(
        proc,
        target=target,
        project=project,
        success_markers=("No duplicate functions found.",),
    )


def test_detect_deps_refuses_a_path_outside_the_project(tmp_path: Path) -> None:
    """Today: Rust's dep builder reads text directly (no parse cache), so the
    outside tree is walked and a real graph is printed at exit 0. The pin is the
    missing outside-``--path`` gate, not an empty graph from refused reads."""
    project = _rust_project(tmp_path)
    target = _outside_trees(tmp_path)["linked"]

    proc = _invoke(
        "--lang",
        "rust",
        "detect",
        "deps",
        "--path",
        str(target),
        cwd=project,
        operator_config=tmp_path / "operator-config.json",
    )

    _assert_refused(
        proc,
        target=target,
        project=project,
        success_markers=("Dependency graph:", "No Rust dependencies detected."),
    )


def test_detect_orphaned_refuses_a_path_outside_the_project(tmp_path: Path) -> None:
    """Today: the graph is built from the outside tree with plain reads and the
    command prints "No orphaned files found." at 0. There is no second
    extractor-based ``detect`` command (``dupes`` is the only one), so this
    graph-backed command carries the same boundary contract."""
    project = _rust_project(tmp_path)
    target = _outside_trees(tmp_path)["linked"]

    proc = _invoke(
        "--lang",
        "rust",
        "detect",
        "orphaned",
        "--path",
        str(target),
        cwd=project,
        operator_config=tmp_path / "operator-config.json",
    )

    _assert_refused(
        proc,
        target=target,
        project=project,
        success_markers=("No orphaned files found.", "Orphaned files:"),
    )


def test_detect_dupes_still_runs_on_a_path_inside_the_project(
    tmp_path: Path,
) -> None:
    """The gate must not swallow the legitimate case: an in-project ``--path``
    still parses and reports a verdict (duplicates here), at exit 0."""
    project = _rust_project(tmp_path)
    shared = (
        "pub fn shared() {\n"
        "    let value = 1;\n"
        "    value;\n"
        "}\n"
    )
    (project / "src" / "one.rs").write_text(shared, encoding="utf-8")
    (project / "src" / "two.rs").write_text(shared, encoding="utf-8")

    proc = _invoke(
        "--lang",
        "rust",
        "detect",
        "dupes",
        "--path",
        "src",
        cwd=project,
        operator_config=tmp_path / "operator-config.json",
    )

    assert proc.returncode == 0, proc.stderr
    assert "Duplicate functions:" in proc.stdout, proc.stdout
    assert "No duplicate functions found." not in proc.stdout
