"""Coverage file reads are anchored at the project root, and their losses counted.

Two defects the same helper caused, measured on real scan output:

* **Anchoring.** ``read_coverage_file`` opened ``Path(filepath)``. The coverage
  population is keyed project-root-relative (that is the discovery contract), so
  a scan started outside the project root resolved ``pkg/a.py`` against the
  process CWD, found nothing, and every read failed. The heuristics treat a
  failed read as "not testable, no imports", the file drops out of the scorable
  population, and the *Test health* dimension vanished from the score while the
  overall score rose -- from the same tree, with the same flags, from a
  different directory.
* **Silent loss.** Even with the anchor fixed, a file that genuinely cannot be
  read (invalid UTF-8, dangling symlink, a directory named ``foo.py``)
  disappeared from the measured population with one line on stderr and no
  coverage record. ``scan_coverage`` still said ``full / 1.0``, so a scan that
  measured three quarters of its tree reported the confidence of one that
  measured all of it.

The second half is the ledger: ``track_coverage_read_loss`` records what the
heuristics attempted and what refused, and the scan drains it into a reduced
``test_coverage`` record.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from amussis.engine.detectors.test_coverage import io as io_mod
from amussis.engine.detectors.test_coverage.io import (
    CoverageReadLoss,
    read_coverage_file,
    track_coverage_read_loss,
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project root with one readable source, plus a CWD outside it.

    ``AMUSSIS_ROOT`` is what the CLI itself sets when you run
    ``amussis --path <elsewhere>/proj`` from anywhere else, so this is the
    real shape of the failing invocation rather than a synthetic one.

    The root is handed back resolved. ``read_coverage_file`` anchors through
    ``resolve_scan_file``, which resolves symlinks, so every ledger key below is
    a resolved path; comparing it against an unresolved root string agrees only
    because pytest 9.x resolves ``tmp_path`` for us -- an unrelated internal
    this suite must not lean on. A root reached through a symlink breaks the
    unresolved form outright, which ``test_a_root_reached_via_a_symlink_still_
    keys_the_resolved_path`` pins.
    """
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    root = root.resolve()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.chdir(outside)
    return root


# ── Anchoring ──────────────────────────────────────────────────────────────


def test_a_project_relative_key_reads_from_a_foreign_cwd(project: Path) -> None:
    """The population key means "relative to the project", wherever we stand."""
    result = read_coverage_file("pkg/a.py", context="loc_count")

    assert result.ok is True
    assert "def a()" in result.content


