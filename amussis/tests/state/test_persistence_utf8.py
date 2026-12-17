"""State/plan persistence reads must decode UTF-8, matching the UTF-8 writes.

A text-mode ``Path.open()`` without an encoding uses the locale encoding. On a
host whose ANSI codepage is not UTF-8 (e.g. Windows cp1252) a document with raw
non-ASCII bytes -- an issue id or path with an accent -- is mis-decoded, so the
bounded document reader opens in binary and decodes UTF-8 explicitly.

A locale-forcing pin cannot discriminate on a UTF-8 host: CPython resolves the
default encoding through C-level state, not the ``locale`` module shims, so
both the fixed and unfixed readers return the same string here. These tests
therefore pin the *contract* directly -- every read opens binary (no locale
text decoding) and strict UTF-8 decoding rejects invalid bytes -- and assert
the decoded payload on top.
"""

from __future__ import annotations

from amussis.engine._state import persistence as state_persistence
from amussis.engine._state import persistence_io

from pathlib import Path

import pytest

from amussis.base.discovery import backup_rotation
from amussis.engine._plan import persistence as plan_persistence


@pytest.fixture
def require_binary_read(monkeypatch: pytest.MonkeyPatch):
    """Fail any text-mode read that could apply the locale codec."""
    seen: list[str] = []
    original = Path.open

    def _spy(self, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if "r" in mode:
            seen.append(mode)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _spy)
    return seen


def test_load_json_decodes_utf8(tmp_path: Path, require_binary_read) -> None:
    payload = tmp_path / "state.json"
    payload.write_bytes('{"name": "café"}'.encode("utf-8"))

    assert state_persistence._load_json(payload)["name"] == "café"
    assert require_binary_read
    assert all(mode == "rb" for mode in require_binary_read)


def test_read_plan_payload_decodes_utf8(
    tmp_path: Path, require_binary_read
) -> None:
    payload = tmp_path / "plan.json"
    payload.write_bytes('{"name": "café"}'.encode("utf-8"))

    assert plan_persistence._read_plan_payload(payload)["name"] == "café"
    assert require_binary_read
    assert all(mode == "rb" for mode in require_binary_read)


def test_read_document_text_rejects_invalid_utf8(tmp_path: Path) -> None:
    payload = tmp_path / "bad.json"
    payload.write_bytes(b'{"name": "\xff"}')

    with pytest.raises(UnicodeDecodeError):
        backup_rotation.read_document_text(payload)


def test_content_is_on_disk_reads_only_content_length_plus_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text("x" * 100, encoding="utf-8")
    original = Path.open
    sizes: list[int] = []

    class _Handle:
        def __init__(self, inner):
            self._inner = inner

        def read(self, size: int = -1) -> str:
            sizes.append(size)
            return self._inner.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()

    def _spy(self, *args, **kwargs):
        handle = original(self, *args, **kwargs)
        mode = args[0] if args else kwargs.get("mode", "r")
        return _Handle(handle) if "r" in mode else handle

    monkeypatch.setattr(Path, "open", _spy)

    assert persistence_io._content_is_on_disk(state_path, "abc") is False
    assert sizes == [4]


def test_rename_map_ignores_oversized_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from amussis.engine._state.rename_map import _read_document, v4_rename_for

    state_path = tmp_path / "state.json"
    state_path.write_text(
        '{"version": 3, "issues": {}}' + " " * 128, encoding="utf-8"
    )
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 32)

    assert _read_document(state_path) == {}
    assert v4_rename_for(state_path)("unused::abc::x") == "unused::abc::x"
