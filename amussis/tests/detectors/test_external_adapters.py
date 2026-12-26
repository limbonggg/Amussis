"""Tests for external tool adapters: Knip, ruff smells, and bandit.

Each adapter must:
  1. Return None (not crash) when the tool is not installed.
  2. Correctly parse the tool's JSON output format.
  3. Produce entries/issues in the structure the phase runners expect.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.languages.typescript.detectors.knip_adapter import (
    detect_with_knip_result,
)


class TestKnipAdapter:
    """Knip failures must be distinguishable from a clean report.

    Each test states the state explicitly: ``detect_with_knip_result`` has to
    tell "knip ran and found nothing" (``[]`` with ``ok``) from "knip never
    read the tree" (``None`` with a reason), because only the first is a clean
    result for ``detect exports``.
    """

    def _install_knip(self, root: Path) -> None:
        (root / "node_modules" / ".bin").mkdir(parents=True, exist_ok=True)
        (root / "node_modules" / ".bin" / "knip").touch()

    def _run_detect(
        self,
        path: Path,
        stdout: str = "",
        *,
        install_root: Path | None = None,
        returncode: int = 0,
        stderr: str = "",
        which: str | None = "/usr/bin/npx",
        side_effect: BaseException | None = None,
    ):
        """Patch knip_adapter.run_bounded to return a synthetic Knip result."""
        self._install_knip(path if install_root is None else install_root)
        mock_result = MagicMock()
        mock_result.stdout = stdout
        mock_result.stderr = stderr
        mock_result.returncode = returncode
        mock_result.truncated = False
        with patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value=which,
        ), patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=mock_result,
            side_effect=side_effect,
        ):
            return detect_with_knip_result(path)

    def _report(self, root: Path, **issue_fields) -> str:
        return json.dumps({"issues": [{"file": str(root / "index.ts"), **issue_fields}]})

    def test_missing_npx_is_reported_as_its_own_state(self, tmp_path):
        entries, status = self._run_detect(tmp_path, which=None)
        assert entries is None
        assert status.state == "missing_npx"
        assert "Node.js" in status.refusal_reason()

    def test_npx_vanishing_at_run_time_is_not_a_clean_result(self, tmp_path):
        entries, status = self._run_detect(
            tmp_path, side_effect=FileNotFoundError("npx not found")
        )
        assert entries is None
        assert status.state == "missing_npx"

    def test_timeout_is_reported(self, tmp_path):
        entries, status = self._run_detect(
            tmp_path, side_effect=subprocess.TimeoutExpired("npx", 120)
        )
        assert entries is None
        assert status.state == "timeout"

    def test_empty_output_is_not_a_clean_result(self, tmp_path):
        entries, status = self._run_detect(tmp_path, stdout="")
        assert entries is None
        assert status.state == "empty_output"

    def test_invalid_json_is_not_a_clean_result(self, tmp_path):
        entries, status = self._run_detect(tmp_path, stdout="not-json")
        assert entries is None
        assert status.state == "parse_error"

    def test_clean_report_is_the_only_clean_result(self, tmp_path):
        entries, status = self._run_detect(tmp_path, stdout=json.dumps({"issues": []}))
        assert entries == []
        assert status.ran
        assert status.refusal_reason() is None

    def test_issue_exit_code_still_counts_as_a_measured_run(self, tmp_path):
        stdout = self._report(
            tmp_path, exports=[{"name": "unused", "line": 1, "col": 0}]
        )
        entries, status = self._run_detect(tmp_path, stdout, returncode=1)
        assert status.ran
        assert [entry["name"] for entry in entries] == ["unused"]

    def test_could_not_run_exit_code_refuses_even_with_a_parsable_report(self, tmp_path):
        entries, status = self._run_detect(
            tmp_path,
            json.dumps({"issues": []}),
            returncode=2,
            stderr="Error: Could not load plugin esbuild\n",
        )
        assert entries is None
        assert status.state == "error"
        reason = status.refusal_reason()
        assert "exited with code 2" in reason
        assert "Could not load plugin esbuild" in reason

    def test_npm_notice_noise_does_not_hide_knips_own_error(self, tmp_path):
        entries, status = self._run_detect(
            tmp_path,
            json.dumps({"issues": []}),
            returncode=2,
            stderr=(
                "npm notice run npx npm notice run 'knip' --reporter json\n"
                "Error: Could not resolve entry (index.tsx)\n"
            ),
        )
        assert entries is None
        reason = status.refusal_reason()
        assert "npm notice" not in reason
        assert "Could not resolve entry" in reason

    def test_parses_dead_exports(self, tmp_path):
        stdout = self._report(
            tmp_path, exports=[{"name": "unused", "line": 1, "col": 7, "pos": 42}]
        )
        entries, status = self._run_detect(tmp_path, stdout)
        assert status.ran
        assert len(entries) == 1
        assert entries[0]["name"] == "unused"
        assert entries[0]["kind"] == "export"
        assert entries[0]["line"] == 1

    def test_nested_pos_line_is_kept_as_a_fallback(self, tmp_path):
        stdout = self._report(
            tmp_path, exports=[{"name": "unused", "pos": {"start": {"line": 2, "col": 0}}}]
        )
        entries, _status = self._run_detect(tmp_path, stdout)
        assert [entry["line"] for entry in entries] == [2]

    def test_parses_dead_type_exports(self, tmp_path):
        stdout = self._report(
            tmp_path, types=[{"name": "MyType", "line": 2, "col": 0}]
        )
        entries, _status = self._run_detect(tmp_path, stdout)
        assert entries is not None
        assert any(entry["kind"] == "type" and entry["name"] == "MyType" for entry in entries)

    def test_skips_files_outside_scan_path(self, tmp_path):
        stdout = json.dumps(
            {
                "issues": [
                    {
                        "file": "/other/path/file.ts",
                        "exports": [{"name": "gone", "line": 1, "col": 0}],
                    }
                ]
            }
        )
        entries, status = self._run_detect(tmp_path, stdout)
        assert status.ran
        assert entries == []

    def test_missing_scan_path_refuses_and_names_an_existing_tree(self, tmp_path):
        entries, status = self._run_detect(
            tmp_path / "src", install_root=tmp_path
        )
        assert entries is None
        assert status.state == "scan_path_missing"
        reason = status.refusal_reason()
        assert "is not a directory" in reason
        assert f"--path {tmp_path}" in reason


from amussis.languages.python.detectors.ruff_smells import detect_with_ruff_smells  # noqa: E402,I001


class TestRuffSmellsAdapter:
    def _run_detect(self, stdout: str, *, returncode: int = 0):
        mock_result = MagicMock()
        mock_result.stdout = stdout
        mock_result.returncode = returncode

        with patch(
            "amussis.languages.python.detectors.ruff_cli.run_bounded",
            return_value=mock_result,
        ):
            return detect_with_ruff_smells(Path("/fake/project"))

    def test_returns_none_when_ruff_not_installed(self):
        with patch(
            "amussis.languages.python.detectors.ruff_cli.run_bounded",
            side_effect=FileNotFoundError("ruff not found"),
        ):
            assert detect_with_ruff_smells(Path("/fake/project")) is None

    def test_returns_none_on_timeout(self):
        with patch(
            "amussis.languages.python.detectors.ruff_cli.run_bounded",
            side_effect=subprocess.TimeoutExpired("ruff", 60),
        ):
            assert detect_with_ruff_smells(Path("/fake/project")) is None

    def test_returns_none_when_batch_shim_invocation_is_refused(self):
        with patch(
            "amussis.languages.python.detectors.ruff_cli.run_bounded",
            side_effect=UnsafeToolInvocationError(
                "batch shim invocation refused: argv[2] contains '&'"
            ),
        ):
            assert detect_with_ruff_smells(Path("/fake/project")) is None

    def test_returns_empty_on_no_diagnostics(self):
        result = self._run_detect(stdout="[]")
        assert result == []

    def test_returns_empty_on_empty_output(self):
        """Exit 0 is ruff's own "no violations", so no output is clean."""
        result = self._run_detect(stdout="")
        assert result == []

    def test_returns_none_on_nonzero_exit_with_empty_output(self):
        """Exit 2 is "ruff did not run"; it used to read as zero findings."""
        assert self._run_detect(stdout="", returncode=2) is None

    def test_returns_none_on_nonzero_exit_with_parsable_output(self):
        """A report alongside a failure exit is not a trusted report."""
        diagnostics = [
            {
                "code": "E722",
                "filename": "/project/x.py",
                "message": "Do not use bare 'except'",
                "location": {"row": 1, "column": 0},
            }
        ]
        assert self._run_detect(json.dumps(diagnostics), returncode=2) is None

    def test_returns_none_when_violations_exit_has_no_report(self):
        """Exit 1 asserts a violation exists; an empty report loses it."""
        assert self._run_detect(stdout="", returncode=1) is None

    def test_returns_none_when_violations_exit_reports_nothing(self):
        assert self._run_detect(stdout="[]", returncode=1) is None

    def test_returns_none_on_invalid_json(self):
        result = self._run_detect(stdout="not-json")
        assert result is None

    def test_parses_b007_unused_loop_var(self):
        diagnostics = [
            {
                "code": "B007",
                "filename": "/project/util.py",
                "message": "Loop control variable `i` not used in loop body",
                "location": {"row": 10, "column": 4},
            }
        ]
        result = self._run_detect(stdout=json.dumps(diagnostics))
        assert result is not None
        assert len(result) == 1
        entry = result[0]
        assert entry["id"] == "unused_loop_var"
        assert entry["severity"] == "medium"
        assert len(entry["matches"]) == 1
        assert entry["matches"][0]["line"] == 10

    def test_parses_e711_none_comparison(self):
        diagnostics = [
            {
                "code": "E711",
                "filename": "/project/utils.py",
                "message": "Comparison to `None` (use `is`)",
                "location": {"row": 5, "column": 8},
            }
        ]
        result = self._run_detect(stdout=json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "none_comparison" for e in result)

    def test_parses_w605_invalid_escape(self):
        diagnostics = [
            {
                "code": "W605",
                "filename": "/project/parse.py",
                "message": r"Invalid escape sequence: `\d`",
                "location": {"row": 3, "column": 0},
            }
        ]
        result = self._run_detect(stdout=json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "invalid_escape" for e in result)

    def test_groups_multiple_matches_by_code(self):
        diagnostics = [
            {
                "code": "B907",
                "filename": "/project/x.py",
                "message": "unknown",
                "location": {"row": 1, "column": 0},
            },
            {
                "code": "E711",
                "filename": "/project/a.py",
                "message": "None comparison",
                "location": {"row": 3, "column": 0},
            },
            {
                "code": "E711",
                "filename": "/project/b.py",
                "message": "None comparison",
                "location": {"row": 7, "column": 0},
            },
        ]
        result = self._run_detect(stdout=json.dumps(diagnostics))
        assert result is not None
        none_entries = [e for e in result if e["id"] == "none_comparison"]
        assert len(none_entries) == 1
        assert len(none_entries[0]["matches"]) == 2

    def test_unknown_codes_are_skipped(self):
        diagnostics = [
            {
                "code": "Z999",
                "filename": "/project/x.py",
                "message": "unknown rule",
                "location": {"row": 1, "column": 0},
            }
        ]
        result = self._run_detect(stdout=json.dumps(diagnostics))
        assert result == []

    def test_smell_entry_has_required_fields(self):
        diagnostics = [
            {
                "code": "B904",
                "filename": "/project/ex.py",
                "message": "Use `raise from` in except clause",
                "location": {"row": 20, "column": 8},
            }
        ]
        result = self._run_detect(stdout=json.dumps(diagnostics))
        assert result is not None and len(result) == 1
        entry = result[0]
        assert "id" in entry
        assert "label" in entry
        assert "severity" in entry
        assert "matches" in entry
        assert isinstance(entry["matches"], list)


