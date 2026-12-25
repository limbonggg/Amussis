"""Unit and end-to-end tests for the policy-as-code quality gate."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from amussis.app.commands.gate import cmd_gate
from amussis.base.exception_sets import StateUnreadableError, UsageError
from amussis.engine.contracts.state_boundary import StateSnapshotView
from amussis.engine.gate import (
    MAX_POLICY_BYTES,
    GatePolicy,
    evaluate_gate,
    state_provenance_warnings,
)


def _sample_state(
    *,
    strict_score: float = 88.5,
    objective_score: float = 91.0,
    t1_open: int = 1,
    t2_open: int = 2,
    suppressed_t1: int = 1,
    resolved_t1: int = 1,
    coverage_warnings: int = 1,
) -> dict[str, object]:
    items: dict[str, dict[str, object]] = {}
    idx = 0
    for _ in range(t1_open):
        idx += 1
        items[f"item-{idx}"] = {
            "id": f"item-{idx}",
            "detector": "unused",
            "file": "a.py",
            "status": "open",
            "tier": 1,
            "confidence": "high",
            "summary": "open t1",
        }
    for _ in range(t2_open):
        idx += 1
        items[f"item-{idx}"] = {
            "id": f"item-{idx}",
            "detector": "smells",
            "file": "b.py",
            "status": "open",
            "tier": 2,
            "confidence": "medium",
            "summary": "open t2",
        }
    for _ in range(suppressed_t1):
        idx += 1
        items[f"item-{idx}"] = {
            "id": f"item-{idx}",
            "detector": "unused",
            "file": "c.py",
            "status": "open",
            "tier": 1,
            "confidence": "high",
            "summary": "suppressed t1",
            "suppressed": True,
        }
    for _ in range(resolved_t1):
        idx += 1
        items[f"item-{idx}"] = {
            "id": f"item-{idx}",
            "detector": "unused",
            "file": "d.py",
            "status": "fixed",
            "tier": 1,
            "confidence": "high",
            "summary": "resolved t1",
        }

    coverage: dict[str, dict[str, object]] = {
        "ok_det": {"status": "full", "confidence": 1.0, "summary": "full"},
    }
    for i in range(coverage_warnings):
        coverage[f"warn_det_{i}"] = {
            "status": "reduced",
            "confidence": 0.5,
            "summary": "partial",
        }

    return {
        "version": 1,
        "overall_score": strict_score,
        "strict_score": strict_score,
        "objective_score": objective_score,
        "verified_strict_score": strict_score,
        "scan_count": 2,
        "work_items": items,
        "scan_coverage": coverage,
    }


class TestQualityGateEngine(unittest.TestCase):
    def test_empty_policy_fails_closed_with_metrics(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state())
        result = evaluate_gate(snapshot, GatePolicy())
        self.assertFalse(result.passed)
        self.assertEqual(result.checks, ())
        self.assertEqual(result.strict_score, 88.5)
        self.assertEqual(result.objective_score, 91.0)
        self.assertEqual(result.open_count, 3)
        self.assertEqual(result.t1_open_count, 1)
        self.assertEqual(result.coverage_warning_count, 1)

    def test_min_strict_score_pass_and_fail(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state(strict_score=85.0))
        ok = evaluate_gate(snapshot, GatePolicy(min_strict_score=85.0))
        self.assertTrue(ok.passed)
        self.assertEqual(len(ok.checks), 1)
        self.assertEqual(ok.checks[0].rule, "min_strict_score")
        self.assertTrue(ok.checks[0].passed)

        fail = evaluate_gate(snapshot, GatePolicy(min_strict_score=90.0))
        self.assertFalse(fail.passed)
        self.assertFalse(fail.checks[0].passed)
        self.assertEqual(fail.checks[0].actual, 85.0)
        self.assertEqual(fail.checks[0].threshold, 90.0)

    def test_score_failure_message_uses_two_decimals_on_1f_collision(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state(strict_score=79.96))
        fail = evaluate_gate(snapshot, GatePolicy(min_strict_score=80.0))
        self.assertFalse(fail.passed)
        self.assertEqual(fail.checks[0].message, "min_strict_score: 79.96 < 80.00")

    def test_min_objective_score_pass_and_fail(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state(objective_score=92.0))
        self.assertTrue(
            evaluate_gate(snapshot, GatePolicy(min_objective_score=92.0)).passed
        )
        fail = evaluate_gate(snapshot, GatePolicy(min_objective_score=95.0))
        self.assertFalse(fail.passed)
        self.assertEqual(fail.checks[0].rule, "min_objective_score")

    def test_max_t1_open_pass_and_fail(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state(t1_open=2, t2_open=4))
        self.assertTrue(evaluate_gate(snapshot, GatePolicy(max_t1_open=2)).passed)
        fail = evaluate_gate(snapshot, GatePolicy(max_t1_open=1))
        self.assertFalse(fail.passed)
        self.assertEqual(fail.checks[0].rule, "max_t1_open")
        self.assertEqual(fail.checks[0].actual, 2)
        self.assertEqual(fail.checks[0].threshold, 1)

    def test_max_total_open_pass_and_fail(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state(t1_open=1, t2_open=2))
        self.assertTrue(evaluate_gate(snapshot, GatePolicy(max_total_open=3)).passed)
        fail = evaluate_gate(snapshot, GatePolicy(max_total_open=2))
        self.assertFalse(fail.passed)
        self.assertEqual(fail.checks[0].rule, "max_total_open")
        self.assertEqual(fail.checks[0].actual, 3)

    def test_max_coverage_warnings_pass_and_fail(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state(coverage_warnings=2))
        self.assertTrue(
            evaluate_gate(snapshot, GatePolicy(max_coverage_warnings=2)).passed
        )
        fail = evaluate_gate(snapshot, GatePolicy(max_coverage_warnings=1))
        self.assertFalse(fail.passed)
        self.assertEqual(fail.checks[0].rule, "max_coverage_warnings")
        self.assertEqual(fail.checks[0].actual, 2)

    def test_to_dict_serializes_all_fields(self) -> None:
        snapshot = StateSnapshotView.from_state(_sample_state())
        policy = GatePolicy(min_strict_score=80.0, max_t1_open=0)
        payload = evaluate_gate(snapshot, policy).to_dict()
        self.assertFalse(payload["passed"])
        self.assertEqual(payload["open_count"], 3)
        self.assertEqual(payload["t1_open_count"], 1)
        checks = payload["checks"]
        self.assertEqual(
            [check["rule"] for check in checks], ["min_strict_score", "max_t1_open"]
        )
        self.assertEqual(checks[0]["rule"], "min_strict_score")
        self.assertTrue(checks[0]["passed"])
        self.assertEqual(checks[1]["rule"], "max_t1_open")
        self.assertFalse(checks[1]["passed"])

    def test_missing_scan_evidence_prepends_failing_check(self) -> None:
        snapshot = StateSnapshotView.from_state(
            {
                "overall_score": 95.0,
                "strict_score": 95.0,
                "objective_score": 95.0,
                "scan_count": 0,
                "work_items": {},
            }
        )
        result = evaluate_gate(snapshot, GatePolicy(min_strict_score=0.0, max_total_open=0))
        self.assertFalse(result.passed)
        self.assertEqual(
            [c.rule for c in result.checks],
            ["scan_evidence", "min_strict_score", "max_total_open"],
        )
        evidence = result.checks[0]
        self.assertFalse(evidence.passed)
        self.assertEqual(evidence.actual, 0)
        self.assertEqual(evidence.threshold, 1)
        self.assertIn("scan", evidence.message)
        self.assertTrue(result.checks[1].passed)
        self.assertTrue(result.checks[2].passed)

    def test_empty_policy_has_no_synthetic_scan_evidence_check(self) -> None:
        snapshot = StateSnapshotView.from_state({"scan_count": 0, "work_items": {}})
        result = evaluate_gate(snapshot, GatePolicy())
        self.assertFalse(result.passed)
        self.assertEqual(result.checks, ())

    def test_clean_scanned_project_passes_max_only_rules(self) -> None:
        snapshot = StateSnapshotView.from_state(
            {
                "strict_score": 95.0,
                "objective_score": 96.0,
                "overall_score": 95.5,
                "scan_count": 1,
                "work_items": {},
                "scan_coverage": {
                    "ok_det": {"status": "full", "confidence": 1.0, "summary": "full"},
                },
            }
        )
        result = evaluate_gate(
            snapshot,
            GatePolicy(
                max_t1_open=0,
                max_total_open=0,
                max_coverage_warnings=0,
            ),
        )
        self.assertTrue(result.passed)
        self.assertEqual(
            [c.rule for c in result.checks],
            ["max_t1_open", "max_total_open", "max_coverage_warnings"],
        )
        self.assertNotIn("scan_evidence", [c.rule for c in result.checks])

    def test_work_items_alone_are_scan_evidence(self) -> None:
        snapshot = StateSnapshotView.from_state(
            {
                "scan_count": 0,
                "work_items": {
                    "item-1": {
                        "id": "item-1",
                        "detector": "smells",
                        "file": "a.py",
                        "status": "open",
                        "tier": 2,
                        "confidence": "medium",
                        "summary": "open",
                    }
                },
            }
        )
        result = evaluate_gate(snapshot, GatePolicy(max_total_open=1))
        self.assertTrue(result.passed)
        self.assertEqual([c.rule for c in result.checks], ["max_total_open"])

    def test_deferred_scan_count_is_scan_evidence(self) -> None:
        snapshot = StateSnapshotView.from_state(
            {
                "version": 7,
                "scan_metadata": {
                    "source": "scan",
                    "python": {
                        "scan_count": 2,
                        "last_scan": "2026-12-01T00:00:00Z",
                        "deferred_scans_since_boundary": 1,
                        "last_deferred_scan": "2026-12-02T00:00:00Z",
                    },
                },
                "work_items": {},
            }
        )
        result = evaluate_gate(snapshot, GatePolicy(max_total_open=0))
        self.assertTrue(result.passed)
        self.assertEqual([c.rule for c in result.checks], ["max_total_open"])

    def test_policy_score_overflow_is_value_error(self) -> None:
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_strict_score": 10**400})
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_objective_score": 10**400})


class TestStateProvenanceWarnings(unittest.TestCase):
    def _warnings(self, state: dict[str, object], current: str = "9.9.9") -> tuple[str, ...]:
        with patch("amussis.engine.gate.current_tool_version", return_value=current):
            return state_provenance_warnings(state)

    def test_matching_version_and_scan_history_is_silent(self) -> None:
        state = {
            "tool_version": "9.9.9",
            "scan_history": [{"at": "2026-01-01T00:00:00Z"}],
        }
        self.assertEqual(self._warnings(state), ())

    def test_mismatched_tool_version_warns(self) -> None:
        warnings = self._warnings(
            {"tool_version": "1.2.3", "scan_history": [{"at": "2026-01-01"}]}
        )
        self.assertEqual(len(warnings), 1)
        self.assertIn("1.2.3", warnings[0])
        self.assertIn("9.9.9", warnings[0])
        self.assertIn("amussis scan", warnings[0])

    def test_missing_tool_version_warns(self) -> None:
        warnings = self._warnings({"scan_history": [{"at": "2026-01-01"}]})
        self.assertEqual(len(warnings), 1)
        self.assertIn("no amussis version", warnings[0])

    def test_hostile_tool_version_is_capped_in_warning(self) -> None:
        warnings = self._warnings(
            {"tool_version": "9" * 10_000, "scan_history": [{"at": "2026-01-01"}]}
        )
        self.assertEqual(len(warnings), 1)
        warning = warnings[0]
        self.assertIn("…", warning)
        self.assertNotIn("9" * 200, warning)
        self.assertIn("not the running 9.9.9", warning)
        self.assertIn(
            "gate scores may be stale or from another checkout.", warning
        )
        self.assertTrue(warning.endswith("Run: amussis scan"))
        self.assertLess(len(warning), 300)

    def test_missing_scan_evidence_warns(self) -> None:
        warnings = self._warnings({"tool_version": "9.9.9"})
        self.assertEqual(len(warnings), 1)
        self.assertIn("no scan history", warnings[0])

    def test_per_language_last_scan_is_scan_evidence(self) -> None:
        state = {
            "tool_version": "9.9.9",
            "scan_metadata": {
                "python": {"last_scan": "2026-12-01T00:00:00Z"},
            },
        }
        self.assertEqual(self._warnings(state), ())

    def test_scan_count_is_scan_evidence(self) -> None:
        state = {"tool_version": "9.9.9", "version": 1, "scan_count": 2}
        self.assertEqual(self._warnings(state), ())

    def test_unreadable_current_version_skips_only_the_version_warning(self) -> None:
        warnings = self._warnings(
            {"scan_history": [{"at": "2026-01-01"}]}, current=""
        )
        self.assertEqual(warnings, ())


class TestGatePolicyLoadFile(unittest.TestCase):
    def test_load_file_valid_json_and_utf8_bom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_path = Path(tmp) / "gate.json"
            policy_path.write_text(
                json.dumps(
                    {
                        "min_strict_score": 85.5,
                        "min_objective_score": 90,
                        "max_t1_open": 0,
                        "max_total_open": 10,
                        "max_coverage_warnings": 1,
                    }
                ),
                encoding="utf-8-sig",
            )
            policy = GatePolicy.load_file(policy_path)
            self.assertEqual(policy.min_strict_score, 85.5)
            self.assertEqual(policy.min_objective_score, 90.0)
            self.assertEqual(policy.max_t1_open, 0)
            self.assertEqual(policy.max_total_open, 10)
            self.assertEqual(policy.max_coverage_warnings, 1)

    def test_load_file_rejects_directory_non_regular_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                GatePolicy.load_file(Path(tmp))
            self.assertIn("regular file", str(ctx.exception))

    def test_load_file_catches_recursion_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_path = Path(tmp) / "deep.json"
            policy_path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
            with self.assertRaises(ValueError):
                GatePolicy.load_file(policy_path)

    def test_load_file_invalid_json_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_path = Path(tmp) / "bad.json"
            policy_path.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(ValueError):
                GatePolicy.load_file(policy_path)

    def test_load_file_non_object_json_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_path = Path(tmp) / "list.json"
            policy_path.write_text("[1, 2, 3]", encoding="utf-8")
            with self.assertRaises(ValueError):
                GatePolicy.load_file(policy_path)

    def test_load_file_oversized_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_path = Path(tmp) / "huge.json"
            policy_path.write_bytes(b" " * (MAX_POLICY_BYTES + 1))
            with self.assertRaises(ValueError):
                GatePolicy.load_file(policy_path)

    def test_from_mapping_rejects_unknown_keys_and_lists_allowed(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            GatePolicy.from_mapping({"min_strict": 80.0})
        msg = str(ctx.exception)
        self.assertIn("min_strict", msg)
        for key in (
            "min_strict_score",
            "min_objective_score",
            "max_t1_open",
            "max_total_open",
            "max_coverage_warnings",
        ):
            self.assertIn(key, msg)

    def test_load_file_huge_numeric_score_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_path = Path(tmp) / "overflow.json"
            policy_path.write_text(
                '{"min_strict_score": ' + "1" + "0" * 400 + "}",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                GatePolicy.load_file(policy_path)

    def test_from_mapping_rejects_bad_types_and_out_of_range_scores(self) -> None:
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"max_t1_open": -1})
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_strict_score": True})
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_strict_score": float("nan")})
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_strict_score": float("inf")})
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_strict_score": -0.1})
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_strict_score": 100.1})
        with self.assertRaises(ValueError):
            GatePolicy.from_mapping({"min_objective_score": 150.0})
        # Boundary values [0.0, 100.0] are accepted
        bounded = GatePolicy.from_mapping({"min_strict_score": 0.0, "min_objective_score": 100.0})
        self.assertEqual(bounded.min_strict_score, 0.0)
        self.assertEqual(bounded.min_objective_score, 100.0)


class TestCmdGateEndToEnd(unittest.TestCase):
    def _write_state(self, root: Path, state: dict[str, object]) -> Path:
        state_dir = root / ".amussis"
        state_dir.mkdir(parents=True, exist_ok=True)
        state_file = state_dir / "state.json"
        state_file.write_text(json.dumps(state), encoding="utf-8")
        return state_file

    def test_cmd_gate_json_pass_exits_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = self._write_state(Path(tmp), _sample_state(strict_score=92.0))
            args = argparse.Namespace(
                state=str(state_file),
                policy=None,
                min_strict=90.0,
                min_objective=85.0,
                max_t1=2,
                max_open=5,
                max_coverage_warnings=2,
                json=True,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                cmd_gate(args)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["passed"])
            self.assertEqual(len(payload["checks"]), 5)

    def test_cmd_gate_format_json_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = self._write_state(Path(tmp), _sample_state(strict_score=92.0))
            args = argparse.Namespace(
                state=str(state_file),
                policy=None,
                min_strict=90.0,
                min_objective=None,
                max_t1=None,
                max_open=None,
                max_coverage_warnings=None,
                json=False,
                format="json",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                cmd_gate(args)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["passed"])
            self.assertEqual(len(payload["checks"]), 1)

    def test_cmd_gate_json_fail_exits_with_code_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = self._write_state(Path(tmp), _sample_state(strict_score=70.0))
            args = argparse.Namespace(
                state=str(state_file),
                policy=None,
                min_strict=85.0,
                min_objective=None,
                max_t1=0,
                max_open=None,
                max_coverage_warnings=None,
                json=True,
            )
            buf = io.StringIO()
            with redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                cmd_gate(args)
            self.assertEqual(ctx.exception.code, 1)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["passed"])
            self.assertEqual(len(payload["checks"]), 2)

    def test_cmd_gate_does_not_autoload_repo_gate_json_and_refuses_empty_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_file = self._write_state(root, _sample_state(strict_score=80.0))
            # Untrusted repo gate.json must NOT be auto-loaded without explicit --policy
            (root / ".amussis" / "gate.json").write_text(
                json.dumps({"min_strict_score": 95.0, "max_t1_open": 5}),
                encoding="utf-8",
            )
            empty_args = argparse.Namespace(
                state=str(state_file),
                policy=None,
                min_strict=None,
                min_objective=None,
                max_t1=None,
                max_open=None,
                max_coverage_warnings=None,
                json=False,
            )
            with self.assertRaises(UsageError):
                cmd_gate(empty_args)

            # Passing --min-strict without --policy must not pull max_t1_open from gate.json
            cli_only_args = argparse.Namespace(
                state=str(state_file),
                policy=None,
                min_strict=75.0,
                min_objective=None,
                max_t1=None,
                max_open=None,
                max_coverage_warnings=None,
                json=True,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                cmd_gate(cli_only_args)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["passed"])
            self.assertEqual([c["rule"] for c in payload["checks"]], ["min_strict_score"])

    def test_cmd_gate_explicit_policy_and_cli_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_file = self._write_state(root, _sample_state(strict_score=80.0))
            policy_file = root / ".amussis" / "gate.json"
            policy_file.write_text(
                json.dumps({"min_strict_score": 95.0, "max_t1_open": 5}),
                encoding="utf-8",
            )
            # Explicit --policy with CLI --min-strict override down to 75.0 -> PASS
            args = argparse.Namespace(
                state=str(state_file),
                policy=str(policy_file),
                min_strict=75.0,
                min_objective=None,
                max_t1=None,
                max_open=None,
                max_coverage_warnings=None,
                json=False,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                cmd_gate(args)
            output = buf.getvalue()
            self.assertIn("Quality Gate:", output)
            self.assertIn("PASS", output)
            self.assertIn("min_strict_score", output)
            self.assertIn("max_t1_open", output)

    def test_cmd_gate_table_uses_two_decimals_on_1f_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = self._write_state(Path(tmp), _sample_state(strict_score=79.96))
            args = argparse.Namespace(
                state=str(state_file),
                policy=None,
                min_strict=80.0,
                min_objective=None,
                max_t1=None,
                max_open=None,
                max_coverage_warnings=None,
                json=False,
            )
            buf = io.StringIO()
            with redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                cmd_gate(args)
            self.assertEqual(ctx.exception.code, 1)
            output = buf.getvalue()
            self.assertIn("79.96", output)
            self.assertIn("80.00", output)

    def _clean_gate_args(
        self,
        state_file: Path,
        *,
        max_t1: int | None = None,
        max_open: int | None = None,
        max_coverage_warnings: int | None = None,
        min_strict: float | None = None,
    ) -> argparse.Namespace:
        return argparse.Namespace(
            state=str(state_file),
            policy=None,
            min_strict=min_strict,
            min_objective=None,
            max_t1=max_t1,
            max_open=max_open,
            max_coverage_warnings=max_coverage_warnings,
            json=True,
        )

    def _provenance_state(
        self,
        *,
        tool_version: str,
        history: bool = True,
        open_t2: int = 0,
    ) -> dict[str, object]:
        state = _sample_state(
            strict_score=95.0,
            objective_score=96.0,
            t1_open=0,
            t2_open=open_t2,
            suppressed_t1=0,
            resolved_t1=0,
            coverage_warnings=0,
        )
        state["tool_version"] = tool_version
        if history:
            state["scan_history"] = [{"at": "2026-01-01T00:00:00Z"}]
        else:
            state.pop("scan_count", None)
            state.pop("scan_history", None)
        return state

    def _run_gate_captured(
        self, state: dict[str, object], *, max_open: int | None = 5
    ) -> tuple[dict[str, object], str, int]:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = self._write_state(Path(tmp), state)
            args = self._clean_gate_args(state_file, max_open=max_open)
            stdout, stderr = io.StringIO(), io.StringIO()
            code = 0
            with redirect_stdout(stdout), redirect_stderr(stderr):
                try:
                    cmd_gate(args)
                except SystemExit as exc:
                    code = int(exc.code or 0)
            return json.loads(stdout.getvalue()), stderr.getvalue(), code

    def test_cmd_gate_matching_provenance_emits_no_warning(self) -> None:
        with patch("amussis.engine.gate.current_tool_version", return_value="9.9.9"):
            payload, stderr, code = self._run_gate_captured(
                self._provenance_state(tool_version="9.9.9")
            )
        self.assertEqual(stderr, "")
        self.assertTrue(payload["passed"])
        self.assertEqual(code, 0)

    def test_cmd_gate_mismatched_tool_version_warns_without_changing_verdict(self) -> None:
        with patch("amussis.engine.gate.current_tool_version", return_value="9.9.9"):
            payload, stderr, code = self._run_gate_captured(
                self._provenance_state(tool_version="1.0.0")
            )
        self.assertIn("1.0.0", stderr)
        self.assertIn("9.9.9", stderr)
        self.assertTrue(payload["passed"])
        self.assertEqual(code, 0)

    def test_cmd_gate_missing_scan_evidence_warns_without_changing_verdict(self) -> None:
        with patch("amussis.engine.gate.current_tool_version", return_value="9.9.9"):
            payload, stderr, code = self._run_gate_captured(
                self._provenance_state(tool_version="9.9.9", history=False, open_t2=1)
            )
        self.assertIn("no scan history", stderr)
        self.assertTrue(payload["passed"])
        self.assertEqual(code, 0)

    def test_cmd_gate_warning_neutralizes_terminal_controls_in_tool_version(
        self,
    ) -> None:
        """A hostile persisted version cannot spoof the provenance warning."""
        hostile = "1.0.0\x1b[31m red\x1b]0;spoofed\x07\nFORGED"
        with patch("amussis.engine.gate.current_tool_version", return_value="9.9.9"):
            payload, stderr, code = self._run_gate_captured(
                self._provenance_state(tool_version=hostile)
            )
        self.assertTrue(payload["passed"])
        self.assertEqual(code, 0)
        for control in ("\x1b", "\x07", "\r"):
            self.assertNotIn(control, stderr)
        # The newline inside the version is collapsed: one warning, one line.
        self.assertEqual(stderr.count("\n"), 1)
        self.assertIn("FORGED", stderr)
        self.assertIn("amussis scan", stderr)
        self.assertIn("9.9.9", stderr)

    def test_cmd_gate_warning_bounds_flooded_tool_version(self) -> None:
        """A huge persisted version cannot flood stderr through ``gate``."""
        with patch("amussis.engine.gate.current_tool_version", return_value="9.9.9"):
            payload, stderr, code = self._run_gate_captured(
                self._provenance_state(tool_version="9" * 50_000)
            )
        self.assertTrue(payload["passed"])
        self.assertEqual(code, 0)
        self.assertLess(len(stderr), 500)
        self.assertIn("…", stderr)
        self.assertIn("Run: amussis scan", stderr)

    def test_cmd_gate_missing_state_fails_scan_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / ".amussis" / "state.json"
            args = self._clean_gate_args(state_file, max_open=0, max_t1=0)
            buf = io.StringIO()
            with redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                cmd_gate(args)
            self.assertEqual(ctx.exception.code, 1)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["passed"])
            self.assertEqual(payload["checks"][0]["rule"], "scan_evidence")
            self.assertFalse(payload["checks"][0]["passed"])
            self.assertEqual(payload["checks"][0]["actual"], 0)
            self.assertEqual(payload["checks"][0]["threshold"], 1)
            self.assertEqual(
                [c["rule"] for c in payload["checks"]],
                ["scan_evidence", "max_t1_open", "max_total_open"],
            )

    def test_cmd_gate_empty_placeholder_state_fails_scan_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = self._write_state(
                Path(tmp),
                {
                    "version": 7,
                    "overall_score": 0,
                    "objective_score": 0,
                    "strict_score": 0,
                    "verified_strict_score": 0,
                    "work_items": {},
                    "scan_metadata": {"source": "empty"},
                },
            )
            args = self._clean_gate_args(state_file, max_open=0)
            buf = io.StringIO()
            with redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                cmd_gate(args)
            self.assertEqual(ctx.exception.code, 1)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["passed"])
            self.assertEqual(payload["checks"][0]["rule"], "scan_evidence")

    def test_cmd_gate_corrupt_state_refuses_instead_of_judging(self) -> None:
        """A view must not repair the state it judges, and must not invent a verdict."""
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / ".amussis" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text("{not json", encoding="utf-8")
            args = self._clean_gate_args(state_file, max_open=0)
            with self.assertRaises(StateUnreadableError) as ctx:
                cmd_gate(args)
            self.assertEqual(ctx.exception.default_exit_code, 3)

    def test_cmd_gate_clean_scanned_project_passes_max_only_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = _sample_state(
                strict_score=95.0,
                objective_score=96.0,
                t1_open=0,
                t2_open=0,
                suppressed_t1=0,
                resolved_t1=0,
                coverage_warnings=0,
            )
            state_file = self._write_state(Path(tmp), state)
            args = self._clean_gate_args(
                state_file,
                max_t1=0,
                max_open=0,
                max_coverage_warnings=0,
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                cmd_gate(args)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["passed"])
            self.assertEqual(
                [c["rule"] for c in payload["checks"]],
                ["max_t1_open", "max_total_open", "max_coverage_warnings"],
            )

    def test_gate_cli_malformed_policy_overflow_exits_usage_without_traceback(self) -> None:
        repo_root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_file = self._write_state(
                root,
                _sample_state(
                    t1_open=0,
                    t2_open=0,
                    suppressed_t1=0,
                    resolved_t1=0,
                    coverage_warnings=0,
                ),
            )
            policy_path = root / "gate.json"
            policy_path.write_text(
                '{"min_strict_score": ' + "1" + "0" * 400 + "}",
                encoding="utf-8",
            )
            env = {
                **os.environ,
                "PYTHONPATH": str(repo_root),
                "AMUSSIS_ROOT": str(root),
            }
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "amussis",
                    "gate",
                    "--state",
                    str(state_file),
                    "--policy",
                    str(policy_path),
                    "--json",
                ],
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                2,
                msg=f"stdout={proc.stdout}\nstderr={proc.stderr}",
            )
            self.assertNotIn("Traceback", proc.stdout)
            self.assertNotIn("Traceback", proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["error"]["exit_code"], 2)


if __name__ == "__main__":
    unittest.main()
