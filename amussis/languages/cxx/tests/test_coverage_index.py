"""Contract tests for the indexed C/C++ production-file lookups.

The coverage mappers resolve every test candidate against the same production
scope through per-scope indexes. These tests pin the behaviors the indexes
must preserve exactly: uniqueness rules under case normalization, exact-hit
priority, and fresh results when a caller mutates the production scope.
"""

from __future__ import annotations

from pathlib import Path

import amussis.languages.cxx.test_coverage as cxx_cov


def _write(tmp_path: Path, rel_path: str, content: str) -> str:
    target = tmp_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return str(target)


def test_match_candidate_returns_none_for_duplicate_normcase_matches(
    tmp_path, monkeypatch
):
    first = _write(tmp_path, "include/widget.hpp", "int widget();\n")
    second = _write(tmp_path, "include/WIDGET.HPP", "int widget();\n")
    monkeypatch.setattr(cxx_cov.os.path, "normcase", lambda value: value.lower())
    probe = str(tmp_path / "include" / "WIDGET.hpp")

    assert cxx_cov._match_candidate(Path(probe), {first, second}) is None


def test_match_candidate_exact_hit_wins_over_normcase_duplicates(
    tmp_path, monkeypatch
):
    first = _write(tmp_path, "include/widget.hpp", "int widget();\n")
    second = _write(tmp_path, "include/WIDGET.HPP", "int widget();\n")
    monkeypatch.setattr(cxx_cov.os.path, "normcase", lambda value: value.lower())

    assert cxx_cov._match_candidate(Path(first), {first, second}) == first


def test_map_test_to_source_reflects_production_scope_mutation(tmp_path):
    source = _write(tmp_path, "src/widget.cpp", "int widget() { return 1; }\n")
    test_file = _write(tmp_path, "tests/widget_test.cpp", "// test\n")
    production = {source}

    assert cxx_cov.map_test_to_source(str(test_file), production) == str(
        Path(source).resolve()
    )

    production.discard(source)
    assert cxx_cov.map_test_to_source(str(test_file), production) is None