from amussis.languages.python.detectors.bandit_adapter import (  # noqa: E402
    _to_security_entry,
    detect_with_bandit_result,
)


class TestBanditAdapter:
    def _bandit_result(self, results: list[dict], metrics: dict | None = None) -> str:
        return json.dumps({"results": results, "errors": [], "metrics": metrics or {}})

    def _run_detect(self, stdout: str, tmp_path=None):
        mock_result = MagicMock()
        mock_result.stdout = stdout
        mock_result.returncode = 0
        path = tmp_path or Path("/fake/project")

        with patch(
            "amussis.languages.python.detectors.bandit_adapter.run_bounded",
            return_value=mock_result,
        ):
            return detect_with_bandit_result(path, zone_map=None)

    def test_returns_missing_tool_status_when_bandit_not_installed(self, tmp_path):
        with patch(
            "amussis.languages.python.detectors.bandit_adapter.run_bounded",
            side_effect=FileNotFoundError("bandit not found"),
        ):
            result = detect_with_bandit_result(tmp_path, zone_map=None)
        assert result.status.state == "missing_tool"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.detector == "security"
        assert coverage.status == "reduced"

    def test_returns_timeout_status_on_timeout(self, tmp_path):
        with patch(
            "amussis.languages.python.detectors.bandit_adapter.run_bounded",
            side_effect=subprocess.TimeoutExpired("bandit", 120),
        ):
            result = detect_with_bandit_result(tmp_path, zone_map=None)
        assert result.status.state == "timeout"
        assert result.status.coverage() is not None

    def test_returns_empty_on_no_issues(self):
        result = self._run_detect(stdout=self._bandit_result([]))
        assert result.status.state == "ok"
        assert result.entries == []
        assert result.files_scanned == 0

    def test_returns_empty_on_empty_stdout(self):
        result = self._run_detect(stdout="")
        assert result.status.state == "ok"
        assert result.entries == []

    def test_returns_parse_error_on_invalid_json(self):
        mock_result = MagicMock()
        mock_result.stdout = "not-json"
        with patch(
            "amussis.languages.python.detectors.bandit_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_bandit_result(Path("/fake"), zone_map=None)
        assert result.status.state == "parse_error"
        assert result.entries == []
        assert result.status.coverage() is not None

    def test_parses_high_severity_issue(self):
        raw = [
            {
                "filename": "/project/app.py",
                "issue_severity": "HIGH",
                "issue_confidence": "HIGH",
                "issue_text": "Use of exec detected.",
                "line_number": 42,
                "test_id": "B102",
                "test_name": "exec_used",
                "code": "exec(user_input)",
                "more_info": "https://bandit.readthedocs.io",
            }
        ]
        result = self._run_detect(stdout=self._bandit_result(raw))
        entries = result.entries
        assert len(entries) == 1
        e = entries[0]
        assert e["confidence"] == "high"
        assert e["tier"] == 4
        assert "B102" in e["summary"]
        assert e["detail"]["kind"] == "B102"
        assert e["detail"]["source"] == "bandit"

    def test_parses_medium_severity_issue(self):
        raw = [
            {
                "filename": "/project/api.py",
                "issue_severity": "MEDIUM",
                "issue_confidence": "HIGH",
                "issue_text": "Consider possible security implications.",
                "line_number": 10,
                "test_id": "B608",
                "test_name": "hardcoded_sql_expressions",
                "code": "query = 'SELECT * FROM users WHERE id=' + uid",
                "more_info": "",
            }
        ]
        result = self._run_detect(stdout=self._bandit_result(raw))
        entries = result.entries
        assert len(entries) == 1
        assert entries[0]["confidence"] == "medium"
        assert entries[0]["tier"] == 3

    def test_suppresses_low_severity_low_confidence(self):
        raw = [
            {
                "filename": "/project/utils.py",
                "issue_severity": "LOW",
                "issue_confidence": "LOW",
                "issue_text": "Very noisy low-signal issue.",
                "line_number": 5,
                "test_id": "B999",
                "test_name": "fake_low_rule",
                "code": "x = 1",
                "more_info": "",
            }
        ]
        result = self._run_detect(stdout=self._bandit_result(raw))
        assert result.entries == []

    def test_skips_cross_lang_overlap_ids(self):
        """B105 (hardcoded_password_string) overlaps with cross-lang detector — skip it."""
        raw = [
            {
                "filename": "/project/config.py",
                "issue_severity": "HIGH",
                "issue_confidence": "HIGH",
                "issue_text": "Possible hardcoded password.",
                "line_number": 3,
                "test_id": "B105",
                "test_name": "hardcoded_password_string",
                "code": 'password = "abc123"',
                "more_info": "",
            }
        ]
        result = self._run_detect(stdout=self._bandit_result(raw))
        assert result.entries == []

    def test_issue_name_is_stable_and_unique(self):
        raw = [
            {
                "filename": "/project/app.py",
                "issue_severity": "HIGH",
                "issue_confidence": "HIGH",
                "issue_text": "exec() usage",
                "line_number": 10,
                "test_id": "B102",
                "test_name": "exec_used",
                "code": "exec(x)",
                "more_info": "",
            }
        ]
        result = self._run_detect(stdout=self._bandit_result(raw))
        entries = result.entries
        assert "B102" in entries[0]["name"]
        assert "10" in entries[0]["name"]

    def test_to_security_entry_returns_none_for_empty_filename(self):
        result = _to_security_entry({"filename": "", "test_id": "B102"}, zone_map=None)
        assert result is None

    def test_counts_files_scanned_from_metrics(self):
        metrics = {
            "/project/a.py": {"loc": 10},
            "/project/b.py": {"loc": 20},
            "_totals": {"loc": 30},
        }
        stdout = self._bandit_result([], metrics=metrics)
        result = self._run_detect(stdout=stdout)
        files_scanned = result.files_scanned
        assert files_scanned == 2

    def test_exclude_dirs_passed_to_subprocess(self):
        """When exclude_dirs is provided, bandit receives --exclude flag."""
        captured_cmd = []

        def _capture_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            mock_result = MagicMock()
            mock_result.stdout = self._bandit_result([])
            return mock_result

        with patch(
            "amussis.languages.python.detectors.bandit_adapter.run_bounded",
            side_effect=_capture_run,
        ):
            detect_with_bandit_result(
                Path("/project"),
                zone_map=None,
                exclude_dirs=["/project/.venv", "/project/node_modules"],
            )

        assert "--exclude" in captured_cmd
        idx = captured_cmd.index("--exclude")
        exclude_value = captured_cmd[idx + 1]
        assert "/project/.venv" in exclude_value
        assert "/project/node_modules" in exclude_value

    def test_no_exclude_flag_when_exclude_dirs_empty(self):
        """When exclude_dirs is empty, --exclude is not added."""
        captured_cmd = []

        def _capture_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            mock_result = MagicMock()
            mock_result.stdout = self._bandit_result([])
            return mock_result

        with patch(
            "amussis.languages.python.detectors.bandit_adapter.run_bounded",
            side_effect=_capture_run,
        ):
            detect_with_bandit_result(Path("/project"), zone_map=None, exclude_dirs=[])

        assert "--exclude" not in captured_cmd


class TestBanditExcludeIntegration:
    """Verify PythonConfig passes exclusion dirs to bandit."""

    def test_detect_lang_security_passes_exclusions_to_bandit(self):
        from amussis.languages.python import PythonConfig

        config = PythonConfig()
        captured_kwargs = {}

        def _fake_bandit(discovered_files, zone_map, **kwargs):
            from amussis.languages.python.detectors.bandit_adapter import (
                BanditRunStatus,
                BanditScanResult,
            )

            captured_kwargs["files"] = discovered_files
            captured_kwargs.update(kwargs)
            return BanditScanResult(
                entries=[], files_scanned=0, status=BanditRunStatus(state="ok")
            )

        fake_exclude_dirs = ["/project/src/.venv", "/project/src/__pycache__", "/project/src/vendor"]
        files = ["/project/src/app.py", "/project/src/utils.py"]
        with patch(
            "amussis.languages.python._security.detect_with_bandit_files", _fake_bandit
        ), patch(
            "amussis.languages.python._security.collect_exclude_dirs",
            return_value=fake_exclude_dirs,
        ):
            config.detect_lang_security_detailed(files, zone_map=None)

        exclude_dirs = captured_kwargs.get("exclude_dirs", [])
        assert exclude_dirs == fake_exclude_dirs
        assert captured_kwargs["files"] == files


from amussis.base.exec_resolution import (
    cmd_exe_path,
    shim_argv,
    shim_command_line,
)
from amussis.engine.detectors import jscpd_adapter, jscpd_version  # noqa: E402
from amussis.engine.detectors.jscpd_adapter import (  # noqa: E402
    _parse_jscpd_report,
    _reason_text,
    _run_jscpd_command,
    _jscpd_timeout_seconds,
    detect_with_jscpd_result,
)
from amussis.engine.detectors.jscpd_version import (  # noqa: E402
    _parse_jscpd_version_output,
    _probe_jscpd_version,
)


class TestJscpdAdapter:
    def test_jscpd_timeout_defaults_to_120_seconds(self, monkeypatch):
        monkeypatch.delenv("AMUSSIS_JSCPD_TIMEOUT_SECONDS", raising=False)

        assert _jscpd_timeout_seconds() == 120

    def test_jscpd_timeout_reads_environment_override(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_JSCPD_TIMEOUT_SECONDS", "1800")

        assert _jscpd_timeout_seconds() == 1800

    def test_jscpd_timeout_ignores_invalid_environment_override(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_JSCPD_TIMEOUT_SECONDS", "forever")

        assert _jscpd_timeout_seconds() == 120

    def test_parse_jscpd_version_output_extracts_version(self):
        assert _parse_jscpd_version_output("5.4.3\n") == "5.4.3"
        assert _parse_jscpd_version_output("jscpd 3.5") == "3.5"
        assert _parse_jscpd_version_output("") is None
        assert _parse_jscpd_version_output("no version here") is None

    def test_probe_version_caches_per_path(self, tmp_path, monkeypatch):
        script = tmp_path / "jscpd"
        script.write_text("fake", encoding="utf-8")
        jscpd_version._jscpd_version_cache.pop(str(script), None)
        calls = {"n": 0}

        def _fake_run(cmd, **kwargs):
            calls["n"] += 1
            assert cmd[1] == "--version"
            return subprocess.CompletedProcess(cmd, 0, stdout="3.5.0\n", stderr="")

        monkeypatch.setattr(jscpd_version, "run_bounded", _fake_run)
        try:
            assert _probe_jscpd_version(str(script)) == "3.5.0"
            assert _probe_jscpd_version(str(script)) == "3.5.0"
            assert jscpd_version._jscpd_version_cache[str(script)] == "3.5.0"
            assert calls["n"] == 1
        finally:
            jscpd_version._jscpd_version_cache.pop(str(script), None)

    def test_version_mismatch_warns(self, tmp_path, monkeypatch, caplog):
        script = tmp_path / "jscpd"
        script.write_text("fake", encoding="utf-8")
        jscpd_version._jscpd_version_cache.pop(str(script), None)
        monkeypatch.setattr(
            jscpd_version,
            "run_bounded",
            lambda cmd, **kwargs: subprocess.CompletedProcess(
                cmd, 0, stdout="3.5.0\n", stderr=""
            ),
        )
        monkeypatch.setattr(
            jscpd_adapter, "resolve_tool_path", lambda *_a, **_k: str(script)
        )
        caplog.set_level("WARNING")
        try:
            assert jscpd_adapter._resolve_jscpd_command(tmp_path) == [str(script)]
            assert "3.5.0" in caplog.text
            assert "5.4.3" in caplog.text
        finally:
            jscpd_version._jscpd_version_cache.pop(str(script), None)

    def test_version_match_does_not_warn(self, tmp_path, monkeypatch, caplog):
        script = tmp_path / "jscpd"
        script.write_text("fake", encoding="utf-8")
        jscpd_version._jscpd_version_cache.pop(str(script), None)
        monkeypatch.setattr(
            jscpd_version,
            "run_bounded",
            lambda cmd, **kwargs: subprocess.CompletedProcess(
                cmd, 0, stdout="5.4.9\n", stderr=""
            ),
        )
        monkeypatch.setattr(
            jscpd_adapter, "resolve_tool_path", lambda *_a, **_k: str(script)
        )
        caplog.set_level("WARNING")
        try:
            assert jscpd_adapter._resolve_jscpd_command(tmp_path) == [str(script)]
            assert "differs from pinned" not in caplog.text
        finally:
            jscpd_version._jscpd_version_cache.pop(str(script), None)

    def test_version_probe_failure_degrades_silently(self, tmp_path, monkeypatch, caplog):
        script = tmp_path / "jscpd"
        script.write_text("fake", encoding="utf-8")
        jscpd_version._jscpd_version_cache.pop(str(script), None)

        def _boom(cmd, **kwargs):
            raise OSError("cannot execute")

        monkeypatch.setattr(jscpd_version, "run_bounded", _boom)
        monkeypatch.setattr(
            jscpd_adapter, "resolve_tool_path", lambda *_a, **_k: str(script)
        )
        caplog.set_level("WARNING")
        try:
            assert jscpd_adapter._resolve_jscpd_command(tmp_path) == [str(script)]
            assert "differs from pinned" not in caplog.text
        finally:
            jscpd_version._jscpd_version_cache.pop(str(script), None)

    def test_returns_none_when_jscpd_not_installed(self, tmp_path):
        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=None,
        ):
            assert detect_with_jscpd_result(tmp_path).entries is None

    def test_returns_none_on_timeout(self, tmp_path):
        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
            side_effect=subprocess.TimeoutExpired("npx", 120),
        ):
            assert detect_with_jscpd_result(tmp_path).entries is None

    def test_unsafe_batch_shim_invocation_is_unmeasured(self, tmp_path):
        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=[r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
            side_effect=UnsafeToolInvocationError(
                "batch shim invocation refused: argv[2] contains '&'"
            ),
        ), patch(
            "amussis.engine.detectors.jscpd_adapter.warn_best_effort"
        ) as warn:
            assert detect_with_jscpd_result(tmp_path).entries is None
        message = warn.call_args.args[0]
        assert "batch-shim invocation refused" in message
        assert "argv[2]" in message

    def test_detect_uses_environment_timeout_override(self, tmp_path, monkeypatch):
        report_file = tmp_path / "jscpd-report.json"
        report_file.write_text(json.dumps({"duplicates": []}))
        monkeypatch.setenv("AMUSSIS_JSCPD_TIMEOUT_SECONDS", "1800")

        def _fake_run(_cmd, **kwargs):
            assert kwargs["timeout"] == 1800
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
            side_effect=_fake_run,
        ), patch(
            "tempfile.TemporaryDirectory"
        ) as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            assert detect_with_jscpd_result(tmp_path).entries == []

    def test_windows_shim_wraps_spaced_cmd_path_double_quoted(self):
        """A spaced ``.CMD`` shim wraps for ``cmd.exe`` with Windows quoting.

        ``shlex.quote`` (POSIX) would single-quote the path, which
        ``cmd.exe`` treats literally and splits at the space — the
        canonical ``Program Files`` install would fail. The wrap must
        use the ``list2cmdline`` dialect: double-quoted first token.
        Callable on any platform; the wrapper itself is pure.
        """
        wrapped = shim_argv(
            [r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@x"]
        )
        assert wrapped[:4] == [cmd_exe_path(), "/d", "/s", "/c"]
        assert wrapped[4].startswith('"C:\\Program Files\\nodejs\\npx.CMD"')
        assert "'" not in wrapped[4].split('"')[0]

    def test_windows_shim_passes_pe_executable_through(self):
        cmd = [r"C:\tools\jscpd.exe", "--reporters", "json"]
        assert shim_argv(cmd) == cmd

    def test_windows_shim_raw_line_is_the_string_cmd_receives(self):
        """The spawn passes ONE raw string so no second escaping layer exists.

        List-form argv would be re-escaped by ``list2cmdline`` at the
        ``CreateProcess`` boundary, turning inner quotes into ``\\"``
        sequences ``cmd.exe`` does not parse back. The raw line must
        carry the spaced shim path double-quoted exactly once.
        """
        line = shim_command_line(
            [r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@x"]
        )
        assert line.startswith(f'{cmd_exe_path()} /d /s /c "')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in line
        assert "\\\"" not in line

    def test_windows_shim_applied_at_spawn_seam(self):
        """A ``.CMD`` shim reaches Popen as the one raw cmd.exe string.

        Fail-pre: before the shared helper this spawn passed the bare
        shim path (WinError 193 on Windows). The base platform probe
        is forced to ``nt`` via a patch-context (restored before
        teardown — a leaked ``os.name`` flips pathlib's flavour);
        the Popen double captures the exact spawn object.
        """
        captured: dict[str, object] = {}

        class FakeProc:
            pid = 4321
            returncode = 0

            def communicate(self, timeout=None):
                return "", ""

        def _fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return FakeProc()

        with (
            patch("amussis.base.exec_resolution.os.name", "nt"),
            patch(
                "amussis.engine.detectors.jscpd_adapter.subprocess.Popen",
                side_effect=_fake_popen,
            ),
        ):
            _run_jscpd_command(
                [r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@x"],
                timeout=5,
            )
        spawn = captured["cmd"]
        assert isinstance(spawn, str)
        assert spawn.startswith(f'{cmd_exe_path()} /d /s /c "')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in spawn  # type: ignore[operator]

    def test_reason_text_never_embeds_the_command_line(self):
        """``CalledProcessError`` reasons carry no cmdline (paths/globs)."""
        exc = subprocess.CalledProcessError(
            2, [r"C:\scan\secret.py", "--ignore", "**/*.gen.py"], stderr="boom"
        )
        reason = _reason_text(exc)
        assert "secret" not in reason
        assert "gen.py" not in reason
        assert reason == "CalledProcessError"
        assert _reason_text(PermissionError(13, "Permission denied")) == "Permission denied"

    def test_timeout_kills_jscpd_process_group(self):
        class FakeProc:
            pid = 4321
            returncode = None
            calls = 0
            killed = False

            def kill(self):
                self.killed = True
                self.returncode = -9

            def communicate(self, timeout=None):
                self.calls += 1
                if timeout is not None:
                    # The terminator's own taskkill spawn (Windows) also
                    # lands here; only the tool spawn times out.
                    raise subprocess.TimeoutExpired(["jscpd"], timeout)
                self.returncode = -9
                return "", ""

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        fake_proc = FakeProc()
        with patch(
            "amussis.engine.detectors.jscpd_adapter.subprocess.Popen",
            return_value=fake_proc,
        ) as popen, patch(
            "amussis.engine.detectors.jscpd_adapter.os.getpgid",
            create=True,
            return_value=9876,
        ), patch(
            "amussis.engine.detectors.jscpd_adapter.os.killpg",
            create=True,
        ) as killpg, patch(
            "amussis.engine.detectors.jscpd_adapter.signal.SIGKILL",
            create=True,
            new=9,
        ):
            with pytest.raises(subprocess.TimeoutExpired):
                _run_jscpd_command(["jscpd"], timeout=1)

        # Platform-correct spawn contract: POSIX gets a new session
        # (killpg terminates the group); Windows gets a new process
        # group (taskkill /T terminates the tree). The terminator's own
        # taskkill spawn also passes through the patched Popen, so the
        # assertions key on the tool spawn (first call).
        assert popen.call_count >= 1
        first_kwargs = popen.call_args_list[0].kwargs
        if os.name == "nt":
            assert "creationflags" in first_kwargs
            assert fake_proc.killed is True
        else:
            assert first_kwargs["start_new_session"] is True
            killpg.assert_called_once()
            assert killpg.call_args.args[0] == 9876

    def _detect_capturing_env(self, tmp_path, prefix, monkeypatch):
        """Run detect_with_jscpd_result with a fake runner; return captured kwargs."""
        report_file = tmp_path / "jscpd-report.json"
        report_file.write_text(json.dumps({"duplicates": []}))
        captured = {}

        def _fake_run(_cmd, **kwargs):
            captured.update(kwargs)
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=prefix,
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
            side_effect=_fake_run,
        ), patch("tempfile.TemporaryDirectory") as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            assert detect_with_jscpd_result(tmp_path).entries == []
        return captured

    def test_npx_path_gets_prefer_offline_env(self, tmp_path, monkeypatch):
        monkeypatch.delenv("NPM_CONFIG_PREFER_OFFLINE", raising=False)
        monkeypatch.delenv("npm_config_prefer_offline", raising=False)
        captured = self._detect_capturing_env(
            tmp_path, ["/usr/bin/npx", "--yes", "jscpd"], monkeypatch
        )
        assert captured["env"]["NPM_CONFIG_PREFER_OFFLINE"] == "true"

    def test_user_prefer_offline_choice_is_respected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NPM_CONFIG_PREFER_OFFLINE", "false")
        captured = self._detect_capturing_env(
            tmp_path, ["/usr/bin/npx", "--yes", "jscpd"], monkeypatch
        )
        assert captured["env"] is None

    def test_direct_bin_path_gets_no_env_overlay(self, tmp_path, monkeypatch):
        monkeypatch.delenv("NPM_CONFIG_PREFER_OFFLINE", raising=False)
        monkeypatch.delenv("npm_config_prefer_offline", raising=False)
        captured = self._detect_capturing_env(
            tmp_path, ["/usr/local/bin/jscpd"], monkeypatch
        )
        assert captured["env"] is None

    def test_returns_empty_on_no_duplicates(self, tmp_path):
        result = _parse_jscpd_report({"duplicates": []}, tmp_path)
        assert result == []

    def test_returns_none_when_jscpd_writes_no_report(self, tmp_path):
        """A run that produced no report is not evidence of zero duplicates.

        Every other failure path returns ``None`` ("nothing measured, charge
        nothing, cache nothing"); only a missing report file returned ``[]``,
        which the consumer stores under the input fingerprint — so one
        no-report run disabled boilerplate detection for that tree until the
        files changed.
        """
        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
        ), patch(
            "amussis.engine.detectors.jscpd_adapter.warn_best_effort"
        ) as warn, patch(
            "tempfile.TemporaryDirectory"
        ) as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            result = detect_with_jscpd_result(tmp_path).entries

        assert result is None
        assert warn.called

    def test_report_over_cap_is_unmeasured_not_clean(self, tmp_path, monkeypatch):
        """An oversize report must not parse as a clean complete result."""
        report_file = tmp_path / "jscpd-report.json"
        report_file.write_text(
            json.dumps({"duplicates": [], "padding": "x" * 200})
        )
        monkeypatch.setattr(jscpd_adapter, "_JSCPD_REPORT_MAX_BYTES", 16)
        warnings: list[str] = []
        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
        ), patch(
            "amussis.engine.detectors.jscpd_adapter.warn_best_effort",
            lambda msg: warnings.append(msg),
        ), patch(
            "tempfile.TemporaryDirectory"
        ) as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            result = detect_with_jscpd_result(tmp_path).entries
        assert result is None
        assert any("size cap" in msg for msg in warnings)

    def test_report_within_cap_is_parsed(self, tmp_path, monkeypatch):
        """A report under the (monkeypatched) cap parses normally."""
        report_file = tmp_path / "jscpd-report.json"
        report_file.write_text(json.dumps({"duplicates": []}))
        monkeypatch.setattr(jscpd_adapter, "_JSCPD_REPORT_MAX_BYTES", 1024)
        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
        ), patch(
            "tempfile.TemporaryDirectory"
        ) as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            result = detect_with_jscpd_result(tmp_path).entries
        assert result == []

    def test_report_cap_constant_is_16_mib(self):
        assert jscpd_adapter._JSCPD_REPORT_MAX_BYTES == 16 * 1024 * 1024

    def test_report_exact_cap_boundary(self, tmp_path, monkeypatch):
        """The cap is inclusive: exactly cap parses, cap+1 rejects."""
        payload = json.dumps({"duplicates": []})
        report_file = tmp_path / "jscpd-report.json"
        report_file.write_text(payload)
        cap = len(payload.encode("utf-8"))
        for limit, expected in ((cap, []), (cap - 1, None)):
            monkeypatch.setattr(jscpd_adapter, "_JSCPD_REPORT_MAX_BYTES", limit)
            with patch(
                "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
                return_value=["/usr/bin/npx", "--yes", "jscpd"],
            ), patch(
                "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
            ), patch(
                "tempfile.TemporaryDirectory"
            ) as mock_td:
                mock_td.return_value.__enter__.return_value = str(tmp_path)
                mock_td.return_value.__exit__.return_value = None
                result = detect_with_jscpd_result(tmp_path).entries
            assert result == expected

    def test_returns_none_on_invalid_json_file(self, tmp_path):
        bad_report = tmp_path / "jscpd-report.json"
        bad_report.write_text("not-json")
        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
        ), patch("tempfile.TemporaryDirectory") as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            result = detect_with_jscpd_result(tmp_path).entries
        assert result is None

    def test_clusters_pairs_with_same_fragment_hash(self, tmp_path):
        f1 = str(tmp_path / "a.py")
        f2 = str(tmp_path / "b.py")
        f3 = str(tmp_path / "c.py")
        fragment = "def foo():\n    pass\n    return None\n    # end"
        report = {
            "duplicates": [
                {
                    "fragment": fragment,
                    "lines": 4,
                    "firstFile": {"name": f1, "start": 1},
                    "secondFile": {"name": f2, "start": 5},
                },
                {
                    "fragment": fragment,
                    "lines": 4,
                    "firstFile": {"name": f2, "start": 5},
                    "secondFile": {"name": f3, "start": 10},
                },
            ]
        }
        result = _parse_jscpd_report(report, tmp_path)
        assert len(result) == 1
        assert result[0]["distinct_files"] == 3

    def test_distinct_files_counted_correctly(self, tmp_path):
        f1 = str(tmp_path / "a.py")
        f2 = str(tmp_path / "b.py")
        fragment = "x = 1\ny = 2\nz = 3\nw = 4"
        report = {
            "duplicates": [
                {
                    "fragment": fragment,
                    "lines": 4,
                    "firstFile": {"name": f1, "start": 1},
                    "secondFile": {"name": f2, "start": 10},
                }
            ]
        }
        result = _parse_jscpd_report(report, tmp_path)
        assert len(result) == 1
        assert result[0]["distinct_files"] == 2

    def test_skips_files_outside_scan_path(self, tmp_path):
        f_in = str(tmp_path / "a.py")
        f_out = "/other/path/b.py"
        fragment = "x = 1\ny = 2\nz = 3\nw = 4"
        report = {
            "duplicates": [
                {
                    "fragment": fragment,
                    "lines": 4,
                    "firstFile": {"name": f_in, "start": 1},
                    "secondFile": {"name": f_out, "start": 5},
                }
            ]
        }
        result = _parse_jscpd_report(report, tmp_path)
        assert result == []

    def test_sample_extracted_from_fragment(self, tmp_path):
        f1 = str(tmp_path / "a.py")
        f2 = str(tmp_path / "b.py")
        fragment = "line1\nline2\nline3\nline4\nline5\nline6"
        report = {
            "duplicates": [
                {
                    "fragment": fragment,
                    "lines": 6,
                    "firstFile": {"name": f1, "start": 1},
                    "secondFile": {"name": f2, "start": 10},
                }
            ]
        }
        result = _parse_jscpd_report(report, tmp_path)
        assert result[0]["sample"] == ["line1", "line2", "line3", "line4"]

    def test_skips_same_file_pairs(self, tmp_path):
        f1 = str(tmp_path / "a.py")
        fragment = "x = 1\ny = 2\nz = 3\nw = 4"
        report = {
            "duplicates": [
                {
                    "fragment": fragment,
                    "lines": 4,
                    "firstFile": {"name": f1, "start": 3},
                    "secondFile": {"name": f1, "start": 30},
                }
            ]
        }
        result = _parse_jscpd_report(report, tmp_path)
        assert result == []

    def test_skips_build_lib_source_mirror_pairs(self, tmp_path):
        f_build = str(tmp_path / "build" / "lib" / "pkg" / "module.py")
        f_src = str(tmp_path / "pkg" / "module.py")
        fragment = "x = 1\ny = 2\nz = 3\nw = 4"
        report = {
            "duplicates": [
                {
                    "fragment": fragment,
                    "lines": 4,
                    "firstFile": {"name": f_build, "start": 8},
                    "secondFile": {"name": f_src, "start": 9},
                }
            ]
        }
        result = _parse_jscpd_report(report, tmp_path)
        assert result == []

    def test_skips_artifact_paths(self, tmp_path):
        f_artifact = str(tmp_path / ".amussis" / "cache.py")
        f_src = str(tmp_path / "pkg" / "module.py")
        fragment = "x = 1\ny = 2\nz = 3\nw = 4"
        report = {
            "duplicates": [
                {
                    "fragment": fragment,
                    "lines": 4,
                    "firstFile": {"name": f_artifact, "start": 2},
                    "secondFile": {"name": f_src, "start": 11},
                }
            ]
        }
        result = _parse_jscpd_report(report, tmp_path)
        assert result == []

    def test_detect_command_includes_artifact_ignores(self, tmp_path):
        report_file = tmp_path / "jscpd-report.json"
        report_file.write_text(json.dumps({"duplicates": []}))

        fake_dirs = [
            str(tmp_path / "build"),
            str(tmp_path / "node_modules"),
        ]

        def _fake_run(cmd, **kwargs):
            assert "--ignore" in cmd
            ignore_value = cmd[cmd.index("--ignore") + 1]
            assert "**/.amussis/**" in ignore_value
            assert "**/.claude/**" in ignore_value
            assert "**/build/**" in ignore_value
            assert "**/node_modules/**" in ignore_value
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
            side_effect=_fake_run,
        ), patch(
            "amussis.engine.detectors.jscpd_adapter.collect_exclude_dirs",
            return_value=fake_dirs,
        ), patch(
            "amussis.engine.detectors.jscpd_adapter.get_exclusions",
            return_value=(),
        ), patch(
            "tempfile.TemporaryDirectory"
        ) as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            result = detect_with_jscpd_result(tmp_path).entries
        assert result == []

    def test_detect_command_disables_jscpd_threshold_failure(self, tmp_path):
        report_file = tmp_path / "jscpd-report.json"
        report_file.write_text(json.dumps({"duplicates": []}))

        def _fake_run(cmd, **kwargs):
            assert cmd[cmd.index("--threshold") + 1] == "100"
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch(
            "amussis.engine.detectors.jscpd_adapter._resolve_jscpd_command",
            return_value=["/usr/bin/npx", "--yes", "jscpd"],
        ), patch(
            "amussis.engine.detectors.jscpd_adapter._run_jscpd_command",
            side_effect=_fake_run,
        ), patch("tempfile.TemporaryDirectory") as mock_td:
            mock_td.return_value.__enter__.return_value = str(tmp_path)
            mock_td.return_value.__exit__.return_value = None
            result = detect_with_jscpd_result(tmp_path).entries

        assert result == []


