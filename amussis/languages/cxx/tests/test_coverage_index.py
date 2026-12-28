"""Contract tests for the indexed C/C++ production-file lookups.

The coverage mappers resolve every test candidate against the same production
scope through per-scope indexes. These tests pin the behaviors the indexes
must preserve exactly: uniqueness rules under case normalization, exact-hit
priority, and fresh results when a caller mutates the production scope.
"""

from __future__ import annotations

from pathlib import Path

import amussis.languages.cxx.test_coverage as cxx_cov
from amussis.tests.lang.common._source_writer import write_source


def _prepare_normcase_probe(tmp_path: Path, monkeypatch) -> tuple[str, str]:
    first = write_source(tmp_path, "include/widget.hpp", "int widget();\n")
    second = write_source(tmp_path, "include/WIDGET.HPP", "int widget();\n")
    monkeypatch.setattr(cxx_cov.os.path, "normcase", lambda value: value.lower())
    return first, second


def test_match_candidate_returns_none_for_duplicate_normcase_matches(
    tmp_path, monkeypatch
):
    first, second = _prepare_normcase_probe(tmp_path, monkeypatch)
    probe = str(tmp_path / "include" / "WIDGET.hpp")

    assert cxx_cov._match_candidate(Path(probe), {first, second}) is None


def test_match_candidate_exact_hit_wins_over_normcase_duplicates(
    tmp_path, monkeypatch
):
    first, second = _prepare_normcase_probe(tmp_path, monkeypatch)

    assert cxx_cov._match_candidate(Path(first), {first, second}) == first


def test_map_test_to_source_reflects_production_scope_mutation(tmp_path):
    source = write_source(tmp_path, "src/widget.cpp", "int widget() { return 1; }\n")
    test_file = write_source(tmp_path, "tests/widget_test.cpp", "// test\n")
    production = {source}

    assert cxx_cov.map_test_to_source(str(test_file), production) == str(
        Path(source).resolve()
    )

    production.discard(source)
    assert cxx_cov.map_test_to_source(str(test_file), production) is None
