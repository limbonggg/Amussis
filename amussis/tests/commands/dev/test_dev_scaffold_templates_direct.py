"""Direct tests for dev scaffold template builders."""

from __future__ import annotations

import amussis.app.commands.dev_scaffold_templates as templates_mod


def test_build_scaffold_files_contains_expected_paths():
    files = templates_mod.build_scaffold_files(
        lang_name="ruby",
        class_name="RubyConfig",
        extensions=[".rb"],
        markers=["Gemfile"],
        default_src="lib",
    )

    assert files["detectors/__init__.py"] == ""
    assert files["fixers/__init__.py"] == ""
    assert "review_data/per_file_dimensions.override.json" not in files
    assert files["review_data/dimensions.override.json"] == "{}\n"
    assert "build_dep_graph" in files["detectors/deps.py"]


def _swift_scaffold() -> dict[str, str]:
    return templates_mod.build_scaffold_files(
        lang_name="swift",
        class_name="SwiftConfig",
        extensions=[".swift"],
        markers=["Package.swift"],
        default_src="Sources",
    )


def test_init_template_registers_language_and_defaults():
    init_py = _swift_scaffold()["__init__.py"]

    assert '@register_lang("swift")' not in init_py
    assert "class SwiftConfig(LangConfig):" in init_py
    assert "default_src='Sources'" in init_py
    assert "detect_markers=['Package.swift']" in init_py


def test_init_template_config_defaults():
    init_py = _swift_scaffold()["__init__.py"]

    assert "get_area=get_area" in init_py
    assert "large_threshold=500" in init_py
    assert "complexity_threshold=15" in init_py
    assert "default_scan_profile=\"objective\"" in init_py


def test_init_template_imports_framework_apis():
    init_py = _swift_scaffold()["__init__.py"]

    assert "from amussis.languages._framework.base.types import DetectorPhase, LangConfig" in init_py
    assert "from amussis.languages._framework.base.phase_builders import (" in init_py
    assert "from amussis.languages._framework.registry.registration import register_full_plugin" in init_py
    assert "from amussis.languages._framework.registry.state import register_lang_hooks" in init_py


def test_init_template_exports_register_and_hooks():
    init_py = _swift_scaffold()["__init__.py"]

    assert "def register() -> None:" in init_py
    assert "def register_hooks() -> None:" in init_py
    assert "Config = SwiftConfig" in init_py


def test_phase_and_command_templates_reference_framework_apis():
    files = _swift_scaffold()

    assert "from amussis.languages._framework.base.types import LangConfig" in files["phases.py"]
    assert "from amussis.base.output.terminal import colorize" in files["commands.py"]
    assert 'print(colorize("swift: placeholder detector command (not implemented)", "yellow"))' in files["commands.py"]
