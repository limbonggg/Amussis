"""Tests for TypeScript detector entrypoint result contracts."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.languages.typescript.detectors.deprecated import (
    cmd_deprecated,
    detect_deprecated_result,
)
from amussis.languages.typescript.detectors.logs import detect_logs_result
from amussis.languages.typescript.detectors.patterns.analysis import (
    detect_pattern_anomalies_result,
)
from amussis.languages.typescript.detectors.security.detector import detect_ts_security_result


@pytest.fixture(autouse=True)
def _root(set_project_root):
    """Point PROJECT_ROOT at the tmp directory via RuntimeContext."""


def _write(tmp_path: Path, rel_path: str, content: str) -> None:
    target = tmp_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def test_logs_result_contract(tmp_path):
    _write(tmp_path, "a.ts", "console.log('[Tag] hello')\n")
    result = detect_logs_result(tmp_path)
    assert result.population_kind == "files"
    assert result.entries
    assert result.population_size == 1


def test_pattern_result_contract(tmp_path):
    _write(tmp_path, "src/a.ts", "const x = 1;\n")
    _write(tmp_path, "src/b.ts", "const y = 2;\n")
    result = detect_pattern_anomalies_result(tmp_path)
    assert result.population_kind == "areas"
    assert result.entries == []
    assert result.population_size == 2


def test_deprecated_result_contract(tmp_path):
    _write(
        tmp_path,
        "legacy.ts",
        "/** @deprecated use newOne */ export function oldOne() {}\n",
    )
    _write(tmp_path, "clean.ts", "export function active() { return 1; }\n")
    result = detect_deprecated_result(tmp_path)
    assert result.population_kind == "files"
    assert len(result.entries) == 1
    assert result.population_size == 2


def test_security_result_contract(tmp_path):
    _write(tmp_path, "src/test.ts", "const out = eval(userInput);\n")
    result = detect_ts_security_result([str(tmp_path / "src" / "test.ts")], None)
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
    _write(tmp_path, "clean.ts", "export function active() { return 1; }\n")

    cmd_deprecated(SimpleNamespace(path=str(tmp_path), json=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["population_size"] == 2
    assert [entry["symbol"] for entry in payload["entries"]] == ["oldOne"]
