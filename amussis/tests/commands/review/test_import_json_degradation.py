"""A review-import file that is not decodable must degrade to load errors.

``_load_import_json`` caught ``JSONDecodeError`` and ``OSError`` only. A
non-UTF-8 import file raises ``UnicodeDecodeError`` and an over-nested one
raises ``RecursionError``; both escaped as a traceback instead of the
``(None, [errors])`` contract the import command renders as a refusal.
"""

from __future__ import annotations

from pathlib import Path

from amussis.intelligence.review.importing.parse import _load_import_json


def test_a_non_utf8_import_file_is_a_load_error(tmp_path: Path) -> None:
    import_file = tmp_path / "issues.json"
    import_file.write_bytes(b"\xff\xfe\x00")

    payload, errors = _load_import_json(str(import_file))

    assert payload is None
    assert len(errors) == 1
    assert "error reading issues" in errors[0]


def test_an_over_nested_import_file_is_a_load_error(tmp_path: Path) -> None:
    import_file = tmp_path / "issues.json"
    import_file.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")

    payload, errors = _load_import_json(str(import_file))

    assert payload is None
    assert len(errors) == 1
    assert "error reading issues" in errors[0]
