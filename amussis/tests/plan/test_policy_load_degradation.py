"""A project-policy file that is not decodable must degrade to PolicyLoadResult.

``load_policy_result`` caught ``JSONDecodeError`` and ``OSError`` only. A
non-UTF-8 file raises ``UnicodeDecodeError`` and an over-nested one raises
``RecursionError``; both escaped the result contract as a traceback instead of
the read/parse error kind the command renders.
"""

from __future__ import annotations

from pathlib import Path

from amussis.engine._plan.policy.project import load_policy_result


def test_a_non_utf8_policy_file_is_a_read_error(tmp_path: Path) -> None:
    path = tmp_path / "project_policy.json"
    path.write_bytes(b"\xff\xfe\x00")

    result = load_policy_result(path)

    assert result.ok is False
    assert result.policy == {"rules": []}
    assert result.error_kind == "policy_read_error"
    assert result.message


def test_an_over_nested_policy_file_is_a_parse_error(tmp_path: Path) -> None:
    path = tmp_path / "project_policy.json"
    path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")

    result = load_policy_result(path)

    assert result.ok is False
    assert result.policy == {"rules": []}
    assert result.error_kind == "policy_parse_error"
    assert result.message
