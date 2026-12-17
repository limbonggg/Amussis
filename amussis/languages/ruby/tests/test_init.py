"""Tests for ``amussis.languages.ruby`` configuration wiring.

These tests verify that the Ruby plugin is wired correctly — they do NOT run
RuboCop or any external tool.  They are pure in-process checks of the LangConfig
object that ``generic_lang`` produces.
"""

from __future__ import annotations

import pytest

from amussis.languages import get_lang
from amussis.languages._framework.treesitter import is_available


@pytest.fixture(scope="module")
def ruby_cfg():
    """Return the registered Ruby LangConfig (loaded once per test session)."""
    return get_lang("ruby")


def test_config_name(ruby_cfg):
    assert ruby_cfg.name == "ruby"


def test_config_extensions(ruby_cfg):
    assert ruby_cfg.extensions == [".rb"]


def test_default_src_scans_project_root(ruby_cfg):
    """Rails projects keep app/ at the root, so Ruby scans from the root."""
    assert ruby_cfg.default_src == "."


@pytest.mark.parametrize("marker", [
    "Gemfile",
    "Rakefile",
    ".ruby-version",
    "*.gemspec",
])
def test_detect_markers_present(ruby_cfg, marker):
    assert marker in ruby_cfg.detect_markers, (
        f"Expected detect_marker {marker!r} to be registered"
    )


def test_rubocop_detect_command_registered(ruby_cfg):
    """rubocop_offense must be present so the RuboCop phase can run."""
    assert "rubocop_offense" in ruby_cfg.detect_commands


@pytest.mark.parametrize("label", [
    "Structural analysis",
    "rubocop",
])
def test_has_required_phases(ruby_cfg, label):
    labels = {p.label for p in ruby_cfg.phases}
    assert label in labels, f"Expected phase {label!r} to be present"


def test_shallow_plugin_omits_full_depth_phases(ruby_cfg):
    """A non-full plugin keeps its declared depth regardless of phases.

    Ruby declares ``depth="shallow"``, and ``generic_lang`` keeps that value
    verbatim.  When ``tree_sitter_language_pack`` is importable
    (``treesitter.is_available``), tree-sitter adds the
    ``Coupling + cycles + orphaned`` phase independently: phase presence does
    not promote ``integration_depth``.  Assert depth and phases separately,
    and never ``"full"`` — Ruby ships no hand-written detectors.
    """
    labels = {p.label for p in ruby_cfg.phases}
    assert {"rubocop", "Structural analysis"} <= labels
    assert ruby_cfg.integration_depth == "shallow"

    if is_available():
        assert "Coupling + cycles + orphaned" in labels
    else:
        assert "Coupling + cycles + orphaned" not in labels


_EXCLUDED_DIRS = [".bundle", "coverage", "tmp", "log", "vendor", "bin"]


def test_file_finder_skips_excluded_dirs(tmp_path, ruby_cfg):
    """Files inside excluded directories must not appear in scan results."""
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "app.rb").write_text("class App; end\n")

    for name in _EXCLUDED_DIRS:
        d = tmp_path / name
        d.mkdir(exist_ok=True)
        (d / "noise.rb").write_text("# should be ignored\n")

    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.base.discovery.source import clear_source_file_cache_for_tests

    ctx = RuntimeContext(project_root=tmp_path)
    with runtime_scope(ctx):
        clear_source_file_cache_for_tests()
        files = ruby_cfg.file_finder(tmp_path)

    assert files == ["lib/app.rb"], (
        f"Expected only lib/app.rb but got: {files}"
    )


def test_external_test_dirs_includes_spec(ruby_cfg):
    """Ruby projects frequently use spec/ for RSpec tests."""
    assert "spec" in ruby_cfg.external_test_dirs
    assert "test" in ruby_cfg.external_test_dirs
