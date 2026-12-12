"""Tests for ``amussis export --format sarif``.

The builder is exercised directly (pure mapping, no project fixture);
the handler is exercised through ``CommandRuntime`` injection following
the plan/show patterns, with one subprocess test pinning the real CLI
exit codes and stream discipline.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.export.cmd as export_cmd_mod
from amussis.app.commands.export.cmd import cmd_export
from amussis.app.commands.export.sarif import (
    SARIF_SCHEMA,
    SARIF_VERSION,
    build_sarif_document,
    is_exportable,
    level_for_tier,
)
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.registry import get_command_handlers
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    CommandError,
    UsageError,
)
from amussis.base.registry import DETECTORS
from amussis.cli import create_parser

REPO_ROOT = Path(__file__).resolve().parents[4]


def _issue(**overrides):
    base = {
        "id": "unused::src/a.py::x",
        "detector": "unused",
        "file": "src/a.py",
        "tier": 3,
        "confidence": "high",
        "summary": "Unused import x",
        "detail": {"line": 7},
        "status": "open",
        "origin": "scan",
    }
    base.update(overrides)
    return base


def _args(**overrides):
    base = {"format": "sarif", "output": None, "state": None, "lang": None}
    base.update(overrides)
    return SimpleNamespace(**base)


def _runtime(state: dict) -> CommandRuntime:
    return CommandRuntime(config={}, state=state, state_path=None)


def _scanned_state(**issues):
    return {
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_metadata": {"source": "scan"},
        "work_items": dict(issues),
    }


def _run_export(**overrides):
    base = {"format": "sarif", "output": None, "state": None, "lang": None}
    base.update(overrides)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------------------
# Builder: structure, mapping, consistency
# ---------------------------------------------------------------------------


class TestSarifStructure:
    def test_document_shell(self):
        doc = build_sarif_document([_issue()], tool_version="9.9.9")
        assert doc["$schema"] == SARIF_SCHEMA
        assert doc["version"] == SARIF_VERSION == "2.1.0"
        assert len(doc["runs"]) == 1
        driver = doc["runs"][0]["tool"]["driver"]
        assert driver["name"] == "Amussis"
        assert driver["version"] == "9.9.9"
        assert driver["informationUri"].startswith("https://")

    def test_result_shape_and_location(self):
        doc = build_sarif_document([_issue()], tool_version="1.0")
        [result] = doc["runs"][0]["results"]
        assert result["ruleId"] == "unused"
        assert result["message"] == {"text": "Unused import x"}
        location = result["locations"][0]["physicalLocation"]
        assert location["artifactLocation"]["uri"] == "src/a.py"
        assert location["region"] == {"startLine": 7}

    def test_rule_catalogued_from_registry(self):
        doc = build_sarif_document([_issue()], tool_version="1.0")
        [rule] = doc["runs"][0]["tool"]["driver"]["rules"]
        meta = DETECTORS["unused"]
        assert rule["id"] == "unused"
        assert rule["shortDescription"] == {"text": meta.display}
        assert rule["fullDescription"] == {"text": meta.guidance}

    def test_every_result_rule_is_declared(self):
        issues = [
            _issue(),
            _issue(
                id="security::src/b.py::y",
                detector="security",
                file="src/b.py",
                summary="Hardcoded secret",
            ),
            _issue(
                id="retired_detector::src/c.py::z",
                detector="retired_detector",
                file="src/c.py",
                summary="Legacy finding",
            ),
        ]
        doc = build_sarif_document(issues, tool_version="1.0")
        rule_ids = {r["id"] for r in doc["runs"][0]["tool"]["driver"]["rules"]}
        result_ids = {r["ruleId"] for r in doc["runs"][0]["results"]}
        assert result_ids <= rule_ids
        assert "retired_detector" in rule_ids

    @pytest.mark.parametrize("file_value", [".", ""])
    def test_codebase_wide_finding_has_no_junk_uri(self, file_value):
        """``file="."`` is the test-coverage rollup sentinel and ``""``
        names no file; both must omit locations instead of emitting an
        artifact URI code-scanning consumers reject."""
        doc = build_sarif_document(
            [_issue(file=file_value, detail={"line": 3})], tool_version="1.0"
        )
        result = doc["runs"][0]["results"][0]
        assert "locations" not in result

    @pytest.mark.parametrize("detector", ["", "   ", None])
    def test_blank_detector_reads_as_unknown_rule(self, detector):
        """A blank detector must still name a declared rule."""
        doc = build_sarif_document(
            [_issue(detector=detector)], tool_version="1.0"
        )
        [result] = doc["runs"][0]["results"]
        rule_ids = {r["id"] for r in doc["runs"][0]["tool"]["driver"]["rules"]}
        assert result["ruleId"] == "unknown"
        assert "unknown" in rule_ids

    def test_empty_document_is_wellformed(self):
        doc = build_sarif_document([], tool_version="1.0")
        assert doc["runs"][0]["results"] == []
        assert doc["runs"][0]["tool"]["driver"]["rules"] == []


class TestLevelMapping:
    @pytest.mark.parametrize(
        ("tier", "expected"),
        [(4, "error"), (3, "error"), (2, "warning"), (1, "note")],
    )
    def test_tier_to_level(self, tier, expected):
        assert level_for_tier(tier) == expected

    @pytest.mark.parametrize("tier", [None, "3", 2.0, True, 0, 99])
    def test_unreadable_tier_is_note(self, tier):
        assert level_for_tier(tier) == "note"

    def test_security_tier4_result_is_error(self):
        doc = build_sarif_document(
            [_issue(detector="security", tier=4)], tool_version="1.0"
        )
        assert doc["runs"][0]["results"][0]["level"] == "error"


class TestRegionHandling:
    def test_file_level_finding_omits_region(self):
        doc = build_sarif_document([_issue(detail={})], tool_version="1.0")
        location = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
        assert "region" not in location

    def test_lines_list_first_valid_entry_wins(self):
        doc = build_sarif_document(
            [_issue(detail={"lines": [0, "bad", 12, 30]})], tool_version="1.0"
        )
        location = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
        assert location["region"] == {"startLine": 12}

    def test_invalid_line_omits_region(self):
        doc = build_sarif_document(
            [_issue(detail={"line": "7"})], tool_version="1.0"
        )
        location = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
        assert "region" not in location

    def test_windows_separator_normalized_to_posix_uri(self):
        doc = build_sarif_document(
            [_issue(file="src\\pkg\\a.py")], tool_version="1.0"
        )
        location = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
        assert location["artifactLocation"]["uri"] == "src/pkg/a.py"


class TestProperties:
    def test_properties_carry_record_fields(self):
        doc = build_sarif_document(
            [_issue(zone="production")], tool_version="1.0"
        )
        props = doc["runs"][0]["results"][0]["properties"]
        assert props["id"] == "unused::src/a.py::x"
        assert props["status"] == "open"
        assert props["confidence"] == "high"
        assert props["tier"] == 3
        assert props["provenance"] == "scan"
        assert props["dimension"] == "Code quality"
        assert props["zone"] == "production"

    def test_provenance_infers_review_origin_without_key(self):
        """A review record missing ``origin`` still reports its origin."""
        issue = _issue(detector="review")
        del issue["origin"]
        doc = build_sarif_document([issue], tool_version="1.0")
        props = doc["runs"][0]["results"][0]["properties"]
        assert props["provenance"] == "review_import"

    def test_unreadable_tier_property_is_omitted(self):
        doc = build_sarif_document([_issue(tier="3")], tool_version="1.0")
        props = doc["runs"][0]["results"][0]["properties"]
        assert "tier" not in props
        assert doc["runs"][0]["results"][0]["level"] == "note"

    def test_missing_dimension_and_zone_are_omitted(self):
        doc = build_sarif_document(
            [_issue(detector="review")], tool_version="1.0"
        )
        props = doc["runs"][0]["results"][0]["properties"]
        assert "dimension" not in props
        assert "zone" not in props


class TestOpenOnlyFilter:
    @pytest.mark.parametrize(
        "status", ["fixed", "wontfix", "false_positive", "auto_resolved", "deferred"]
    )
    def test_non_open_issue_is_not_exportable(self, status):
        assert is_exportable(_issue(status=status)) is False

    def test_open_issue_is_exportable(self):
        assert is_exportable(_issue()) is True

    def test_suppressed_open_issue_is_not_exportable(self):
        assert is_exportable(_issue(suppressed=True)) is False

    def test_handler_drops_non_open_and_suppressed(self, monkeypatch, capsys):
        state = _scanned_state(
            **{
                "unused::src/a.py::x": _issue(),
                "unused::src/b.py::y": _issue(
                    id="unused::src/b.py::y", file="src/b.py", status="fixed"
                ),
                "unused::src/c.py::z": _issue(
                    id="unused::src/c.py::z",
                    file="src/c.py",
                    suppressed=True,
                ),
            }
        )
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(state),
        )
        cmd_export(_args())
        doc = json.loads(capsys.readouterr().out)
        results = doc["runs"][0]["results"]
        assert [r["properties"]["id"] for r in results] == ["unused::src/a.py::x"]


# ---------------------------------------------------------------------------
# Handler: formats, output file, scan gate, determinism
# ---------------------------------------------------------------------------


class TestCmdExport:
    def test_command_registered(self):
        handler = get_command_handlers()["export"]
        assert handler is export_cmd_mod.cmd_export or callable(handler)
        parser = create_parser()
        args = parser.parse_args(["export", "--format", "sarif"])
        assert args.command == "export"
        assert args.format == "sarif"

    def test_default_format_is_sarif(self):
        args = create_parser().parse_args(["export"])
        assert args.format == "sarif"

    def test_unknown_format_is_usage_error(self, monkeypatch):
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(_scanned_state()),
        )
        with pytest.raises(UsageError) as excinfo:
            cmd_export(_args(format="csv"))
        assert excinfo.value.exit_code == EXIT_USAGE
        assert "csv" in excinfo.value.message

    def test_no_scan_is_scan_required(self, monkeypatch, capsys):
        unscanned = {"work_items": {}, "last_scan": None}
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(unscanned),
        )
        with pytest.raises(Exception) as excinfo:
            cmd_export(_args())
        assert excinfo.value.exit_code == EXIT_BLOCKED
        assert capsys.readouterr().out == ""

    def test_stdout_carries_only_the_document(self, monkeypatch, capsys):
        state = _scanned_state(**{"unused::src/a.py::x": _issue()})
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(state),
        )
        cmd_export(_args())
        captured = capsys.readouterr()
        doc = json.loads(captured.out)
        assert doc["version"] == "2.1.0"
        assert captured.err == ""

    def test_output_file_is_the_artifact_stdout_empty(self, monkeypatch, tmp_path, capsys):
        state = _scanned_state(**{"unused::src/a.py::x": _issue()})
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(state),
        )
        output_path = tmp_path / "results.sarif"
        cmd_export(_args(output=str(output_path)))
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "results.sarif" in captured.err
        doc = json.loads(output_path.read_text(encoding="utf-8"))
        assert doc["runs"][0]["results"][0]["ruleId"] == "unused"

    def test_existing_output_file_refused(self, monkeypatch, tmp_path, capsys):
        state = _scanned_state(**{"unused::src/a.py::x": _issue()})
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(state),
        )
        output_path = tmp_path / "results.sarif"
        output_path.write_text("keep me", encoding="utf-8")
        with pytest.raises(UsageError, match="already exists") as excinfo:
            cmd_export(_args(output=str(output_path)))
        assert excinfo.value.exit_code == EXIT_USAGE
        assert capsys.readouterr().out == ""
        assert output_path.read_text(encoding="utf-8") == "keep me"

    def test_unwritable_output_is_a_command_error(self, monkeypatch, tmp_path, capsys):
        state = _scanned_state(**{"unused::src/a.py::x": _issue()})
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(state),
        )

        def _denied(*_args, **_kwargs):
            raise OSError("permission denied")

        monkeypatch.setattr(export_cmd_mod, "safe_write_text", _denied)
        output_path = tmp_path / "results.sarif"
        with pytest.raises(CommandError, match="Could not write") as excinfo:
            cmd_export(_args(output=str(output_path)))
        assert excinfo.value.exit_code == 1
        assert capsys.readouterr().out == ""
        assert not output_path.exists()

    def test_tool_version_fallback_is_unknown(self, monkeypatch):
        from importlib.metadata import PackageNotFoundError

        def _missing(_name):
            raise PackageNotFoundError("amussis")

        monkeypatch.setattr(export_cmd_mod, "get_version", _missing)
        assert export_cmd_mod._tool_version() == "unknown"

    def test_two_runs_are_byte_identical(self, monkeypatch, capsys):
        issues = {
            "unused::src/b.py::y": _issue(
                id="unused::src/b.py::y", file="src/b.py", summary="B"
            ),
            "security::src/a.py::x": _issue(
                id="security::src/a.py::x",
                detector="security",
                file="src/a.py",
                tier=4,
                summary="A",
            ),
            "unused::src/a.py::x": _issue(),
        }
        state = _scanned_state(**issues)
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(state),
        )
        cmd_export(_args())
        first = capsys.readouterr().out
        # Reversed insertion order must not change the document.
        reversed_state = _scanned_state(
            **dict(reversed(list(issues.items())))
        )
        monkeypatch.setattr(
            export_cmd_mod,
            "command_runtime",
            lambda args: _runtime(reversed_state),
        )
        cmd_export(_args())
        second = capsys.readouterr().out
        assert first == second
        assert first.endswith("\n")


# ---------------------------------------------------------------------------
# Real CLI: exit codes end to end
# ---------------------------------------------------------------------------


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _project_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    state = {
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_metadata": {"source": "scan"},
        "work_items": {
            "unused::src/sample.py::answer": {
                "id": "unused::src/sample.py::answer",
                "detector": "unused",
                "file": "src/sample.py",
                "tier": 3,
                "confidence": "medium",
                "summary": "Unused function answer",
                "detail": {"line": 1},
                "status": "open",
                "origin": "scan",
            }
        },
    }
    state_file = root / ".amussis" / "state-python.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    return root


def _run_cli(tmp_path: Path, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=root,
        env=_cli_env(root, tmp_path),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )


class TestExportCli:
    def test_export_to_stdout_exit_0(self, tmp_path):
        root = _project_fixture(tmp_path)
        result = _run_cli(tmp_path, root, "export", "--format", "sarif")
        assert result.returncode == 0, result.stdout + result.stderr
        doc = json.loads(result.stdout)
        assert doc["version"] == "2.1.0"
        assert doc["runs"][0]["results"][0]["ruleId"] == "unused"

    def test_export_without_scan_exit_3(self, tmp_path):
        root = tmp_path / "empty"
        root.mkdir(parents=True)
        result = _run_cli(tmp_path, root, "export", "--format", "sarif")
        assert result.returncode == 3, result.stdout + result.stderr
        assert result.stdout == ""

    def test_export_unknown_format_exit_2(self, tmp_path):
        root = _project_fixture(tmp_path)
        result = _run_cli(tmp_path, root, "export", "--format", "csv")
        assert result.returncode == 2, result.stdout + result.stderr
        assert result.stdout == ""

    def test_export_output_file_stdout_empty(self, tmp_path):
        root = _project_fixture(tmp_path)
        output_path = root / "results.sarif"
        result = _run_cli(
            tmp_path, root, "export", "--format", "sarif", "--output", str(output_path)
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == ""
        assert json.loads(output_path.read_text(encoding="utf-8"))["version"] == "2.1.0"

    def test_export_refuses_existing_output_exit_2(self, tmp_path):
        root = _project_fixture(tmp_path)
        output_path = root / "results.sarif"
        output_path.write_text("keep me", encoding="utf-8")
        result = _run_cli(
            tmp_path, root, "export", "--format", "sarif", "--output", str(output_path)
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert output_path.read_text(encoding="utf-8") == "keep me"
