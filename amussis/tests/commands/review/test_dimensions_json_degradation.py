"""A dimensions payload that is not decodable must degrade to the typed error.

``_load_json_payload_from_path`` caught ``OSError`` on the read and
``JSONDecodeError`` on the parse. A non-UTF-8 payload raises
``UnicodeDecodeError`` -- it happened to degrade anyway only because callers
catch ``ValueError`` broadly, with the raw codec message instead of the
contract's "Unable to read" line. An over-nested payload raises
``RecursionError``, which no funnel catches at all.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.intelligence.review.dimensions.data import _load_json_payload_from_path


def test_a_non_utf8_dimensions_payload_is_an_unable_to_read_error(tmp_path: Path) -> None:
    path = tmp_path / "dimensions.json"
    path.write_bytes(b"\xff\xfe\x00")

    with pytest.raises(RuntimeError, match="Unable to read dimensions payload"):
        _load_json_payload_from_path(path)


def test_an_over_nested_dimensions_payload_is_an_invalid_json_error(tmp_path: Path) -> None:
    path = tmp_path / "dimensions.json"
    path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid JSON in dimensions payload"):
        _load_json_payload_from_path(path)
