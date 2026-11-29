"""Atomic writes must not change the file's permissions.

``atomic_write_bytes`` and ``safe_write_text`` write a temp file and rename it
over the destination. ``tempfile.mkstemp`` creates that temp with mode 0600,
and ``os.replace`` carries the temp's mode onto the destination -- so every
atomic write silently downgraded the file it replaced:

- a 0644 source file rewritten by a fixer came back 0600;
- a 0755 helper script came back 0600;
- ``move`` did the same to every file it relocated.

Nothing failed, because 0600 is still readable by its owner. The damage shows
up later: another user or process that could read the file no longer can, and
a repository's own scripts stop being executable.

The fix is at the helper, not at the call sites: preserve the destination's
mode when it exists, and give a new file what a plain ``open(..., "w")`` would
have produced. ``kotlin/fixers.py`` used to hand-compensate with its own
``stat``/``chmod`` pair; that workaround is gone, and
``lang/common/test_kotlin_ktlint.py`` still pins the result.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from amussis.base.discovery import file_paths
from amussis.base.discovery.file_paths import atomic_write_bytes, safe_write_text

WRITERS = [
    pytest.param(lambda p, text: safe_write_text(p, text), id="safe_write_text"),
    pytest.param(lambda p, text: atomic_write_bytes(p, text.encode()), id="atomic_write_bytes"),
]

# Windows has no permission bits: st_mode is always 0o100666.
posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows has no POSIX permission bits"
)


@posix_only
@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("mode", [0o644, 0o755, 0o600, 0o640, 0o664])
def test_existing_destination_mode_is_preserved(tmp_path: Path, writer, mode: int) -> None:
    target = tmp_path / "target.txt"
    target.write_text("old\n")
    os.chmod(target, mode)

    writer(target, "new\n")

    assert target.read_text() == "new\n"
    assert stat.S_IMODE(target.stat().st_mode) == mode


@posix_only
@pytest.mark.parametrize("writer", WRITERS)
def test_new_file_gets_the_umask_default(tmp_path: Path, writer) -> None:
    """A file the tool creates must look like one the user created.

    ``mkstemp``'s 0600 is a private-mode default for scratch files; applying it
    to a project artifact makes the tool's output unreadable to anyone else in
    a shared checkout.
    """
    target = tmp_path / "fresh.txt"
    assert not target.exists()

    writer(target, "hello\n")

    expected = 0o666 & ~file_paths._PROCESS_UMASK
    assert stat.S_IMODE(target.stat().st_mode) == expected


@posix_only
@pytest.mark.parametrize("writer", WRITERS)
def test_repeated_writes_keep_the_mode(tmp_path: Path, writer) -> None:
    """The second write sees a destination that exists, and must keep its mode."""
    target = tmp_path / "repeat.txt"
    target.write_text("v1\n")
    os.chmod(target, 0o755)

    for _ in range(3):
        writer(target, "v2\n")

    assert stat.S_IMODE(target.stat().st_mode) == 0o755


@posix_only
def test_symlink_destination_is_still_replaced_not_followed(tmp_path: Path) -> None:
    """The security property the rename exists for must survive the chmod.

    ``os.chmod`` on the *temp* path, not the destination, is what keeps this
    true: chmodding the destination would follow the symlink and change the
    mode of the file outside the project.
    """
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n")
    os.chmod(outside, 0o644)
    link = tmp_path / "state.json"
    link.symlink_to(outside)

    safe_write_text(link, "replaced\n")

    assert not link.is_symlink(), "the symlink must be replaced by a regular file"
    assert link.read_text() == "replaced\n"
    assert outside.read_text() == "untouched\n"
    assert stat.S_IMODE(outside.stat().st_mode) == 0o644

@pytest.mark.parametrize("writer", WRITERS)
def test_interrupted_write_leaves_no_temp_file(tmp_path: Path, writer, monkeypatch) -> None:
    """A Ctrl-C during a state/plan write must not litter ``*.tmp`` beside it.

    Both writers commit with ``os.replace``; interrupting there (the last step
    before the file is visible) is the case the cleanup branch exists for. It
    used to catch only ``OSError``, so every interrupted scan left a temp file
    in ``.amussis/`` next to the file it was replacing.
    """

    def boom(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(file_paths.os, "replace", boom)

    with pytest.raises(KeyboardInterrupt):
        writer(tmp_path / "state.json", "content\n")

    assert list(tmp_path.glob("*.tmp")) == []