def test_the_same_key_reads_identically_from_inside_the_root(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One file, one content: the CWD must not be an input to the read."""
    from_outside = read_coverage_file("pkg/a.py", context="loc_count")
    monkeypatch.chdir(project)
    from_root = read_coverage_file("pkg/a.py", context="loc_count")

    assert from_outside.content == from_root.content == "def a():\n    return 1\n"


def test_a_missing_file_reports_the_error_instead_of_returning_empty(
    project: Path,
) -> None:
    """``ok=False`` carries the kind, so the ledger can name it."""
    result = read_coverage_file("pkg/gone.py", context="loc_count")

    assert result.ok is False
    assert result.content == ""
    assert result.error_kind == "FileNotFoundError"


# ── Ledger ─────────────────────────────────────────────────────────────────


def test_the_ledger_counts_attempted_and_failed_reads(project: Path) -> None:
    (project / "pkg" / "bad.py").write_bytes(b"\xff\xfe\x00 not utf-8\n")
    (project / "pkg" / "fake.py").mkdir()

    with track_coverage_read_loss() as loss:
        read_coverage_file("pkg/a.py", context="loc_count")
        read_coverage_file("pkg/bad.py", context="loc_count")
        read_coverage_file("pkg/fake.py", context="loc_count")
        # Same file, two call sites: the population is a set, not a tally.
        read_coverage_file("pkg/bad.py", context="imports")

    assert loss.attempted == {
        str(project / "pkg" / "a.py"),
        str(project / "pkg" / "bad.py"),
        str(project / "pkg" / "fake.py"),
    }
    # Opening a directory raises EISDIR on POSIX; on Windows the same open is
    # refused as errno 13 (PermissionError). The ledger records the exception
    # class the read actually raised, so the expectation follows the host.
    directory_error = "PermissionError" if os.name == "nt" else "IsADirectoryError"
    assert loss.failures == {
        str(project / "pkg" / "bad.py"): "UnicodeDecodeError",
        str(project / "pkg" / "fake.py"): directory_error,
    }
    assert loss.unreadable_count == 2
    assert loss.confidence == pytest.approx(0.33)


def test_a_dangling_symlink_is_recorded_under_the_path_it_resolves_to(
    project: Path,
) -> None:
    """The ledger names what the read actually attempted, not the link.

    ``resolve_scan_file`` resolves symlinks, so a dangling link reports its
    target. That is the honest name for the file that could not be opened.
    """
    target = project / "pkg" / "nowhere.py"
    (project / "pkg" / "broken.py").symlink_to(target)

    with track_coverage_read_loss() as loss:
        result = read_coverage_file("pkg/broken.py", context="loc_count")

    assert result.ok is False
    assert result.error_kind == "FileNotFoundError"
    assert loss.failures == {str(target): "FileNotFoundError"}


def test_a_root_reached_via_a_symlink_still_keys_the_resolved_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ledger records the resolved path when the root itself is a symlink.

    This is the shape the ``project`` fixture deliberately avoids: the root
    string carries a symlink component, so an unresolved comparison string and
    the recorded key name two different paths. Anchoring through
    ``resolve_scan_file`` resolves it -- the read succeeds (the point of the
    fix) and the key names the real file, which is what the reduced-coverage
    warning will later print to an operator.
    """
    real = tmp_path / "real"
    proj = real / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setenv("AMUSSIS_ROOT", str(link / "proj"))
    monkeypatch.chdir(tmp_path)

    with track_coverage_read_loss() as loss:
        result = read_coverage_file("pkg/a.py", context="loc_count")

    assert result.ok is True
    assert "def a()" in result.content
    assert loss.attempted == {str(proj / "pkg" / "a.py")}
    assert str(link / "proj" / "pkg" / "a.py") not in loss.attempted


def test_the_ledger_confidence_is_the_share_actually_read(project: Path) -> None:
    for name in ("b1.py", "b2.py", "b3.py"):
        (project / "pkg" / name).write_text("x = 1\n", encoding="utf-8")

    with track_coverage_read_loss() as loss:
        for name in ("a.py", "b1.py", "b2.py", "b3.py"):
            read_coverage_file(f"pkg/{name}", context="loc_count")
        read_coverage_file("pkg/gone.py", context="loc_count")

    assert len(loss.attempted) == 5
    assert loss.unreadable_count == 1
    assert loss.confidence == pytest.approx(0.8)


def test_an_empty_population_keeps_full_confidence() -> None:
    """A scope that read nothing has lost nothing -- do not invent a penalty."""
    with track_coverage_read_loss() as loss:
        pass

    assert loss.attempted == set()
    assert loss.failures == {}
    assert loss.unreadable_count == 0
    assert loss.confidence == 1.0


def test_reads_outside_a_tracked_scope_are_not_recorded(project: Path) -> None:
    """The heuristics stay usable from one-off call sites with no ledger."""
    read_coverage_file("pkg/gone.py", context="loc_count")

    assert io_mod._ACTIVE_READ_LOSS.get() is None


def test_a_nested_scope_does_not_see_the_outer_ledger(project: Path) -> None:
    """``--by-language`` scans in sequence; one language's failures must not
    land in another's record."""
    with track_coverage_read_loss() as outer:
        read_coverage_file("pkg/gone.py", context="loc_count")
        with track_coverage_read_loss() as inner:
            read_coverage_file("pkg/a.py", context="loc_count")

    assert outer.unreadable_count == 1
    assert inner.unreadable_count == 0
    assert inner.attempted == {str(project / "pkg" / "a.py")}


def test_the_scope_is_released_even_when_the_body_raises(project: Path) -> None:
    """A crashing phase must not leave a ledger attached to the process."""
    with pytest.raises(RuntimeError):
        with track_coverage_read_loss():
            read_coverage_file("pkg/gone.py", context="loc_count")
            raise RuntimeError("phase exploded")

    assert io_mod._ACTIVE_READ_LOSS.get() is None


# ── Ledger arithmetic ──────────────────────────────────────────────────────


def test_confidence_rounds_to_two_places_and_never_goes_negative() -> None:
    loss = CoverageReadLoss(attempted={"a", "b"}, failures={"a": "OSError", "b": "OSError"})
    assert loss.confidence == 0.0

    partial = CoverageReadLoss(
        attempted={f"f{i}" for i in range(3)}, failures={"f0": "UnicodeDecodeError"}
    )
    assert partial.confidence == pytest.approx(0.67)
