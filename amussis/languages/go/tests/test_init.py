"""Sanity tests for Go language plugin.

Go plugin originally contributed by tinker495 (PR #128).
"""

from __future__ import annotations

from pathlib import Path

from amussis.engine.hook_registry import get_lang_hook
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages import get_lang
from amussis.languages._framework.generic_parts import tool_factories
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult


def test_config_name():
    cfg = get_lang("go")
    assert cfg.name == "go"


def test_config_extensions():
    cfg = get_lang("go")
    assert ".go" in cfg.extensions


def test_detect_markers():
    cfg = get_lang("go")
    assert "go.mod" in cfg.detect_markers


def test_detect_commands_non_empty():
    cfg = get_lang("go")
    assert cfg.detect_commands


def test_has_core_phases():
    cfg = get_lang("go")
    labels = {p.label for p in cfg.phases}
    assert "Structural analysis" in labels
    assert "Security" in labels
    assert "golangci-lint" in labels
    assert "go vet" in labels


def test_coupling_phase_covers_the_go_dependency_graph():
    """Kills: a Go scan that never runs cycles/orphaned/single_use."""
    cfg = get_lang("go")
    phase = next(p for p in cfg.phases if p.label == "Coupling + cycles + orphaned")

    assert set(phase.detector_ids) == {"single_use", "cycles", "orphaned"}


def test_structural_phase_passes_god_struct_detection(monkeypatch, tmp_path: Path):
    """Kills: a Go structural phase that silently skips god-struct detection."""
    from types import SimpleNamespace

    import amussis.languages.go.phases as go_phases

    captured = {}

    def fake_run_structural(path, lang, **kwargs):
        captured.update(kwargs)
        return [], {}

    monkeypatch.setattr(go_phases, "run_structural_phase", fake_run_structural)
    phase = next(p for p in get_lang("go").phases if p.label == "Structural analysis")

    phase.run(tmp_path, SimpleNamespace(file_finder=lambda _p: []))

    assert captured["god_rules"]
    assert captured["god_extractor_fn"] is not None


def test_golangci_lint_uses_v2_json_output(monkeypatch, tmp_path: Path):
    captured = {}

    def fake_run_tool_result(cmd, path, parser, **_kwargs):
        captured["cmd"] = cmd
        captured["capabilities"] = _kwargs.get("capabilities")
        return ToolRunResult(entries=[], status="empty")

    monkeypatch.setattr(tool_factories, "run_tool_result", fake_run_tool_result)
    phase = next(
        phase for phase in get_lang("go").phases if phase.label == "golangci-lint"
    )

    phase.run(tmp_path, object())

    assert captured["cmd"] == (
        "golangci-lint run --output.json.path stdout --show-stats=false"
    )
    assert captured["capabilities"] == ("reads_project_config", "executes_project_build")


def test_integration_depth_full():
    cfg = get_lang("go")
    assert cfg.integration_depth == "full"


def test_test_coverage_hooks_registered():
    assert get_lang_hook("go", "test_coverage") is not None


def test_go_test_files_classified_as_test_zone():
    cfg = get_lang("go")
    zone_map = FileZoneMap(
        ["pkg/foo.go", "pkg/foo_test.go"],
        cfg.zone_rules,
        rel_fn=lambda path: path,
    )
    assert zone_map.get("pkg/foo.go") == Zone.PRODUCTION
    assert zone_map.get("pkg/foo_test.go") == Zone.TEST


def test_go_vendor_classified_as_vendor():
    cfg = get_lang("go")
    zone_map = FileZoneMap(
        ["pkg/foo.go", "vendor/lib/bar.go"],
        cfg.zone_rules,
        rel_fn=lambda path: path,
    )
    assert zone_map.get("vendor/lib/bar.go") == Zone.VENDOR


def test_strip_test_markers():
    hook = get_lang_hook("go", "test_coverage")
    assert hook.strip_test_markers("utils_test.go") == "utils.go"
    assert hook.strip_test_markers("utils.go") is None


def test_map_test_to_source():
    hook = get_lang_hook("go", "test_coverage")
    prod = {"pkg/foo.go", "pkg/bar.go"}
    assert hook.map_test_to_source("pkg/foo_test.go", prod) == "pkg/foo.go"
    assert hook.map_test_to_source("pkg/baz_test.go", prod) is None
    assert hook.map_test_to_source("pkg/helpers.go", prod) is None