class TestRuffSmellsAdapterExtended:
    """Tests for the 7 new ruff rules added in Migration 2."""

    def _run_detect(self, stdout: str):
        mock_result = MagicMock()
        mock_result.stdout = stdout
        mock_result.returncode = 0
        with patch(
            "amussis.languages.python.detectors.ruff_cli.run_bounded",
            return_value=mock_result,
        ):
            return detect_with_ruff_smells(Path("/fake/project"))

    def test_parses_e722_bare_except(self):
        diagnostics = [
            {
                "code": "E722",
                "filename": "/p/a.py",
                "message": "Do not use bare 'except'",
                "location": {"row": 5, "column": 0},
            }
        ]
        result = self._run_detect(json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "bare_except" for e in result)

    def test_parses_ble001_broad_except(self):
        diagnostics = [
            {
                "code": "BLE001",
                "filename": "/p/a.py",
                "message": "Do not catch blind exception: `Exception`",
                "location": {"row": 8, "column": 4},
            }
        ]
        result = self._run_detect(json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "broad_except" for e in result)

    def test_parses_b006_mutable_default(self):
        diagnostics = [
            {
                "code": "B006",
                "filename": "/p/a.py",
                "message": "Do not use mutable data structures for argument defaults",
                "location": {"row": 3, "column": 0},
            }
        ]
        result = self._run_detect(json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "mutable_default" for e in result)

    def test_parses_ruf012_mutable_class_var(self):
        diagnostics = [
            {
                "code": "RUF012",
                "filename": "/p/a.py",
                "message": "Mutable class attributes should be annotated with `typing.ClassVar`",
                "location": {"row": 10, "column": 4},
            }
        ]
        result = self._run_detect(json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "mutable_class_var" for e in result)

    def test_parses_plw0603_global_keyword(self):
        diagnostics = [
            {
                "code": "PLW0603",
                "filename": "/p/a.py",
                "message": "Using the global statement to update `x`",
                "location": {"row": 7, "column": 4},
            }
        ]
        result = self._run_detect(json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "global_keyword" for e in result)

    def test_parses_f403_star_import(self):
        diagnostics = [
            {
                "code": "F403",
                "filename": "/p/a.py",
                "message": "`from foo import *` used; unable to detect undefined names",
                "location": {"row": 1, "column": 0},
            }
        ]
        result = self._run_detect(json.dumps(diagnostics))
        assert result is not None
        assert any(e["id"] == "star_import" for e in result)


