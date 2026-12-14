"""Focused tests for language contract validation rules."""

from __future__ import annotations

import pytest

from amussis.languages._framework.base.types import DetectorPhase, LangConfig
from amussis.languages._framework.contract_validation import validate_lang_contract
from amussis.languages._framework.generic_support import capabilities


def _good_config(name: str = "dummy") -> LangConfig:
    return LangConfig(
        name=name,
        extensions=[".dm"],
        exclusions=[],
        default_src=".",
        build_dep_graph=lambda _p: {},
        entry_patterns=[],
        barrel_names=set(),
        phases=[DetectorPhase("phase", lambda _p, _l: ([], {}))],
        fixers={},
        detect_commands={"deps": lambda _a: None},
        extract_functions=lambda _p: [],
        file_finder=lambda _p: [],
        detect_markers=["dummy.toml"],
        zone_rules=[object()],
    )


def test_validate_lang_contract_accepts_valid_minimum():
    cfg = _good_config()
    result = validate_lang_contract("dummy", cfg)
    assert result is None
    assert cfg.name == "dummy"
    assert "deps" in cfg.detect_commands


def test_validate_lang_contract_accepts_tool_less_config_without_detect_commands(
    monkeypatch: pytest.MonkeyPatch,
):
    """Only a plugin explicitly recorded as tool-less may omit commands."""
    cfg = _good_config()
    cfg.detect_commands = {}
    monkeypatch.setitem(capabilities._TOOL_LABELS, "dummy", ())
    assert capabilities.tool_phase_labels(cfg) == ()
    result = validate_lang_contract("dummy", cfg)
    assert result is None


def test_validate_lang_contract_rejects_empty_commands_without_tool_declaration():
    """A hand-built config cannot bypass the command requirement."""
    cfg = _good_config()
    cfg.detect_commands = {}
    with pytest.raises(ValueError, match="must be non-empty unless"):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_non_snake_case_command_key():
    cfg = _good_config()
    cfg.detect_commands = {"single-use": lambda _a: None}

    with pytest.raises(ValueError, match="snake_case"):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_bad_runtime_option_specs_type():
    cfg = _good_config()
    cfg.runtime_option_specs = {"flag": object()}

    with pytest.raises(
        ValueError, match=r"runtime_option_specs\['flag'\] is not LangValueSpec"
    ):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_non_callable_build_dep_graph():
    cfg = _good_config()
    cfg.build_dep_graph = None

    with pytest.raises(ValueError, match="build_dep_graph must be callable"):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_missing_file_finder():
    cfg = _good_config()
    cfg.file_finder = None

    with pytest.raises(ValueError, match="file_finder must be callable"):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_missing_extract_functions():
    cfg = _good_config()
    cfg.extract_functions = None

    with pytest.raises(ValueError, match="extract_functions must be callable"):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_non_callable_signature_extractor():
    accepted = _good_config()
    accepted.extract_signature_functions = None
    assert validate_lang_contract("dummy", accepted) is None

    cfg = _good_config()
    cfg.extract_signature_functions = object()

    with pytest.raises(
        ValueError,
        match="extract_signature_functions must be callable when provided",
    ):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_non_callable_phase_run():
    cfg = _good_config()
    cfg.phases = [DetectorPhase("phase", None)]

    with pytest.raises(ValueError, match=r"phase\[0\] run must be callable"):
        validate_lang_contract("dummy", cfg)


def test_validate_lang_contract_rejects_non_callable_detect_command():
    cfg = _good_config()
    cfg.detect_commands = {"deps": object()}

    with pytest.raises(ValueError, match="detect command 'deps' is not callable"):
        validate_lang_contract("dummy", cfg)
