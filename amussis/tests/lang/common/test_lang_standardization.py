"""Cross-language contract checks to keep plugin structure standardized."""

from __future__ import annotations

import copy
import importlib
import json
from pathlib import Path

import pytest

from amussis.intelligence.review import DIMENSION_PROMPTS
from amussis.languages import available_langs, get_lang
from amussis.languages._framework.generic_support import capabilities
from amussis.languages._framework.generic_support.capabilities import (
    capability_report,
    tool_phase_labels,
)
from amussis.tests.lang_contracts import full_langs

TOP_LEVEL_MODULES = (
    "extractors",
    "review",
    "test_coverage",
)

REVIEW_CONSTANTS = (
    "REVIEW_GUIDANCE",
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "MIGRATION_MIXED_EXTENSIONS",
)

TEST_COVERAGE_CONSTANTS = (
    "ASSERT_PATTERNS",
    "MOCK_PATTERNS",
    "SNAPSHOT_PATTERNS",
    "TEST_FUNCTION_RE",
    "BARREL_BASENAMES",
)

TEST_FILE_CONVENTIONS = (
    ("csharp", "FooTest.cs", "Foo.cs"),
    ("cxx", "foo_test.cpp", "foo.cpp"),
    ("dart", "foo_test.dart", "foo.dart"),
    ("gdscript", "test_foo.gd", "foo.gd"),
    ("go", "foo_test.go", "foo.go"),
    ("python", "test_foo.py", "foo.py"),
    ("rust", "foo_test.rs", "foo.rs"),
    ("typescript", "foo.test.ts", "foo.ts"),
)

MAPPING_FILE_CONVENTIONS = tuple(
    ("rust", "foo.rs", "foo.rs") if case[0] == "rust" else case
    for case in TEST_FILE_CONVENTIONS
)


def test_each_language_has_standard_top_level_modules():
    for lang in full_langs():
        for module_name in TOP_LEVEL_MODULES:
            mod = importlib.import_module(f"amussis.languages.{lang}.{module_name}")
            public_names = [name for name in vars(mod) if not name.startswith("_")]
            assert public_names, f"amussis.languages.{lang}.{module_name} defines nothing"


def test_each_language_review_module_contract():
    for lang in full_langs():
        mod = importlib.import_module(f"amussis.languages.{lang}.review")
        for const_name in REVIEW_CONSTANTS:
            assert hasattr(mod, const_name), f"{lang}.review missing {const_name}"
        assert isinstance(mod.module_patterns(""), list), lang
        assert isinstance(mod.api_surface({}), dict), lang


def test_each_language_has_review_data_payloads():
    for lang in full_langs():
        review_mod = importlib.import_module(f"amussis.languages.{lang}.review")
        lang_dir = Path(review_mod.__file__).resolve().parent
        assert (
            lang_dir / "review_data" / "dimensions.override.json"
        ).is_file()


def test_each_language_override_prompt_key_is_a_shipped_prompt():
    """An override may restyle a shipped rubric, never invent a key.

    The base prompt map is the shipped vocabulary. A key that only appears in
    an override can never be sent to a reviewer or scored (the payload builder
    loops the language's dimension list), and a remove list naming an unshipped
    key silently removes nothing. That is the same dead-data class the base
    ``comment_quality``/``authorization_coherence`` prompts were cut for.
    """
    shipped = set(DIMENSION_PROMPTS)
    assert shipped

    languages_dir = Path(
        importlib.import_module("amussis.languages").__file__
    ).resolve().parent
    declared: dict[str, set[str]] = {}
    for lang in available_langs():
        override_path = (
            languages_dir / lang / "review_data" / "dimensions.override.json"
        )
        if not override_path.is_file():
            continue
        payload = json.loads(override_path.read_text(encoding="utf-8"))
        declared[lang] = set(payload.get("dimension_prompts", {})) | set(
            payload.get("dimension_prompts_remove") or ()
        )

    assert set(full_langs()) <= set(declared)
    assert any(declared.values()), "no override declares a rubric — check is vacuous"

    unknown = {
        lang: sorted(keys - shipped)
        for lang, keys in declared.items()
        if keys - shipped
    }
    assert not unknown, f"override prompts name unshipped dimensions: {unknown}"


def test_each_language_test_coverage_module_contract():
    for lang in full_langs():
        mod = importlib.import_module(f"amussis.languages.{lang}.test_coverage")
        for const_name in TEST_COVERAGE_CONSTANTS:
            assert hasattr(mod, const_name), (
                f"{lang}.test_coverage missing {const_name}"
            )


@pytest.mark.parametrize("lang,test_name,production_name", TEST_FILE_CONVENTIONS)
def test_strip_test_markers_maps_the_language_convention(
    lang, test_name, production_name
):
    """Each plugin must strip *its own* test marker, not a hard-coded one."""
    mod = importlib.import_module(f"amussis.languages.{lang}.test_coverage")

    assert mod.strip_test_markers(test_name) == production_name


