"""Blind-packet read-back must degrade to a CommandError for every bad byte.

``_verify_blind_packet_matches_query`` caught ``OSError`` and
``JSONDecodeError``. A non-UTF-8 packet raises ``UnicodeDecodeError`` and an
over-nested one raises ``RecursionError``; both escaped ``review --prepare``
as a traceback instead of the documented command-level error.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.app.commands.review import prepare as prepare_mod
from amussis.base.exception_sets import CommandError


def test_a_non_utf8_blind_packet_is_a_command_error(tmp_path: Path) -> None:
    blind_path = tmp_path / "blind.json"
    blind_path.write_bytes(b"\xff\xfe\x00")

    with pytest.raises(CommandError, match="could not read back the blind review packet"):
        prepare_mod._verify_blind_packet_matches_query(blind_path, {"dimensions": []})


def test_an_over_nested_blind_packet_is_a_command_error(tmp_path: Path) -> None:
    blind_path = tmp_path / "blind.json"
    blind_path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")

    with pytest.raises(CommandError, match="could not read back the blind review packet"):
        prepare_mod._verify_blind_packet_matches_query(blind_path, {"dimensions": []})