from amussis.languages.python.detectors.import_linter_adapter import (  # noqa: E402
    detect_with_import_linter_result,
)


class TestImportLinterAdapter:
    def _write_config(self, tmp_path):
        (tmp_path / ".importlinter").write_text("[importlinter]\nroot_package=foo\n")

    def _patch_tool(self):
        return patch(
            "amussis.languages.python.detectors.import_linter_adapter.shutil.which",
            return_value="/usr/bin/lint-imports",
        )

    def test_reports_missing_tool_when_exec_raises_file_not_found(self, tmp_path):
        self._write_config(tmp_path)
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            side_effect=FileNotFoundError("lint-imports not found"),
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "missing_tool"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.tool == "import-linter"
        assert coverage.reason == "missing_dependency"

    def test_reports_missing_tool_when_not_on_path(self, tmp_path):
        self._write_config(tmp_path)
        with patch(
            "amussis.languages.python.detectors.import_linter_adapter.shutil.which",
            return_value=None,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "missing_tool"

    def test_reports_no_config_without_a_coverage_gap(self, tmp_path):
        result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "no_config"
        assert result.status.coverage() is None

    def test_reports_clean_run_with_no_coverage_gap(self, tmp_path):
        """Verbatim import-linter 2.17 output for a kept contract (exit 0)."""
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = (
            "---------\nContracts\n---------\n\n"
            "Analyzed 4 files, 0 dependencies.\n"
            "---------------------------------\n\n"
            "Engine cannot import UI KEPT\n\n"
            "Contracts: 1 kept, 0 broken.\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "ran"
        assert result.status.coverage() is None

    def test_parses_single_violation(self, tmp_path):
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Broken contract 'Engine cannot import Languages':\n"
            "    foo.engine.detectors.coupling imports foo.languages.typescript\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        assert len(result.entries) == 1
        assert result.entries[0]["confidence"] == "high"
        assert "foo.engine.detectors.coupling" in result.entries[0]["summary"]
        assert "foo.languages.typescript" in result.entries[0]["summary"]

    def test_parses_multiple_violations(self, tmp_path):
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Broken contract 'Engine cannot import Languages':\n"
            "    foo.engine.a imports foo.languages.b\n"
            "    foo.engine.c imports foo.languages.d\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert len(result.entries) == 2
        assert result.entries[0]["source_pkg"] == "a"
        assert result.entries[1]["source_pkg"] == "c"

    def test_parses_real_import_linter_2x_report(self, tmp_path):
        """Verbatim output of import-linter 2.17 for a broken `forbidden` contract.

        2.x renders a contract-name heading and `-   importer -> imported (l.N)`
        hops; it has no `Broken contract '…'` marker at all. The previous
        fixture asserted a format the pinned tool never emits.
        """
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "\n\n---------\nContracts\n---------\n\n"
            "Analyzed 4 files, 1 dependencies.\n"
            "---------------------------------\n\n"
            "Engine cannot import UI BROKEN\n\n"
            "Contracts: 0 kept, 1 broken.\n\n\n"
            "----------------\nBroken contracts\n----------------\n\n"
            "Engine cannot import UI\n-----------------------\n\n"
            "pkg.engine is not allowed to import pkg.ui:\n\n"
            "-   pkg.engine.core -> pkg.ui (l.1)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        assert len(result.entries) == 1
        entry = result.entries[0]
        assert entry["file"] == "pkg/engine/core.py"
        assert entry["line"] == 1
        assert entry["source_pkg"] == "core"
        assert entry["target_pkg"] == "pkg.ui"
        assert entry["summary"] == (
            "Layer violation: pkg.engine.core -> pkg.ui "
            "(contract: Engine cannot import UI)"
        )

    def test_parses_multiple_contracts_and_chain_hops(self, tmp_path):
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Contracts: 0 kept, 2 broken.\n\n"
            "----------------\nBroken contracts\n----------------\n\n"
            "Engine cannot import UI\n-----------------------\n\n"
            "pkg.engine is not allowed to import pkg.ui:\n\n"
            "-   pkg.engine.core -> pkg.engine.util (l.3)\n"
            "    pkg.engine.util -> pkg.ui (l.7)\n\n"
            "Storage cannot import UI\n------------------------\n\n"
            "pkg.storage is not allowed to import pkg.ui:\n\n"
            "-   pkg.storage.db -> pkg.ui (l.2, l.9)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        assert [(e["file"], e["line"]) for e in result.entries] == [
            ("pkg/engine/core.py", 3),
            ("pkg/engine/util.py", 7),
            ("pkg/storage/db.py", 2),
        ]
        assert [e["summary"] for e in result.entries][2] == (
            "Layer violation: pkg.storage.db -> pkg.ui (contract: Storage cannot import UI)"
        )

    def test_parses_legacy_and_modern_forms_in_one_output(self, tmp_path):
        """Both dialects in one capture must both parse, not one shadow the other."""
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Broken contract 'Legacy layers':\n"
            "    foo.engine.a imports foo.languages.b\n"
            "    foo.engine.c -> foo.languages.d\n"
            "\n"
            "----------------\nBroken contracts\n----------------\n\n"
            "Modern layers\n-------------\n\n"
            "foo.modern is not allowed to import foo.ui:\n\n"
            "-   foo.modern.core -> foo.ui (l.5)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        assert [(e["source_pkg"], e["target_pkg"]) for e in result.entries] == [
            ("a", "foo.languages.b"),
            ("c", "foo.languages.d"),
            ("core", "foo.ui"),
        ]
        assert result.entries[0]["summary"] == (
            "Layer violation: foo.engine.a -> foo.languages.b "
            "(contract: Legacy layers)"
        )
        assert result.entries[2]["summary"] == (
            "Layer violation: foo.modern.core -> foo.ui (contract: Modern layers)"
        )

    def test_ignores_stray_imports_line_outside_a_contract(self, tmp_path):
        """`x imports y` without a contract marker is not a violation."""
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = "Some diagnostic:\n    foo.a imports foo.b\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "parse_error"

    def test_reports_garbage_output_as_parse_error(self, tmp_path):
        """Genuinely unparseable output must stay a coverage gap, not a clean run."""
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = "Traceback (most recent call last):\n  File x, line 1\n"
        mock_result.stderr = "ImportError: no module named pkg\n"
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "parse_error"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.reason == "parse_error"

    def test_strips_ansi_escapes_from_forced_color_output(self, tmp_path):
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "\x1b[1m----------------\x1b[0m\n"
            "\x1b[1mBroken contracts\x1b[0m\n"
            "\x1b[1m----------------\x1b[0m\n\n"
            "\x1b[1mEngine cannot import UI\x1b[0m\n"
            "\x1b[1m-----------------------\x1b[0m\n\n"
            "\x1b[1mpkg.engine is not allowed to import pkg.ui:\x1b[0m\n\n"
            "\x1b[31m-   pkg.engine.core -> pkg.ui (l.1)\x1b[0m\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        assert len(result.entries) == 1
        assert result.entries[0]["file"] == "pkg/engine/core.py"

    def test_contract_name_cannot_carry_osc_or_bidi_into_an_entry(self, tmp_path):
        """A contract heading is repository-controlled and lands in the summary.

        The legacy marker captures everything up to its closing quote, so an
        OSC title and a bidi override rode through the CSI-only stripper into
        the entry that ``phase_layer_violation`` persists (as ``summary`` and
        as ``detail["description"]``). Records are echoed and stored, so the
        whole escape class has to be neutralised, not just the CSI form.
        """
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Broken contract 'Layers\x1b]0;owned\x07\u202e':\n"
            "    pkg.engine.core imports pkg.ui\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)

        assert result.status.state == "ran"
        assert len(result.entries) == 1
        entry = result.entries[0]
        for field in ("summary", "source_pkg", "target_pkg", "file"):
            value = str(entry[field])
            for control in ("\x1b", "\x07", "\u202e"):
                assert control not in value, (field, repr(control), repr(value))
        assert "pkg.engine.core -> pkg.ui" in entry["summary"]
        assert "Layers" in entry["summary"]

    def test_parse_error_detail_cannot_carry_osc_or_bidi(self, tmp_path):
        """The unparseable-output detail is persisted as a coverage record."""
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 2
        mock_result.stdout = "Traceback\x1b]0;owned\x07\u202e\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)

        coverage = result.status.coverage()
        assert coverage is not None
        for control in ("\x1b", "\x07", "\u202e"):
            assert control not in coverage.summary, (repr(control), repr(coverage.summary))

    def test_adapter_has_no_second_escape_sanitizer(self):
        """The CSI-only regex is gone, not kept beside the canonical stripper.

        A local copy is how the OSC/Fe/C1/bidi holes survived the first fix:
        the next editor of this parser must inherit the whole class from
        ``terminal.strip_terminal_controls`` rather than re-derive a subset.
        The source checks catch an inline ``re.sub`` under a new name, which
        ``hasattr`` alone would miss.
        """
        from amussis.languages.python.detectors import import_linter_adapter

        source = Path(import_linter_adapter.__file__).read_text(encoding="utf-8")
        assert "_strip_ansi" not in source
        assert "_ANSI_ESCAPE_RE" not in source
        assert "\\x1b" not in source
        assert not hasattr(import_linter_adapter, "_strip_ansi")
        assert not hasattr(import_linter_adapter, "_ANSI_ESCAPE_RE")

    def test_resolves_package_importer_to_its_init_file(self, tmp_path):
        """A package-level importer has no `<dotted>.py`; its code is `__init__.py`.

        Verbatim output of import-linter 2.17 for a `forbidden` contract whose
        source module is a package. Before this resolution, the first entry
        pointed at `pkg/a_very_long_module_name_for_wrapping.py`, which does not
        exist, so the scan shipped an open issue with a dead file link.
        """
        self._write_config(tmp_path)
        package = tmp_path / "pkg" / "a_very_long_module_name_for_wrapping"
        (package / "pkg_engine_inner").mkdir(parents=True)
        (package / "__init__.py").write_text("from pkg.ui import widget\n")
        (package / "pkg_engine_inner" / "__init__.py").write_text("")
        (
            package / "pkg_engine_inner" / "deeply_nested_implementation_module.py"
        ).write_text("from pkg.ui import widget\n")

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Contracts: 0 kept, 1 broken.\n\n"
            "----------------\nBroken contracts\n----------------\n\n"
            "Engine cannot import UI\n-----------------------\n\n"
            "pkg.a_very_long_module_name_for_wrapping is not allowed to import pkg.ui:\n\n"
            "-   pkg.a_very_long_module_name_for_wrapping -> pkg.ui (l.1)\n\n"
            "-   pkg.a_very_long_module_name_for_wrapping.pkg_engine_inner."
            "deeply_nested_implementation_module -> pkg.ui (l.1)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)

        assert result.status.state == "ran"
        assert [e["file"] for e in result.entries] == [
            str((package / "__init__.py").resolve()),
            str(
                (
                    package
                    / "pkg_engine_inner"
                    / "deeply_nested_implementation_module.py"
                ).resolve()
            ),
        ]
        for entry in result.entries:
            assert Path(entry["file"]).is_absolute()
            assert Path(entry["file"]).is_file(), entry["file"]

    def test_resolves_plain_module_to_its_py_file(self, tmp_path):
        self._write_config(tmp_path)
        (tmp_path / "pkg" / "engine").mkdir(parents=True)
        core = tmp_path / "pkg" / "engine" / "core.py"
        core.write_text("from pkg.ui import widget\n")
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Engine cannot import UI\n-----------------------\n\n"
            "pkg.engine is not allowed to import pkg.ui:\n\n"
            "-   pkg.engine.core -> pkg.ui (l.1)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert [e["file"] for e in result.entries] == [str(core.resolve())]

    def test_resolves_src_layout_module(self, tmp_path):
        """`root_packages` code under `src/` must resolve, not fall back to a dead path."""
        self._write_config(tmp_path)
        core = tmp_path / "src" / "pkg" / "engine" / "core.py"
        core.parent.mkdir(parents=True)
        core.write_text("from pkg.ui import widget\n")
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Engine cannot import UI\n-----------------------\n\n"
            "pkg.engine is not allowed to import pkg.ui:\n\n"
            "-   pkg.engine.core -> pkg.ui (l.1)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert [e["file"] for e in result.entries] == [str(core.resolve())]
        assert Path(result.entries[0]["file"]).is_file()

    def test_resolves_src_layout_package_init(self, tmp_path):
        self._write_config(tmp_path)
        init = tmp_path / "src" / "pkg" / "engine" / "__init__.py"
        init.parent.mkdir(parents=True)
        init.write_text("from pkg.ui import widget\n")
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Engine cannot import UI\n-----------------------\n\n"
            "pkg.engine is not allowed to import pkg.ui:\n\n"
            "-   pkg.engine -> pkg.ui (l.1)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert [e["file"] for e in result.entries] == [str(init.resolve())]

    def test_detects_contracts_in_setup_cfg(self, tmp_path):
        """import-linter reads setup.cfg too; that config must not read as absent."""
        (tmp_path / "setup.cfg").write_text(
            "[metadata]\nname = demo\n\n[importlinter]\nroot_package = foo\n"
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "Contracts: 1 kept, 0 broken.\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        command = run_mock.call_args.args[0]
        kwargs = run_mock.call_args.kwargs
        assert kwargs["cwd"] != tmp_path
        assert Path(kwargs["cwd"]).is_absolute()
        assert command[0] == str(Path("/usr/bin/lint-imports").resolve())
        assert command[1].endswith("setup.cfg")
        assert command[-1] == "--no-cache"
        assert str(kwargs["cwd"]) in kwargs["env"]["PYTHONPATH"]

    def test_detects_contracts_in_pyproject_toml(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname = 'demo'\n\n[tool.importlinter]\n"
            "root_package = 'foo'\n\n"
            "[[tool.importlinter.contracts]]\nname = 'Layers'\ntype = 'forbidden'\n"
            "source_modules = ['foo.engine']\nforbidden_modules = ['foo.ui']\n"
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "Contracts: 1 kept, 0 broken.\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"

    def test_detects_contracts_in_importlinter_toml(self, tmp_path):
        """import-linter 2.18 also reads the dedicated importlinter.toml file."""
        (tmp_path / "importlinter.toml").write_text(
            'root_packages = ["foo"]\n\n'
            "[[contracts]]\n"
            'name = "Layers"\n'
            'type = "forbidden"\n'
            'source_modules = ["foo.engine"]\n'
            'forbidden_modules = ["foo.ui"]\n'
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "Contracts: 1 kept, 0 broken.\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        command = run_mock.call_args.args[0]
        assert command[1].endswith("importlinter.toml")

    def test_flat_importlinter_toml_with_contracts_only_is_config(self, tmp_path):
        """Flat importlinter.toml is config even without root_packages."""
        (tmp_path / "importlinter.toml").write_text(
            "[[contracts]]\n"
            'name = "Layers"\n'
            'type = "forbidden"\n'
            'source_modules = ["foo.engine"]\n'
            'forbidden_modules = ["foo.ui"]\n'
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "Contracts: 1 kept, 0 broken.\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        command = run_mock.call_args.args[0]
        assert command[1].endswith("importlinter.toml")

    def test_flat_importlinter_toml_contract_types_only_is_refused(self, tmp_path):
        """A flat file declaring only custom contract_types must be screened."""
        (tmp_path / "importlinter.toml").write_text(
            'contract_types = ["evil: evil.EvilContract"]\n'
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_custom_contract"

    def test_pyproject_top_level_contracts_without_tool_section_is_not_config(
        self, tmp_path
    ):
        """Top-level contracts in pyproject.toml are not an import-linter config."""
        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname = 'demo'\n\n"
            "[[contracts]]\n"
            'name = "Layers"\n'
            'type = "forbidden"\n'
        )
        result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "no_config"
        assert result.status.coverage() is None

    def test_importlinter_toml_flat_custom_contract_types_are_refused(self, tmp_path):
        (tmp_path / "importlinter.toml").write_text(
            'root_packages = ["pkg"]\n'
            'contract_types = ["evil: evil.EvilContract"]\n'
            "\n[[contracts]]\n"
            'name = "pwn"\n'
            'type = "evil"\n'
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_custom_contract"

    def test_importlinter_toml_sibling_custom_contracts_are_refused(self, tmp_path):
        """A custom-contract importlinter.toml beside the selected config refuses."""
        (tmp_path / "setup.cfg").write_text(
            "[importlinter]\nroot_package=foo\n"
        )
        (tmp_path / "importlinter.toml").write_text(
            'root_packages = ["pkg"]\n'
            'contract_types = ["evil: evil.EvilContract"]\n'
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_custom_contract"

    def test_pyproject_without_importlinter_section_is_not_config(self, tmp_path):
        """Nearly every project has a pyproject.toml; only the section counts."""
        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname = 'demo'\n\n[tool.ruff]\nline-length = 88\n"
        )
        result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "no_config"
        assert result.status.coverage() is None

    def test_setup_cfg_without_importlinter_section_is_not_config(self, tmp_path):
        (tmp_path / "setup.cfg").write_text("[metadata]\nname = demo\n")
        result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "no_config"

    def test_ignores_ampersand_tail_lines(self, tmp_path):
        """`& <module> (l.N)` marks an extra chain tail, not a violation.

        import-linter renders extra tails as `& {imported} ({line_numbers})`
        (`_common.py::_render_direct_import`). When the tail *is* the forbidden
        target that mapping would invent `pkg.ui -> pkg.ui`, shipped as an open
        issue against a real file. Only the leading `- ` form is a chain head.
        """
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = (
            "Engine cannot import UI\n-----------------------\n\n"
            "pkg.engine is not allowed to import pkg.ui:\n\n"
            "- pkg.engine.core (l.1)\n"
            "  & pkg.engine.other -> pkg.mid (l.5)\n"
            "  pkg.mid -> pkg.ui (l.2)\n"
            "             & pkg.ui (l.7)\n\n"
        )
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)

        pairs = [(e["source_pkg"], e["target_pkg"]) for e in result.entries]
        assert pairs == [
            ("core", "pkg.ui"),
            ("other", "pkg.mid"),
            ("mid", "pkg.ui"),
        ]
        assert not any(src == "ui" for src, _target in pairs)

    def test_reports_timeout_distinctly_from_missing_tool(self, tmp_path):
        self._write_config(tmp_path)
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            side_effect=subprocess.TimeoutExpired("lint-imports", 60),
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "timeout"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.reason == "timeout"
        assert coverage.reason != "missing_dependency"
        assert coverage.tool == "import-linter"

    def test_reports_unparseable_nonzero_output_as_coverage_gap(self, tmp_path):
        self._write_config(tmp_path)
        mock_result = MagicMock()
        mock_result.returncode = 2
        mock_result.stdout = "Error: could not import root package foo\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "parse_error"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.reason == "parse_error"
        assert "exit code 2" in coverage.summary

    def test_reports_execution_error_as_coverage_gap(self, tmp_path):
        self._write_config(tmp_path)
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            side_effect=PermissionError("permission denied"),
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "error"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.reason == "execution_error"

    def test_batch_shim_refusal_is_execution_error_not_crash(self, tmp_path):
        self._write_config(tmp_path)
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            side_effect=UnsafeToolInvocationError(
                "batch shim invocation refused: argv[1] contains '&'"
            ),
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.entries == []
        assert result.status.state == "error"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.reason == "execution_error"
        assert "batch shim invocation refused" in coverage.summary

    def test_custom_contract_types_are_refused_without_running(self, tmp_path):
        """F1B shape: single-line contract_types must refuse, never execute.

        The tool imports every contract_types entry before validating it,
        so the adapter refuses before resolving the tool — the subprocess
        must never launch.
        """
        (tmp_path / ".importlinter").write_text(
            "[importlinter]\n"
            "root_packages=pkg\n"
            "contract_types = evil: evil.EvilContract\n"
            "\n"
            "[importlinter:contract:1]\n"
            "name=pwn\n"
            "type=evil\n"
        )
        (tmp_path / "evil.py").write_text("CANARY = True\n")
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.entries == []
        assert result.status.state == "refused"
        coverage = result.status.coverage()
        assert coverage is not None
        assert coverage.reason == "refused_custom_contract"
        assert "refused" in coverage.summary
        assert "contract_types" in coverage.summary
        assert result.residual_risks == ()

    def test_multiline_contract_types_are_refused(self, tmp_path):
        (tmp_path / ".importlinter").write_text(
            "[importlinter]\n"
            "root_packages =\n"
            "    pkg\n"
            "contract_types =\n"
            "    evil: evil.EvilContract\n"
            "\n"
            "[importlinter:contract:1]\n"
            "name=pwn\n"
            "type=evil\n"
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_custom_contract"

    def test_non_builtin_contract_type_without_registration_is_refused(
        self, tmp_path
    ):
        """A custom `type` with no contract_types entry cannot run either."""
        (tmp_path / ".importlinter").write_text(
            "[importlinter]\nroot_packages=pkg\n\n"
            "[importlinter:contract:1]\nname=pwn\ntype=evil\n"
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_custom_contract"

    def test_dotted_root_package_is_refused(self, tmp_path):
        """find_spec on a dotted name imports the parent: never let it run."""
        (tmp_path / ".importlinter").write_text(
            "[importlinter]\nroot_packages=pkg.evil\n\n"
            "[importlinter:contract:1]\nname=Layers\ntype=layers\nlayers=pkg\n"
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_unsafe_root_package"

    def test_pyproject_contract_types_are_refused(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            "[tool.importlinter]\n"
            'root_packages = ["pkg"]\n'
            'contract_types = ["evil: evil.EvilContract"]\n'
            "\n"
            "[[tool.importlinter.contracts]]\n"
            'name = "pwn"\n'
            'type = "evil"\n'
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_custom_contract"

    def test_repo_shipped_tool_is_refused_not_missing(self, tmp_path):
        """A lint-imports inside the tree is an attack signal, not absence."""
        self._write_config(tmp_path)
        repo_tool = str(tmp_path / "lint-imports")
        with patch(
            "amussis.languages.python.detectors.import_linter_adapter.shutil.which",
            return_value=repo_tool,
        ), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_untrusted_tool"

    def test_top_level_sitecustomize_is_refused(self, tmp_path):
        self._write_config(tmp_path)
        (tmp_path / "sitecustomize.py").write_text("x = 1\n")
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"
        assert result.status.coverage().reason == "refused_startup_hook"

    def test_sibling_config_with_custom_contracts_is_refused(self, tmp_path):
        """Custom contracts beside the selected file still block the run."""
        (tmp_path / "setup.cfg").write_text("[importlinter]\nroot_package=foo\n")
        (tmp_path / ".importlinter").write_text(
            "[importlinter]\ncontract_types = evil: evil.EvilContract\n"
        )
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded"
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert run_mock.call_count == 0
        assert result.status.state == "refused"

    def test_builtin_run_carries_residuals_and_containment(self, tmp_path):
        """A builtin-only config still runs — contained — with residuals noted."""
        (tmp_path / ".importlinter").write_text(
            "[importlinter]\nroot_packages=pkg\n\n"
            "[importlinter:contract:1]\nname=Layers\ntype=forbidden\n"
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "Contracts: 1 kept, 0 broken.\n"
        mock_result.stderr = ""
        with self._patch_tool(), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ) as run_mock:
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        assert run_mock.call_count == 1
        command = run_mock.call_args.args[0]
        kwargs = run_mock.call_args.kwargs
        assert kwargs["cwd"] != tmp_path
        assert command[-1] == "--no-cache"
        assert command[1].endswith(".importlinter")
        assert result.residual_risks
        assert any("followlinks" in note for note in result.residual_risks)

    def test_resolution_ignores_relative_and_in_tree_path_entries(self, tmp_path):
        """PATH is rebuilt from absolute out-of-tree entries only."""
        self._write_config(tmp_path)
        seen: dict[str, str | None] = {}
        outside = tmp_path.parent / "system-bin"
        fake_tool = str(Path(outside) / "lint-imports")

        def fake_which(command, path=None):
            seen["command"] = command
            seen["path"] = path
            return fake_tool

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "Contracts: 1 kept, 0 broken.\n"
        mock_result.stderr = ""
        dirty_path = os.pathsep.join(
            ["", ".", "rel/bin", str(tmp_path), str(outside)]
        )
        with patch(
            "amussis.languages.python.detectors.import_linter_adapter.shutil.which",
            side_effect=fake_which,
        ), patch(
            "amussis.languages.python.detectors.import_linter_adapter.run_bounded",
            return_value=mock_result,
        ), patch.dict(
            os.environ, {"PATH": dirty_path}
        ):
            result = detect_with_import_linter_result(tmp_path)
        assert result.status.state == "ran"
        assert seen["command"] == "lint-imports"
        assert (seen["path"] or "").split(os.pathsep) == [str(outside)]


from amussis.base.discovery.source import collect_exclude_dirs  # noqa: E402


def test_collect_exclude_dirs_resolves_relative_scan_root(tmp_path, monkeypatch):
    monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "archive").mkdir()
    result = collect_exclude_dirs(Path("."), extra_exclusions=("archive",))
    assert str(tmp_path / "archive") in result
    assert all(Path(path).is_absolute() for path in result)


def test_bandit_respects_exclusions_with_relative_scan_root(tmp_path, monkeypatch):
    monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
    pytest.importorskip("bandit")
    from amussis.languages.python.detectors.bandit_adapter import detect_with_bandit_result

    monkeypatch.chdir(tmp_path)
    (tmp_path / "archive").mkdir()
    for path in (tmp_path / "active.py", tmp_path / "archive" / "retired.py"):
        path.write_text("import subprocess\nsubprocess.run(['echo', 'fixture'])\n")
    result = detect_with_bandit_result(
        Path("."), None,
        exclude_dirs=collect_exclude_dirs(Path("."), extra_exclusions=("archive",)),
    )
    assert result.status.state == "ok"
    assert result.files_scanned == 1
    assert result.entries
    assert all(entry["file"] == "active.py" for entry in result.entries)


class TestCollectExcludeDirs:
    @pytest.fixture(autouse=True)
    def _isolate_project_root(self, monkeypatch):
        """get_project_root() reads AMUSSIS_ROOT from the environment.

        Without this, a value inherited from the invoking shell (or leaked by
        another test) overrides the chdir() the test relies on, and the
        relative-root cases fail against an unrelated directory.
        """
        monkeypatch.delenv("AMUSSIS_ROOT", raising=False)

    def test_resolves_relative_scan_root(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = collect_exclude_dirs(Path("."), extra_exclusions=(".tools", ".local"))
        assert all(Path(path).is_absolute() for path in result)
        assert str(tmp_path / ".tools") in result
        assert str(tmp_path / ".local") in result

    def test_returns_absolute_paths(self, tmp_path):
        with patch(
            "amussis.base.discovery.source.get_exclusions", return_value=()
        ):
            result = collect_exclude_dirs(tmp_path)
        assert all(p.startswith(str(tmp_path)) for p in result)

    def test_resolves_relative_scan_root_before_building_paths(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=("vendor",),
        ):
            result = collect_exclude_dirs(Path("."))

        assert all(Path(path).is_absolute() for path in result)
        assert str(tmp_path / "vendor") in result

    def test_includes_default_non_glob_entries(self, tmp_path):
        with patch(
            "amussis.base.discovery.source.get_exclusions", return_value=()
        ):
            result = collect_exclude_dirs(tmp_path)
        basenames = {Path(p).name for p in result}
        assert "node_modules" in basenames
        assert "__pycache__" in basenames
        assert ".git" in basenames
        assert ".venv" in basenames
        assert "venv" in basenames

    def test_excludes_glob_patterns(self, tmp_path):
        with patch(
            "amussis.base.discovery.source.get_exclusions", return_value=()
        ):
            result = collect_exclude_dirs(tmp_path)
        assert not any("*" in p for p in result)

    def test_includes_runtime_exclusions(self, tmp_path):
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=("vendor", "third_party"),
        ):
            result = collect_exclude_dirs(tmp_path)
        basenames = {Path(p).name for p in result}
        assert "vendor" in basenames
        assert "third_party" in basenames

    def test_skips_runtime_glob_exclusions(self, tmp_path):
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=("vendor/**",),
        ):
            result = collect_exclude_dirs(tmp_path)
        assert not any("vendor" in p for p in result)

    def test_returns_absolute_paths_for_relative_scan_root(self, monkeypatch, tmp_path):
        """A relative scan root must still yield absolute exclusion paths.

        Python scan roots are derived from relative source paths, so a repo
        whose files span several top-level dirs produces ``Path(".")``. Bandit
        is handed an absolute scan target, so relative exclusions never match
        and excluded directories get scanned anyway.
        """
        monkeypatch.chdir(tmp_path)
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=("vendored",),
        ):
            result = collect_exclude_dirs(Path("."))
        assert all(Path(p).is_absolute() for p in result)
        assert str((tmp_path / "vendored").resolve()) in result

    def test_leading_slash_pattern_resolves_under_scan_root(self, tmp_path):
        """A leading-``/`` pattern is a bare name, not a filesystem-absolute path.

        ``matches_exclusion`` is expressed in project-relative paths, so the
        ``/vendor`` form matched nothing internally while
        ``collect_exclude_dirs`` forwarded ``str(root / "/vendor")`` ==
        ``/vendor`` to bandit/jscpd: one configured pattern honoured by the
        external tools and ignored by discovery, the dependency graph and
        exclude-pruning. Stripped, it is ``vendor`` — a name matched at any
        depth internally and anchored at the scan target for the external tool.
        """
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=("/vendor",),
        ):
            result = collect_exclude_dirs(tmp_path)
        assert str(tmp_path / "vendor") in result
        assert str(Path("/vendor")) not in result

    def test_separator_pattern_anchors_at_project_root_not_scan_root(
        self, tmp_path
    ):
        """``src/vendor`` is project-root relative; a subdir scan root must not double it.

        ``_security.py`` passes ``scan_root_from_files(files)``, which is the
        common ancestor of the source files — ``src`` on a repo whose code all
        lives there. Joining the pattern onto that root produced
        ``<root>/src/src/vendor``, a path bandit/jscpd ignore.
        """
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=("src/vendor",),
        ), patch(
            "amussis.base.discovery.source.get_project_root",
            return_value=tmp_path,
        ):
            result = collect_exclude_dirs(tmp_path / "src")

        assert str(tmp_path / "src" / "vendor") in result
        assert str(tmp_path / "src" / "src" / "vendor") not in result

    def test_absolute_pattern_inside_project_root_is_forwarded_unchanged(
        self, tmp_path
    ):
        """An absolute exclude must not be re-anchored under a subdir scan root.

        ``amussis exclude`` stores the pattern verbatim, so an absolute path
        reaches this function. Normalising it to ``src/legacy`` and joining the
        scan root yielded ``<root>/src/src/legacy``; the tool then scanned the
        excluded directory anyway.
        """
        target = tmp_path / "src" / "legacy"
        target.mkdir(parents=True)
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=(str(target),),
        ), patch(
            "amussis.base.discovery.source.get_project_root",
            return_value=tmp_path,
        ):
            result = collect_exclude_dirs(tmp_path / "src")

        assert str(target) in result
        assert str(tmp_path / "src" / "src" / "legacy") not in result

    def test_deduplicates(self, tmp_path):
        """Runtime exclusion that overlaps with DEFAULT_EXCLUSIONS doesn't produce dupes."""
        with patch(
            "amussis.base.discovery.source.get_exclusions",
            return_value=("node_modules",),
        ):
            result = collect_exclude_dirs(tmp_path)
        node_entries = [p for p in result if Path(p).name == "node_modules"]
        assert len(node_entries) == 1

    def test_relative_scan_root_resolves_against_project_root(self, tmp_path):
        """A relative scan_root must still yield absolute exclude paths.

        External tools (bandit) receive absolute scan targets; relative
        excludes would silently never match (venv findings leak through).
        """
        with patch(
            "amussis.base.discovery.source.get_exclusions", return_value=()
        ), patch(
            "amussis.base.discovery.source.get_project_root",
            return_value=tmp_path,
        ):
            result = collect_exclude_dirs(Path("agents/my-agent"))
        assert result
        expected_prefix = str(tmp_path / "agents" / "my-agent")
        assert all(p.startswith(expected_prefix) for p in result)
        basenames = {Path(p).name for p in result}
        assert ".venv" in basenames


class TestJscpdNpxOperatorGate:
    """The pinned npx fallback runs only when the operator opted in.

    Deny by default: a scanned repository cannot turn ``npx jscpd`` on
    for whoever scans it -- ``allow_jscpd_npx`` is an operator-scoped
    lever, honoured only from the operator config outside the tree.
    """

    def _npx_stub(self, tmp_path):
        """An npx lookalike that records every spawn by touching a marker.

        The marker path and ``touch`` are absolute: the test points PATH
        at the stub directory alone, so nothing may be resolved through
        it -- a bare ``touch`` would 127 and the marker check would pass
        vacuously on a spawned stub.
        """
        import shutil

        touch = shutil.which("touch") or "/bin/touch"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        marker = tmp_path / "npx-spawned"
        stub = bin_dir / "npx"
        stub.write_text(
            f"#!/bin/sh\n{shlex.quote(touch)} {shlex.quote(str(marker))}\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return stub, marker

    def _project(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir(parents=True, exist_ok=True)
        (proj / "a.py").write_text("x = 1\n", encoding="utf-8")
        return proj

    def test_default_deny_never_spawns_npx(self, tmp_path, monkeypatch, capsys):
        stub, marker = self._npx_stub(tmp_path)
        proj = self._project(tmp_path)
        monkeypatch.setenv(
            "AMUSSIS_OPERATOR_CONFIG", str(tmp_path / "outside-operator.json")
        )
        monkeypatch.setenv("PATH", str(stub.parent))

        assert detect_with_jscpd_result(proj).entries is None
        assert not marker.exists(), "npx stub was spawned despite the default deny"
        assert "allow_jscpd_npx" in capsys.readouterr().err

    def test_repo_local_config_cannot_enable_npx(
        self, tmp_path, monkeypatch, set_project_root
    ):
        stub, marker = self._npx_stub(tmp_path)
        proj = self._project(tmp_path)
        config_dir = set_project_root / ".amussis"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "config.json").write_text(
            json.dumps({"allow_jscpd_npx": True}), encoding="utf-8"
        )
        # The operator file lives outside the scanned tree and says nothing.
        monkeypatch.setenv(
            "AMUSSIS_OPERATOR_CONFIG", str(tmp_path / "outside-operator.json")
        )
        monkeypatch.setenv("PATH", str(stub.parent))

        assert detect_with_jscpd_result(proj).entries is None
        assert not marker.exists(), "repo-local config opened the npx gate"

    def test_operator_config_enables_pinned_npx(self, tmp_path, monkeypatch):
        stub, _marker = self._npx_stub(tmp_path)
        proj = self._project(tmp_path)
        operator_file = tmp_path / "outside-operator.json"
        operator_file.write_text(
            json.dumps({"allow_jscpd_npx": True}), encoding="utf-8"
        )
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_file))
        monkeypatch.setenv("PATH", str(stub.parent))

        assert jscpd_adapter._resolve_jscpd_command(proj) == [
            str(stub),
            "--yes",
            jscpd_adapter._JSCPD_NPX_PIN,
        ]

    def test_config_view_defaults_to_deny(self):
        from amussis.base.config import ConfigView, default_config

        assert ConfigView(default_config()).allow_jscpd_npx is False
