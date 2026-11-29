"""Contract tests for the LangConfig -> LangRun delegation surface.

W65-B (HIGH): ``LangConfig.boilerplate_min_lines`` was declared on the config
and set by plugins (Rust -> 8) but never delegated to ``LangRun``, so the
consumer in ``base/shared_phases_review.py``::

    minimum_lines = max(1, int(getattr(lang, "boilerplate_min_lines", 4)))

silently fell back to 4 and the plugin's requested floor never applied.

The tests below enumerate the LangConfig dataclass fields and assert that each
one is reachable from a REAL ``LangRun`` built through the production factory,
so a field that is dropped from the delegation surface fails here instead of
degrading silently at the consumer.
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import pytest

import amussis.languages._framework.base.shared_phases_review as review_mod
from amussis.languages._framework.base.types import LangConfig, LangValueSpec
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages.python import PythonConfig
from amussis.languages.rust import RustConfig

_MISSING = object()

# Enumerated from the dataclass itself: a field added to LangConfig without a
# matching delegation surface shows up here as a new (failing) case.
_CONFIG_FIELD_NAMES = [spec.name for spec in fields(LangConfig)]


def _config_with_distinctive_values() -> LangConfig:
    """A real plugin config whose LangConfig fields all carry distinct values."""
    config = PythonConfig()
    config.name = "contractlang"
    config.extensions = [".cfl"]
    config.exclusions = ["cflvendor"]
    config.default_src = "cflsrc"
    config.build_dep_graph = lambda _path: {}
    config.entry_patterns = ["cflmain"]
    config.barrel_names = {"cflmod"}
    config.get_area = lambda _path: "cflarea"
    config.detect_commands = {"cfl": lambda _args: None}
    config.extract_functions = lambda _path: []
    config.extract_signature_functions = lambda _path: []
    config.boundaries = []
    config.typecheck_cmd = "cfl-check"
    config.file_finder = lambda _path: ["cfl.cfl"]
    config.large_threshold = 111
    config.complexity_threshold = 222
    config.props_threshold = 333
    config.boilerplate_min_lines = 8
    config.default_scan_profile = "ci"
    config.setting_specs = {"cfl_flag": LangValueSpec(int, 1)}
    config.runtime_option_specs = {"cfl_opt": LangValueSpec(str, "x")}
    config.detect_markers = ["cfl.toml"]
    config.external_test_dirs = ["cfltests"]
    config.test_file_extensions = [".cfl"]
    config.review_module_patterns_fn = lambda _text: ["cflmod"]
    config.review_api_surface_fn = lambda _mapping: {}
    config.review_guidance = {"cfl": "guidance"}
    config.holistic_review_dimensions = ["cfl_dim"]
    config.migration_pattern_pairs = [("cfl_a", "cfl_b", "cfl_c")]
    config.migration_mixed_extensions = {".cfl"}
    config.integration_depth = "standard"
    return config


@pytest.mark.parametrize("field_name", _CONFIG_FIELD_NAMES)
def test_lang_run_exposes_every_lang_config_field(field_name: str) -> None:
    config = _config_with_distinctive_values()
    run = make_lang_run(config)

    value = getattr(run, field_name, _MISSING)
    assert value is not _MISSING, (
        f"LangRun does not expose LangConfig.{field_name}: delegate it in "
        "_FORWARDED_CONFIG_ATTRS or expose it as an accessor property"
    )
    assert value == getattr(config, field_name), (
        f"LangRun.{field_name} does not carry the config value"
    )


def test_lang_run_reaches_every_lang_config_field_in_one_pass() -> None:
    config = _config_with_distinctive_values()
    run = make_lang_run(config)

    unreachable = [
        spec.name
        for spec in fields(LangConfig)
        if getattr(run, spec.name, _MISSING) is _MISSING
    ]
    assert unreachable == [], (
        "LangRun does not expose these LangConfig fields: " + ", ".join(unreachable)
    )


def test_rust_boilerplate_min_lines_reaches_the_consumer_expression() -> None:
    """The plugin's floor must survive the config -> LangRun delegation."""
    config = RustConfig()
    assert config.boilerplate_min_lines == 8

    run = make_lang_run(config)

    assert run.boilerplate_min_lines == 8
    # The exact expression shared_phases_review.phase_boilerplate_duplication uses.
    assert max(1, int(getattr(run, "boilerplate_min_lines", 4))) == 8


def test_boilerplate_phase_honors_the_plugin_floor(monkeypatch) -> None:
    """The phase must filter on the plugin's floor, not on the hardcoded default."""
    entries = [
        {
            "id": f"cluster-{window}",
            "distinct_files": 2,
            "window_size": window,
            "sample": ["x = 1"],
            "locations": [
                {"file": "src/a.rs", "line": 1},
                {"file": "src/b.rs", "line": 2},
            ],
        }
        for window in (7, 8)
    ]
    config = RustConfig()
    config.file_finder = lambda _path: []
    run = make_lang_run(config)

    monkeypatch.setattr(review_mod, "detect_with_jscpd", lambda _path: entries)

    issues, _potentials = review_mod.phase_boilerplate_duplication(Path("."), run)

    assert [issue["id"].rsplit("::", 1)[-1] for issue in issues] == ["cluster-8"]
