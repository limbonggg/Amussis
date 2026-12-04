"""State/plan persistence reads must decode UTF-8, matching the UTF-8 writes.

``Path.read_text()`` without an encoding uses the locale encoding. On a host
whose ANSI codepage is not UTF-8 (e.g. Windows cp1252) a document containing
raw non-ASCII bytes -- an issue id or path with an accent -- is mis-decoded, so
the readers must pin the encoding explicitly.

A locale-forcing pin cannot discriminate on a UTF-8 host: CPython resolves the
default encoding through C-level state, not the ``locale`` module shims, so
both the fixed and unfixed readers return the same string here. These tests
therefore pin the *contract* directly -- each reader must hand ``encoding=``
to ``read_text`` rather than rely on the default -- and assert the decoded
payload on top.
"""

from __future__ import annotations

from amussis.engine._state import persistence as state_persistence

from pathlib import Path

import pytest

from amussis.engine._plan import persistence as plan_persistence


@pytest.fixture
def require_explicit_encoding(monkeypatch: pytest.MonkeyPatch):
    """Fail any read_text() that omits an explicit encoding."""
    seen: list[bool] = []
    original = Path.read_text

    def _spy(self, *args, **kwargs):
        seen.append("encoding" in kwargs or bool(args))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _spy)
    return seen


def test_load_json_decodes_utf8(tmp_path: Path, require_explicit_encoding) -> None:
    payload = tmp_path / "state.json"
    payload.write_bytes('{"name": "café"}'.encode("utf-8"))

    assert state_persistence._load_json(payload)["name"] == "café"
    assert all(require_explicit_encoding)


def test_read_snapshot_decodes_utf8(tmp_path: Path, require_explicit_encoding) -> None:
    payload = tmp_path / "snapshot.json"
    payload.write_bytes('{"name": "café"}'.encode("utf-8"))

    assert state_persistence._read_snapshot(payload) == '{"name": "café"}'
    assert all(require_explicit_encoding)


def test_read_plan_payload_decodes_utf8(tmp_path: Path, require_explicit_encoding) -> None:
    payload = tmp_path / "plan.json"
    payload.write_bytes('{"name": "café"}'.encode("utf-8"))

    assert plan_persistence._read_plan_payload(payload)["name"] == "café"
    assert all(require_explicit_encoding)
