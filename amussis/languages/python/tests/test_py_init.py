"""Tests for amussis.languages.python — PythonConfig and configuration data."""

import importlib.util
import shutil
from pathlib import Path

from amussis.engine.contracts.zones import Zone
from amussis.engine.detectors.base import ClassInfo, FunctionInfo
from amussis.languages.python import (
    PY_COMPLEXITY_SIGNALS,
    PY_ENTRY_PATTERNS,
    PY_GOD_RULES,
    PY_SKIP_NAMES,
    PY_ZONE_RULES,
    PythonConfig,
    build_dep_graph,
    find_py_files,
)


class TestPythonConfig:
    def test_instantiation(self):
        config = PythonConfig()
        assert config.build_dep_graph is build_dep_graph
        assert config.file_finder is find_py_files
        assert config.complexity_threshold == 25
        assert config.default_scan_profile == "objective"

    def test_name(self):
        config = PythonConfig()
        assert config.name == "python"

    def test_extensions(self):
        config = PythonConfig()
        assert config.extensions == [".py"]

    def test_exclusions_non_empty(self):
        config = PythonConfig()
        assert len(config.exclusions) > 0
        assert "__pycache__" in config.exclusions

    def test_phases_non_empty(self):
        config = PythonConfig()
        assert len(config.phases) > 0

    def test_phase_labels(self):
        config = PythonConfig()
        phase_labels = [p.label for p in config.phases]
        assert "Unused (ruff)" in phase_labels
        assert "Structural analysis" in phase_labels
        assert "Coupling + cycles + orphaned" in phase_labels
        assert "Code smells" in phase_labels

    def test_detect_commands_populated(self):
        config = PythonConfig()
        assert isinstance(config.detect_commands, dict)
        assert len(config.detect_commands) > 0

    def test_file_finder_extract_and_dep_graph_are_wired_to_the_real_python_helpers(
        self, tmp_path
    ):
        """The config must point at the functions the scan pipeline actually uses.

        A stub or mis-wired hook here is invisible to a `callable()` check but
        makes `amussis scan` find no files, no functions and no dependencies.
        """
        (tmp_path / "mod.py").write_text(
            "import os\n"
            "\n"
            "\n"
            "def helper(a, b):\n"
            "    total = a + b\n"
            "    return total\n"
        )
        config = PythonConfig()

        found = {Path(p).resolve() for p in config.file_finder(tmp_path)}
        assert found == {(tmp_path / "mod.py").resolve()}

        functions = config.extract_functions(tmp_path)
        assert [(f.name, f.line, f.end_line) for f in functions] == [("helper", 4, 6)]

        graph = config.build_dep_graph(tmp_path)
        assert str((tmp_path / "mod.py").resolve()) in graph

    def test_barrel_names(self):
        config = PythonConfig()
        assert "__init__.py" in config.barrel_names

    def test_large_threshold(self):
        config = PythonConfig()
        assert config.large_threshold == 500

    def test_complexity_threshold(self):
        config = PythonConfig()
        assert config.complexity_threshold == 25

    def test_zone_rules_set(self):
        config = PythonConfig()
        assert config.zone_rules is not None
        assert len(config.zone_rules) > 0

    def test_scan_coverage_prerequisites_when_bandit_missing(self, monkeypatch):
        monkeypatch.setattr(shutil, "which", lambda _cmd: None)
        monkeypatch.setattr(importlib.util, "find_spec", lambda _name, *_a, **_k: None)
        config = PythonConfig()
        checks = config.scan_coverage_prerequisites()
        assert checks
        assert checks[0].detector == "security"
        assert checks[0].status == "reduced"

    def test_scan_coverage_prerequisites_when_bandit_present(self, monkeypatch):
        # Availability must match execution: the adapter runs
        # ``sys.executable -m bandit``, so importability is the signal.
        monkeypatch.setattr(shutil, "which", lambda _cmd: None)
        monkeypatch.setattr(importlib.util, "find_spec", lambda _name, *_a, **_k: object())
        config = PythonConfig()
        assert config.scan_coverage_prerequisites() == []

    def test_scan_coverage_prerequisites_ignores_path_only_bandit(self, monkeypatch):
        """A bandit console script from another interpreter is not runnable here."""
        monkeypatch.setattr(shutil, "which", lambda _cmd: "/usr/local/bin/bandit")
        monkeypatch.setattr(importlib.util, "find_spec", lambda _name, *_a, **_k: None)
        config = PythonConfig()
        checks = config.scan_coverage_prerequisites()
        assert checks
        assert checks[0].tool == "bandit"
        assert checks[0].reason == "missing_dependency"


