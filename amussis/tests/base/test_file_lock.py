"""The shared file lock refuses a symlinked lock path.

The lock name is *derived* from the document it guards (``state.json`` ->
``state.json.lock``), so a repository can ship a symlink at the derived name
that ``cli._refuse_untrusted_state_dir`` never inspects: that check looks at
the ``.amussis`` directory and its direct entries, not at sidecar names
below a nested state directory. Measured before the refusal: a scan with
``.amussis/rust/state-python.json.lock -> /tmp/.../lock`` exited 0 and
created the 0-byte target outside the scanned tree.
"""

from __future__ import annotations

import errno
import sys
from pathlib import Path

import pytest

from amussis.base import file_lock as file_lock_mod
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.base.file_lock import exclusive_file_lock


def _symlink_or_skip(
    link: Path, target: Path, *, target_is_directory: bool = False
) -> None:
    """Create a test symlink, skipping when the platform forbids it.

    Windows without Developer Mode (or the symlink privilege) raises instead
    of creating the link; the tests below are about symlink handling, so a
    skipped arm is the honest result there, not an error. Same guard as
    ``tests/commands/plan/test_triage_tooling_fixes.py``.
    """
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


def _symlinked_lock(tmp_path: Path) -> tuple[Path, Path]:
    """Create a lock path in a project pointing at an absent out-of-tree file."""
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "lock"
    link = project / "state.json.lock"
    _symlink_or_skip(link, target)
    return link, target


def _refusal(link: Path) -> CommandError:
    with pytest.raises(CommandError) as excinfo:
        with exclusive_file_lock(link, timeout=1.0, label="state"):
            pytest.fail("a symlinked lock path must not be acquired")

    error = excinfo.value
    assert error.exit_code == EXIT_FAILURE
    assert str(link) in error.message, error.message
    assert "symbolic link" in error.message, error.message
    assert "remove the link" in error.message.lower(), error.message
    return error


def _assert_refused(link: Path, target: Path) -> CommandError:
    error = _refusal(link)
    assert not target.exists(), "the lock target was created outside the tree"
    assert link.is_symlink(), "the refusal must not consume the shipped link"
    return error


@pytest.mark.parametrize("nofollow_branch", ["native", "lstat-fallback"])
def test_a_symlinked_lock_path_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nofollow_branch: str
) -> None:
    """Both the ``O_NOFOLLOW`` branch and the ``lstat`` fallback refuse.

    The fallback is what Windows takes (no ``os.O_NOFOLLOW``); pinning it here
    keeps that branch measured on a POSIX host instead of only at import time.
    """
    if nofollow_branch == "lstat-fallback":
        monkeypatch.setattr(file_lock_mod, "_NOFOLLOW_FLAG", 0)
    link, target = _symlinked_lock(tmp_path)

    _assert_refused(link, target)


def test_a_symlinked_lock_to_a_directory_gets_the_link_message(
    tmp_path: Path,
) -> None:
    """A link to a directory must not get the "delete the stale directory" remedy.

    The generic path treats ``lock_path.is_dir()`` as an unusable sidecar left
    behind by an interrupted command. For a shipped symlink that is the wrong
    diagnosis, and it is the message a user needs to act on correctly.
    """
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = project / "state.json.lock"
    _symlink_or_skip(link, outside, target_is_directory=True)

    with pytest.raises(CommandError) as excinfo:
        with exclusive_file_lock(link, timeout=1.0, label="state"):
            pytest.fail("a symlinked lock path must not be acquired")

    message = excinfo.value.message
    assert "symbolic link" in message, message
    assert "delete it" not in message, message


def test_freebsd_emlink_gets_the_symlink_message(tmp_path: Path) -> None:
    """FreeBSD reports EMLINK (not ELOOP) from ``O_NOFOLLOW`` on a symlink.

    The refusal is the kernel's on that platform; only the message depends on
    recognising the errno, so pin it without needing a BSD host.
    """
    lock_path = tmp_path / "state.json.lock"

    error = file_lock_mod.lock_error(
        lock_path,
        OSError(errno.EMLINK, "Too many links"),
        label="state",
    )

    assert "symbolic link" in error.message, error.message


def test_a_symlinked_lock_to_an_existing_file_is_not_locked(tmp_path: Path) -> None:
    """An existing out-of-tree target is refused, not opened and locked."""
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "lock"
    target.write_text("outside-untouched", encoding="utf-8")
    link = project / "state.json.lock"
    _symlink_or_skip(link, target)

    error = _refusal(link)
    assert "symbolic link" in error.message, error.message
    assert target.read_text(encoding="utf-8") == "outside-untouched"


def test_a_real_lock_path_still_acquires_and_releases(tmp_path: Path) -> None:
    """The refusal is scoped to links; an ordinary sidecar is unchanged."""
    lock_path = tmp_path / "state.json.lock"

    with exclusive_file_lock(lock_path, timeout=1.0, label="state"):
        assert lock_path.is_file()
        assert not lock_path.is_symlink()

    with exclusive_file_lock(lock_path, timeout=1.0, label="state"):
        pass


def test_scan_refuses_a_symlinked_derived_state_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The measured fixture: the command exits non-zero and writes no outside file.

    ``--state`` names a clean, inside-tree file; only the derived lock is a
    link. Before the refusal this scan exited 0 and created the target.
    """
    project = tmp_path / "project"
    state_dir = project / ".amussis" / "rust"
    state_dir.mkdir(parents=True)
    (project / "src").mkdir()
    (project / "src" / "app.py").write_text(
        "def f():\n    return 1\n", encoding="utf-8"
    )
    outside = tmp_path / "victim"
    outside.mkdir()
    target = outside / "lock"
    state_path = state_dir / "state-python.json"
    lock_path = state_path.with_suffix(".json.lock")
    _symlink_or_skip(lock_path, target)

    import amussis.cli as cli_mod

    monkeypatch.chdir(project)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            "--path",
            ".",
            "--state",
            ".amussis/rust/state-python.json",
            "--no-badge",
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_FAILURE
    assert not target.exists(), "the scan created the lock target outside the tree"
    transcript = capsys.readouterr()
    output = transcript.out + transcript.err
    assert "Could not open the state lock" in output, output
    assert "state-python.json.lock" in output, output
    assert "symbolic link" in output, output
    assert "Traceback" not in output, output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits only")
def test_a_new_lock_sidecar_is_created_owner_only(tmp_path: Path) -> None:
    """A freshly created lock sidecar must not be world-readable/executable."""
    lock_path = tmp_path / "state.json.lock"

    with exclusive_file_lock(lock_path, timeout=1.0, label="state"):
        assert (lock_path.stat().st_mode & 0o777) == 0o600
    assert (lock_path.stat().st_mode & 0o777) == 0o600
