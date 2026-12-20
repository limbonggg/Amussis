"""State/plan persistence reads must decode UTF-8, matching the UTF-8 writes.

``Path.read_text()`` without an encoding uses the locale encoding: on a host
whose ANSI codepage is not UTF-8 (e.g. Windows cp1252), a document containing
raw non-ASCII bytes -- an issue id or path with an accent -- was mis-decoded.
Both readers now go through ``read_document_text``, which reads bytes and
decodes UTF-8 explicitly, so locale dependence is structurally impossible
rather than pinned by a spy on ``read_text``'s arguments. These tests keep the
observable half: a non-ASCII payload round-trips through each reader.
"""

from __future__ import annotations

from pathlib import Path

from amussis.engine._plan import persistence as plan_persistence
from amussis.engine._state import persistence_io


def test_state_json_reader_decodes_utf8(tmp_path: Path) -> None:
    payload = tmp_path / "state.json"
    payload.write_bytes('{"name": "café"}'.encode("utf-8"))

    assert persistence_io.load_state_json(payload)["name"] == "café"


def test_read_plan_payload_decodes_utf8(tmp_path: Path) -> None:
    payload = tmp_path / "plan.json"
    payload.write_bytes('{"name": "café"}'.encode("utf-8"))

    assert plan_persistence._read_plan_payload(payload)["name"] == "café"
