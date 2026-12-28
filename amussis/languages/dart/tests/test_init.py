"""Tests for ``amussis.languages.dart`` configuration wiring."""

from __future__ import annotations

from amussis.languages.dart import DartConfig


def test_config_name():
    cfg = DartConfig()
    assert cfg.name == "dart"


def test_config_extensions():
    assert DartConfig().extensions == [".dart"]


def test_config_detect_commands_populated():
    commands = DartConfig().detect_commands
    assert {"deps", "cycles", "orphaned", "dupes", "large", "complexity"} <= set(
        commands
    )


def test_config_has_core_phases():
    labels = tuple(phase.label for phase in DartConfig().phases)
    assert labels[0] == "Structural analysis"
    assert "Coupling + cycles + orphaned" in labels


def test_file_finder_skips_build_artifacts(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "app.dart").write_text("void main() {}")
    (tmp_path / ".dart_tool").mkdir()
    (tmp_path / ".dart_tool" / "generated.dart").write_text("void g() {}")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "output.dart").write_text("void o() {}")

    cfg = DartConfig()
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.base.discovery.source import clear_source_file_cache_for_tests
    ctx = RuntimeContext(project_root=tmp_path)
    with runtime_scope(ctx):
        clear_source_file_cache_for_tests()
        files = cfg.file_finder(tmp_path)

    assert files == ["lib/app.dart"]