class TestComplexitySignals:
    def test_non_empty(self):
        assert len(PY_COMPLEXITY_SIGNALS) > 0

    def test_signal_names(self):
        names = {s.name for s in PY_COMPLEXITY_SIGNALS}
        assert "imports" in names
        assert "many_params" in names
        assert "deep_nesting" in names

    def test_all_have_weight(self):
        for s in PY_COMPLEXITY_SIGNALS:
            assert isinstance(s.weight, int)
            assert s.weight >= 1

    def test_compute_or_pattern(self):
        """Each signal has either a pattern or a compute function."""
        for s in PY_COMPLEXITY_SIGNALS:
            assert s.pattern is not None or s.compute is not None


class TestGodRules:
    def test_non_empty(self):
        assert len(PY_GOD_RULES) > 0

    def test_rule_names(self):
        names = {r.name for r in PY_GOD_RULES}
        assert "methods" in names
        assert "attributes" in names

    def test_all_have_threshold(self):
        for r in PY_GOD_RULES:
            assert isinstance(r.threshold, int)
            assert r.threshold > 0

    def test_extract_reads_its_own_metric_from_the_class_record(self):
        """Each rule must read the metric its name promises.

        A rule wired to the wrong key silently stops firing: the god-class
        detector would report zero violations forever without failing a
        `callable()` check. `long_methods` must also count only long bodies.
        """
        info = ClassInfo(
            name="Big",
            file="a.py",
            line=1,
            loc=120,
            methods=[
                FunctionInfo("m1", "a.py", 2, 3, 60, "body", "norm"),
                FunctionInfo("m2", "a.py", 70, 72, 10, "body", "norm"),
            ],
            attributes=["a", "b"],
            base_classes=["Base"],
        )
        by_name = {rule.name: rule for rule in PY_GOD_RULES}

        assert by_name["methods"].extract(info) == 2
        assert by_name["attributes"].extract(info) == 2
        assert by_name["base_classes"].extract(info) == 1
        assert by_name["long_methods"].extract(info) == 1


class TestSkipNames:
    def test_non_empty(self):
        assert len(PY_SKIP_NAMES) > 0

    def test_init_in_skip(self):
        assert "__init__.py" in PY_SKIP_NAMES

    def test_conftest_in_skip(self):
        assert "conftest.py" in PY_SKIP_NAMES


class TestEntryPatterns:
    def test_non_empty(self):
        assert len(PY_ENTRY_PATTERNS) > 0

    def test_main_pattern(self):
        assert "__main__.py" in PY_ENTRY_PATTERNS

    def test_test_patterns(self):
        assert any("test" in p for p in PY_ENTRY_PATTERNS)


class TestZoneRules:
    def test_non_empty(self):
        assert len(PY_ZONE_RULES) > 0

    def test_generated_zone_present(self):
        zones = {r.zone for r in PY_ZONE_RULES}
        assert Zone.GENERATED in zones

    def test_test_zone_present(self):
        zones = {r.zone for r in PY_ZONE_RULES}
        assert Zone.TEST in zones

    def test_test_prefix_pattern_present(self):
        test_rule = next((r for r in PY_ZONE_RULES if r.zone == Zone.TEST), None)
        assert test_rule is not None
        assert "test_" in test_rule.patterns