@pytest.mark.parametrize("lang,test_name,production_name", MAPPING_FILE_CONVENTIONS)
def test_map_test_to_source_resolves_the_production_file(
    lang, test_name, production_name, tmp_path
):
    """The test-to-source mapping is what coverage scoring consumes.

    `assert callable(map_test_to_source)` passed even when the mapping returned
    None for every input; resolving a real file on disk is the actual contract.
    """
    mod = importlib.import_module(f"amussis.languages.{lang}.test_coverage")

    if lang == "rust":
        (tmp_path / "Cargo.toml").write_text(
            '[package]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
        )
        (tmp_path / "src").mkdir()
        production = tmp_path / "src" / production_name
        (tmp_path / "tests").mkdir()
        test_file = tmp_path / "tests" / test_name
    else:
        production = tmp_path / production_name
        test_file = tmp_path / test_name

    production.write_text("// production\n", encoding="utf-8")
    test_file.write_text("// test\n", encoding="utf-8")

    resolved = mod.map_test_to_source(str(test_file), {str(production.resolve())})

    assert resolved is not None, f"{lang} failed to map {test_name}"
    assert Path(resolved).resolve() == production.resolve()


def _may_have_no_detect_commands(cfg) -> bool:
    """A plugin that declares no tools may register no detect commands.

    ``tool_phase_labels`` is ``None`` for plugins that never declared a
    tool table (full plugins) and ``()`` for a generic plugin registered
    with ``tools=[]``; only the latter may have an empty detect table.
    A plugin that declares tools must still provide detect commands.
    """
    return tool_phase_labels(cfg) == ()


def _assert_detect_command_contract(lang: str, cfg) -> None:
    if not _may_have_no_detect_commands(cfg):
        assert cfg.detect_commands, f"{lang} has no detect commands"
    for key in cfg.detect_commands:
        assert key == key.lower(), (
            f"{lang} detect command key must be lowercase: {key}"
        )
        assert "-" not in key, (
            f"{lang} detect command key must use underscore: {key}"
        )


@pytest.fixture
def _restore_probe_capability_registries():
    """Restore tool-label/spec registries probe registrations write to."""
    labels = dict(capabilities._TOOL_LABELS)
    owners = dict(capabilities._SPEC_OWNERS)
    yield
    capabilities._TOOL_LABELS.clear()
    capabilities._TOOL_LABELS.update(labels)
    capabilities._SPEC_OWNERS.clear()
    capabilities._SPEC_OWNERS.update(owners)


def test_detect_command_keys_use_canonical_snake_case():
    for lang in available_langs():
        cfg = get_lang(lang)
        _assert_detect_command_contract(lang, cfg)


@pytest.mark.usefixtures(
    "clean_generic_registry", "_restore_probe_capability_registries"
)
def test_toolless_generic_probe_registers_without_detect_commands():
    """``tools=[]`` is valid: discovery-only, with linting honestly missing."""
    from amussis.languages._framework.generic_support.core import generic_lang

    cfg = generic_lang(
        "probetool_less", extensions=[".probe"], tools=[], depth="minimal"
    )

    assert cfg.detect_commands == {}
    assert tool_phase_labels(cfg) == ()
    assert _may_have_no_detect_commands(cfg)
    from amussis.languages._framework.contract_validation import (
        validate_lang_contract,
    )

    validate_lang_contract(cfg.name, cfg)
    report = capability_report(cfg)
    assert report is not None
    assert "linting" in report[1]


@pytest.mark.usefixtures(
    "clean_generic_registry", "_restore_probe_capability_registries"
)
def test_generic_probe_with_tools_still_requires_detect_commands():
    """Counter-case: declaring tools keeps the non-empty requirement."""
    from amussis.languages._framework.generic_support.core import generic_lang

    cfg = generic_lang(
        "probe_with_tools",
        extensions=[".probe2"],
        tools=[
            {
                "label": "probelint",
                "cmd": "true .",
                "fmt": "gnu",
                "id": "probe_lint",
                "tier": 2,
            }
        ],
        depth="minimal",
    )

    assert cfg.detect_commands
    assert tool_phase_labels(cfg) == ("probelint",)
    assert not _may_have_no_detect_commands(cfg)
    bad = copy.copy(cfg)
    bad.detect_commands = {}
    with pytest.raises(AssertionError, match="has no detect commands"):
        _assert_detect_command_contract(cfg.name, bad)
    from amussis.languages._framework.contract_validation import (
        validate_lang_contract,
    )

    with pytest.raises(ValueError, match="must be non-empty unless"):
        validate_lang_contract(cfg.name, bad)
    assert cfg.detect_commands
