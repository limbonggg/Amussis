"""Tests for amussis.languages.csharp — CSharpConfig and discovery behavior."""

from amussis.languages.csharp import CSharpConfig
from amussis.tests.lang.csharp._csharp_test_support import (
    populate_csharp_build_dirs,
)


def test_config_name():
    """CSharpConfig.name is 'csharp'."""
    cfg = CSharpConfig()
    assert cfg.name == "csharp"


def test_config_extensions():
    """CSharpConfig.extensions contains .cs."""
    cfg = CSharpConfig()
    assert cfg.extensions == [".cs"]


def test_config_detect_commands_populated():
    """CSharpConfig.detect_commands has at least one command."""
    cfg = CSharpConfig()
    for name in ("deps", "cycles", "orphaned", "dupes", "large", "complexity"):
        assert name in cfg.detect_commands


def test_config_has_phases():
    """CSharpConfig has a non-empty scan pipeline."""
    cfg = CSharpConfig()
    assert len(cfg.phases) > 0
    assert any(p.label == "Structural analysis" for p in cfg.phases)


def test_config_entry_patterns_include_mobile_bootstrap_files():
    """C# config should treat MAUI/Xamarin bootstrap files as entrypoints."""
    cfg = CSharpConfig()
    assert "/MauiProgram.cs" in cfg.entry_patterns
    assert "/MainActivity.cs" in cfg.entry_patterns
    assert "/AppDelegate.cs" in cfg.entry_patterns
    assert "/SceneDelegate.cs" in cfg.entry_patterns
    assert "/WinUIApplication.cs" in cfg.entry_patterns


def test_file_finder_excludes_build_artifacts(tmp_path, patch_project_root):
    """C# file discovery skips bin/ and obj/ build output."""
    populate_csharp_build_dirs(
        tmp_path, main_name="App.cs", main_source="class App {}"
    )

    cfg = CSharpConfig()
    patch_project_root(tmp_path)
    files = cfg.file_finder(tmp_path)

    assert files == ["src/App.cs"]
