"""Tests for the ``test_roots`` config: external tests outside the scan path."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from amussis.base.config import CONFIG_SCHEMA
from amussis.languages._framework.base import shared_phases_helpers as helpers
from amussis.languages._framework.runtime_support.runtime import (
    LangRunOverrides,
    make_lang_run,
)
from amussis.languages.python._zones import PY_ZONE_RULES
from amussis.languages.typescript._zones import TS_ZONE_RULES
from amussis.languages.typescript.test_coverage import parse_test_import_specs


def _touch(root: Path, rel: str) -> str:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("// test\n", encoding="utf-8")
    return str(p)


def _lang(test_roots=None, **kw):
    kw.setdefault("file_finder", None)
    kw.setdefault("zone_rules", TS_ZONE_RULES)
    kw.setdefault("external_test_dirs", ["tests", "test", "__tests__"])
    kw.setdefault("test_file_extensions", [".ts", ".tsx"])
    kw.setdefault("extensions", [".ts", ".tsx"])
    kw.setdefault("exclusions", ["node_modules"])
    return SimpleNamespace(
        test_roots=test_roots if test_roots is not None else [],
        **kw,
    )


def _find(tmp_path, lang, scan="src"):
    return helpers._find_external_test_files(
        tmp_path / scan, lang, get_project_root_fn=lambda: tmp_path
    )


def test_schema_default_is_empty_list():
    key = CONFIG_SCHEMA["test_roots"]
    assert key.type is list
    assert key.default == []
    assert "language zone rules" in key.description


def test_test_roots_finds_file_outside_scan_path(tmp_path):
    hit = _touch(tmp_path, "apps/x/__tests__/a.test.ts")
    _touch(tmp_path, "apps/x/src/not_a_test_dir.ts")
    _touch(tmp_path, "apps/x/__tests__/readme.md")
    found = _find(tmp_path, _lang(["apps/*/__tests__/**"]))
    assert found == {hit}


def test_directory_pattern_matches_everything_below(tmp_path):
    hit = _touch(tmp_path, "apps/x/__tests__/deep/a.test.tsx")
    assert _find(tmp_path, _lang(["apps/x/__tests__"])) == {hit}


def test_production_file_matched_by_a_glob_is_not_coverage_evidence(tmp_path):
    """``test_roots`` widens locations; it must not redefine what a test is.

    Measured before this guard with a Python fixture: a repo-shipped
    ``test_roots: ["apps/**"]`` reclassified ``apps/cli/main.py`` as a test,
    so a sub-path scan that reported a coverage gap at 69.0 rose to 97.9 with
    no test written. This TypeScript pin exercises the same shared helper.
    """
    _touch(tmp_path, "apps/cli/main.ts")
    assert _find(tmp_path, _lang(["apps/**"])) == set()


def test_test_zone_names_are_accepted_under_a_wide_glob(tmp_path):
    expected = {
        _touch(tmp_path, "apps/a/util.test.ts"),
        _touch(tmp_path, "apps/a/util.spec.ts"),
        _touch(tmp_path, "apps/a/setupTests.ts"),
        _touch(tmp_path, "apps/a/__tests__/anything.ts"),
        _touch(tmp_path, "apps/a/tests/any_helper.ts"),
        _touch(tmp_path, "apps/a/fixtures/snapshot.ts"),
    }
    _touch(tmp_path, "apps/a/test_util.ts")
    _touch(tmp_path, "apps/a/util_test.ts")
    _touch(tmp_path, "apps/a/WidgetTests.ts")
    _touch(tmp_path, "apps/a/contest.ts")
    _touch(tmp_path, "apps/a/not_a_test_dir.ts")
    assert _find(tmp_path, _lang(["apps/**"])) == expected


def test_python_zone_rules_keep_conftest_and_factory_paths(tmp_path):
    lang = _lang(
        ["qa/**"],
        zone_rules=PY_ZONE_RULES,
        extensions=[".py"],
        test_file_extensions=[".py"],
    )
    expected = {
        _touch(tmp_path, "qa/conftest.py"),
        _touch(tmp_path, "qa/factories/user.py"),
        _touch(tmp_path, "qa/test_unit.py"),
    }
    _touch(tmp_path, "qa/main.py")
    assert _find(tmp_path, lang) == expected


def test_missing_zone_rules_conservatively_rejects_test_roots(tmp_path):
    lang = _lang(["apps/**"])
    del lang.zone_rules
    _touch(tmp_path, "apps/a/util.test.ts")
    assert _find(tmp_path, lang) == set()


def test_non_test_glob_matches_report_a_summary(tmp_path, monkeypatch):
    test_file = _touch(tmp_path, "apps/a/util.test.ts")
    _touch(tmp_path, "apps/a/main.ts")
    messages = []
    monkeypatch.setattr(helpers, "log", messages.append)

    assert _find(tmp_path, _lang(["apps/**"])) == {test_file}
    assert any(
        "test_roots: 1 matched file(s) ignored (zone != test)" in message
        for message in messages
    )


def test_file_inside_scan_path_is_skipped_and_not_duplicated(tmp_path):
    _touch(tmp_path, "src/__tests__/in_scope.test.ts")
    outside = _touch(tmp_path, "apps/x/__tests__/a.test.ts")
    found = _find(tmp_path, _lang(["**/__tests__/**"]))
    assert found == {outside}


def test_overlap_with_external_test_dirs_is_a_set(tmp_path):
    hit = _touch(tmp_path, "tests/a.test.ts")
    found = _find(tmp_path, _lang(["tests/**"]))
    assert found == {hit}


def test_empty_test_roots_is_unchanged_behavior(tmp_path):
    ext = _touch(tmp_path, "tests/a.test.ts")
    _touch(tmp_path, "apps/x/__tests__/a.test.ts")
    assert _find(tmp_path, _lang([])) == {ext}
    legacy = SimpleNamespace(
        external_test_dirs=["tests"],
        test_file_extensions=[".ts"],
        extensions=[".ts"],
    )
    assert _find(tmp_path, legacy) == {ext}


def test_node_modules_is_pruned(tmp_path):
    _touch(tmp_path, "node_modules/pkg/__tests__/a.test.ts")
    assert _find(tmp_path, _lang(["**/__tests__/**"])) == set()


def test_runtime_exclusions_are_respected(tmp_path):
    from amussis.base.discovery import source as source_mod

    _touch(tmp_path, "apps/retired/__tests__/a.test.ts")
    keep = _touch(tmp_path, "apps/live/__tests__/a.test.ts")
    source_mod.set_exclusions(["apps/retired"])
    try:
        found = _find(tmp_path, _lang(["apps/*/__tests__/**"]))
    finally:
        source_mod.set_exclusions([])
    assert found == {keep}


def test_typescript_file_finder_drops_d_ts(tmp_path, monkeypatch):
    monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
    from amussis.languages.typescript.detectors.io import iter_typescript_sources

    _touch(tmp_path, "apps/x/__tests__/types.d.ts")
    keep = _touch(tmp_path, "apps/x/__tests__/a.test.ts")
    found = _find(tmp_path, _lang(["apps/*/__tests__/**"], file_finder=iter_typescript_sources))
    assert found == {keep}


def test_test_roots_reach_runtime_through_overrides():
    run = make_lang_run(
        SimpleNamespace(name="x"), LangRunOverrides(test_roots=["apps/*/__tests__/**"])
    )
    assert run.test_roots == ["apps/*/__tests__/**"]
    assert make_lang_run(SimpleNamespace(name="x")).test_roots == []


def test_require_spec_is_extracted():
    assert parse_test_import_specs("const m = require('../X');", "") == ["../X"]
    assert parse_test_import_specs('require ( "../Y.tsx" )', "") == ["../Y.tsx"]


def test_require_spec_inside_ternary_and_isolate_modules():
    src = (
        "jest.isolateModules(() => {\n"
        "  mod = flag ? require('../A') : require('../B.tsx');\n"
        "});\n"
    )
    assert parse_test_import_specs(src, "") == ["../A", "../B.tsx"]


def test_require_word_boundary():
    assert parse_test_import_specs("myrequire('../X'); requireActual('../Y')", "") == []


def test_import_forms_unchanged():
    src = (
        "import a from '../a';\n"
        "import type { T } from '../t';\n"
        "import '../side';\n"
        "const m = await import('../dyn');\n"
        "export { z } from '../z';\n"
    )
    assert parse_test_import_specs(src, "") == ["../a", "../t", "../side", "../dyn", "../z"]
