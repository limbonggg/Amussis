"""Unused-import coverage must describe what the detector actually decided.

Dart imports bind a whole library and extension members apply implicitly, so
the detector declines the grammar. Declining is a loss, not a clean result:
the phase records reduced coverage instead of leaving the dimension at full
confidence. A language the detector can decide keeps recording nothing on a
clean file.
"""

from __future__ import annotations

import pytest

from amussis.languages._framework.treesitter import JS_SPEC, is_available
from amussis.languages._framework.treesitter.phases import make_unused_imports_phase
from amussis.languages._framework.treesitter.specs.compiled import DART_SPEC

pytestmark = pytest.mark.usefixtures("set_project_root")


class _PhaseLang:
    def __init__(self, files: list[str]) -> None:
        self._files = files
        self.detector_coverage: dict[str, dict] = {}
        self.coverage_warnings: list[dict] = []
        self.zone_map = None

    def file_finder(self, _path) -> list[str]:
        return list(self._files)


def test_dart_unused_imports_records_unsupported_coverage(tmp_path):
    source = tmp_path / "consumer.dart"
    source.write_text(
        "import 'dart:math' as math;\nint one() => 1;\n", encoding="utf-8"
    )
    lang = _PhaseLang([str(source)])

    issues, potentials = make_unused_imports_phase(DART_SPEC).run(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["unused"]
    assert record["status"] == "reduced"
    assert record["reason"] == "lang_not_supported"
    assert record["confidence"] == 0.0
    assert "dart" in record["summary"]
    assert any(
        warning.get("detector") == "unused" and warning.get("status") == "reduced"
        for warning in lang.coverage_warnings
    )


@pytest.mark.skipif(
    not is_available(), reason="tree-sitter-language-pack not installed"
)
def test_supported_language_clean_file_records_no_coverage(tmp_path):
    source = tmp_path / "app.js"
    source.write_text(
        "import { used } from './y';\n"
        "export function f() { return used(); }\n",
        encoding="utf-8",
    )
    lang = _PhaseLang([str(source)])

    issues, potentials = make_unused_imports_phase(JS_SPEC).run(tmp_path, lang)

    assert issues == []
    assert lang.detector_coverage == {}
    assert potentials == {"unused": 1}
