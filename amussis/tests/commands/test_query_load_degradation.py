"""Unreadable/over-nested query artifacts must degrade, not traceback.

``load_query_result`` caught ``OSError`` and ``JSONDecodeError`` only. A
non-UTF-8 file raises ``UnicodeDecodeError`` from ``read_text`` (a
``ValueError``, not an ``OSError``), and a deeply nested document raises
``RecursionError`` from ``json.loads`` (not a ``JSONDecodeError``). Both
escaped the result contract and reached the CLI as a traceback.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import amussis.app.commands.helpers.query as query_mod


def _load(monkeypatch: pytest.MonkeyPatch, path: Path):
    monkeypatch.setattr(query_mod, "query_file_path", lambda: path)
    return query_mod.load_query_result()


def test_a_non_utf8_query_file_is_a_read_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "query.json"
    path.write_bytes(b"\xff\xfe\x00")

    result = _load(monkeypatch, path)

    assert result.ok is False
    assert result.payload is None
    assert result.error_kind == "query_read_error"
    assert result.message


def test_an_over_nested_query_file_is_a_parse_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "query.json"
    path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")

    result = _load(monkeypatch, path)

    assert result.ok is False
    assert result.payload is None
    assert result.error_kind == "query_parse_error"
    assert result.message
