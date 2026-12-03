"""Tests for TypeScript detector entrypoint result contracts."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from amussis.languages.typescript.detectors.deprecated import (
    cmd_deprecated,
    detect_deprecated_result,
)
from amussis.languages.typescript.detectors.logs import detect_logs
from amussis.languages.typescript.detectors.patterns.analysis import (
    detect_pattern_anomalies,
)
from amussis.languages.typescript.detectors.security.detector import detect_ts_security


def _write(tmp_path: Path, rel_path: str, content: str) -> None:
    target = tmp_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def test_logs_result_contract(tmp_path):
    _write(tmp_path, "a.ts", "console.log('[Tag] hello')\n")
    result = detect_logs(tmp_path)
    assert result.population_kind == "files"
    assert result.entries
    assert result.population_size == 1


def test_pattern_result_contract(tmp_path):
    _write(tmp_path, "src/a.ts", "const x = 1;\n")
    _write(tmp_path, "src/b.ts", "const y = 2;\n")
    result = detect_pattern_anomalies(tmp_path)
    assert result.population_kind == "areas"
    assert result.entries == []
    assert result.population_size == 0


def test_deprecated_result_contract(tmp_path):
    _write(
        tmp_path,
        "legacy.ts",
        "/** @deprecated use newOne */ export function oldOne() {}\n",
    )
    result = detect_deprecated_result(tmp_path)
    assert result.population_kind == "deprecated_symbols"
    assert result.entries
    assert result.population_size == len(result.entries)


def test_security_result_contract():
    content = "const out = eval(userInput);\n"
    real_stat = os.stat

    def _stat(path, *args, **kwargs):
        if os.fspath(path).startswith("/fake/"):
            return os.stat_result((stat.S_IFREG | 0o644,) + (0,) * 9)
        return real_stat(path, *args, **kwargs)

    with patch("os.stat", side_effect=_stat), patch.object(
        Path, "read_text", return_value=content
    ):
        result = detect_ts_security(["/fake/src/test.ts"], None)
    assert result.population_size == 1
    assert result.entries and result.entries[0]["detail"]["kind"] == "eval_injection"


def test_cmd_deprecated_emits_the_structured_result_as_json(tmp_path, capsys):
    """`cmd_deprecated` must render the structured result, population size included.

    Asserting on the emitted payload rather than on the module's globals: a
    `"detect_deprecated_result" in cmd_deprecated.__globals__` check is true by
    construction (definer and caller share one module) and stays true if the
    call is replaced by a list-returning helper of the same name.
    """
    _write(
        tmp_path,
        "legacy.ts",
        "/** @deprecated use newOne */ export function oldOne() {}\n",
    )

    cmd_deprecated(SimpleNamespace(path=str(tmp_path), json=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["population_size"] == 1
    assert [entry["symbol"] for entry in payload["entries"]] == ["oldOne"]
