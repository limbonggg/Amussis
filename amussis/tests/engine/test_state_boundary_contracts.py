"""Tests for frozen typed state boundary contracts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

from amussis.engine.contracts import (
    DimensionScoreRecord,
    ScanCoverageRecord,
    StateSnapshotView,
    WorkItemRecord,
)
from amussis.engine.contracts.state_boundary import _coerce_float, _coerce_int


class TestStateBoundaryContracts(unittest.TestCase):
    def test_from_state_empty_dict(self) -> None:
        view = StateSnapshotView.from_state({})
        self.assertEqual(view.version, 0)
        self.assertEqual(view.overall_score, 0.0)
        self.assertEqual(view.objective_score, 0.0)
        self.assertEqual(view.strict_score, 0.0)
        self.assertEqual(view.verified_strict_score, 0.0)
        self.assertEqual(view.scan_count, 0)
        self.assertEqual(view.work_items, ())
        self.assertEqual(view.dimension_scores, ())
        self.assertEqual(view.scan_coverage, ())
        self.assertEqual(view.open_items(), ())
        self.assertEqual(view.items_by_detector("unused"), ())
        self.assertEqual(view.coverage_warnings(), ())

    def test_non_mapping_inputs_return_safe_defaults(self) -> None:
        self.assertEqual(StateSnapshotView.from_state(None).scan_count, 0)
        self.assertEqual(StateSnapshotView.from_state(["not-a-mapping"]).version, 0)
        self.assertEqual(WorkItemRecord.from_mapping("id-1", "bad").id, "id-1")
        self.assertEqual(DimensionScoreRecord.from_mapping("Security", 42).score, 0.0)
        self.assertEqual(ScanCoverageRecord.from_mapping("bandit", None).detector, "bandit")

    def test_coerce_int_guards_bool_truncation_and_blowup(self) -> None:
        self.assertEqual(_coerce_int(True, -1), -1)
        self.assertEqual(_coerce_int(False, -1), -1)
        self.assertEqual(_coerce_int(float("nan"), -1), -1)
        self.assertEqual(_coerce_int(float("inf"), -1), -1)
        self.assertEqual(_coerce_int(float("-inf"), -1), -1)
        self.assertEqual(_coerce_int(1e308, -1), -1)
        self.assertEqual(_coerce_int("1e308", -1), -1)
        self.assertEqual(_coerce_int(10**18 + 1, -1), -1)
        self.assertEqual(_coerce_int(-(10**18 + 1), -1), -1)
        self.assertEqual(_coerce_int("99999999999999999999", -1), -1)
        # Reject fractional floats (no silent truncation)
        self.assertEqual(_coerce_int(3.7, -1), -1)
        self.assertEqual(_coerce_int("3.7", -1), -1)
        # Accept integral values within bounds
        self.assertEqual(_coerce_int(10**18, -1), 10**18)
        self.assertEqual(_coerce_int(3.0, -1), 3)
        self.assertEqual(_coerce_int("4.0", -1), 4)
        self.assertEqual(_coerce_int("42", -1), 42)

    def test_coerce_float_guards_huge_ints_and_invalid_inputs(self) -> None:
        self.assertEqual(_coerce_float(10**400, 1.5), 1.5)
        self.assertEqual(_coerce_float(10**400), 0.0)
        self.assertEqual(_coerce_float("1e400", 2.5), 2.5)
        self.assertEqual(_coerce_float("not-a-number", 3.5), 3.5)
        view = StateSnapshotView.from_state(
            {
                "overall_score": 10**400,
                "objective_score": 10**400,
                "strict_score": 10**400,
                "verified_strict_score": 10**400,
                "dimension_scores": {"Security": {"score": 10**400}},
            }
        )
        self.assertEqual(view.overall_score, 0.0)
        self.assertEqual(view.objective_score, 0.0)
        self.assertEqual(view.strict_score, 0.0)
        self.assertEqual(view.verified_strict_score, 0.0)
        self.assertEqual(view.dimension_scores[0].score, 0.0)

    def test_extract_scan_count_delegates_to_canonical_total_first(self) -> None:
        hybrid: dict[str, Any] = {
            "version": 7,
            "scan_count": 0,
            "scan_metadata": {
                "source": "scan",
                "python": {"scan_count": 5},
                "go": {"scan_count": 2},
            },
        }
        count = StateSnapshotView.from_state(hybrid).scan_count
        self.assertEqual(count, 7)
        self.assertIsInstance(count, int)

    def test_extract_scan_count_falls_back_on_invalid_or_bool_value(self) -> None:
        state_meta: dict[str, Any] = {
            "scan_count": True,
            "scan_metadata": {
                "source": "scan",
                "python": {"scan_count": 5},
                "go": {"scan_count": 2},
            },
        }
        self.assertEqual(StateSnapshotView.from_state(state_meta).scan_count, 7)

        state_history: dict[str, Any] = {
            "scan_count": "not-a-number",
            "scan_history": [{"strict_score": 80.0}, {"strict_score": 82.0}],
        }
        self.assertEqual(StateSnapshotView.from_state(state_history).scan_count, 2)

        state_negative: dict[str, Any] = {
            "version": 7,
            "scan_count": -3,
            "scan_history": [{"strict_score": 80.0}],
        }
        self.assertEqual(StateSnapshotView.from_state(state_negative).scan_count, 1)

        state_legacy_negative: dict[str, Any] = {
            "scan_count": -3,
            "scan_history": [{"strict_score": 80.0}],
        }
        legacy_count = StateSnapshotView.from_state(state_legacy_negative).scan_count
        self.assertEqual(legacy_count, 0)
        self.assertIsInstance(legacy_count, int)

    def test_extract_coverage_deduplicates_shared_detectors_and_skips_empty_detectors(self) -> None:
        state: dict[str, Any] = {
            "scan_coverage": {
                "python": {
                    "status": "full",
                    "confidence": 1.0,
                    "detectors": {
                        "security": {"status": "full", "confidence": 1.0, "summary": "ok"},
                        "cycles": {"status": "full", "confidence": 1.0, "summary": "ok"},
                    },
                },
                "typescript": {
                    "status": "reduced",
                    "confidence": 0.5,
                    "detectors": {
                        "security": {"status": "reduced", "confidence": 0.5, "summary": "eslint missing"},
                        "cycles": {"status": "full", "confidence": 1.0, "summary": "ok"},
                    },
                },
                "rust": {
                    "status": "reduced",
                    "confidence": 0.4,
                    "summary": "cargo clippy unavailable",
                    "detectors": {},
                },
            }
        }
        view = StateSnapshotView.from_state(state)
        detectors = [c.detector for c in view.scan_coverage]
        self.assertEqual(len(detectors), len(set(detectors)))
        self.assertEqual(detectors, ["security", "cycles"])

        by_det = {c.detector: c for c in view.scan_coverage}
        self.assertEqual(by_det["security"].status, "reduced")
        self.assertAlmostEqual(by_det["security"].confidence, 0.5)
        self.assertNotIn("rust", by_det)

        warnings = view.coverage_warnings()
        self.assertEqual([w.detector for w in warnings], ["security"])

    def test_coverage_warnings_trims_whitespace_status(self) -> None:
        state: dict[str, Any] = {
            "scan_coverage": {
                "ok_padded": {"status": "  full  ", "confidence": 1.0, "summary": "ok"},
                "blank_status": {"status": "   ", "confidence": 1.0, "summary": "blank"},
                "warn_padded": {"status": "  reduced  ", "confidence": 0.5, "summary": "partial"},
            }
        }
        view = StateSnapshotView.from_state(state)
        warnings = view.coverage_warnings()
        self.assertEqual([w.detector for w in warnings], ["warn_padded"])

    def test_from_state_supports_short_score_aliases(self) -> None:
        view = StateSnapshotView.from_state(
            {
                "strict": 83.5,
                "objective": 86.0,
                "overall": 84.75,
            }
        )
        self.assertAlmostEqual(view.strict_score, 83.5)
        self.assertAlmostEqual(view.objective_score, 86.0)
        self.assertAlmostEqual(view.overall_score, 84.75)

    def test_from_state_malformed_and_partial_payloads(self) -> None:
        malformed: dict[str, Any] = {
            "version": "not-an-int",
            "overall_score": True,
            "objective_score": "NaN",
            "strict_score": "88.5",
            "verified_strict_score": None,
            "scan_count": "3",
            "work_items": {
                "bad-non-mapping": "ignored",
                "wi-1": {
                    "detector": 123,
                    "file": None,
                    "status": "open",
                    "tier": "2",
                    "confidence": ["high"],
                    "summary": "partial item",
                    "suppressed": "not-a-bool",
                },
            },
            "dimension_scores": {
                "bad-dim": 42,
                "Code quality": {
                    "score": "91.25",
                    "strict": None,
                    "checks": "14",
                    "failing": True,
                    "tier": float("inf"),
                },
            },
            "scan_coverage": {
                "bad-cov": ["list"],
                "python": {
                    "detectors": {
                        "bandit": {
                            "status": "reduced",
                            "confidence": "0.6",
                            "summary": "bandit missing",
                        },
                        "corrupt": "skip-me",
                    }
                },
            },
        }
        view = StateSnapshotView.from_state(malformed)
        self.assertEqual(view.version, 0)
        self.assertEqual(view.overall_score, 0.0)
        self.assertEqual(view.objective_score, 0.0)
        self.assertAlmostEqual(view.strict_score, 88.5)
        self.assertEqual(view.verified_strict_score, 0.0)
        self.assertEqual(view.scan_count, 3)

        self.assertEqual(len(view.work_items), 1)
        item = view.work_items[0]
        self.assertEqual(item.id, "wi-1")
        self.assertEqual(item.detector, "")
        self.assertEqual(item.file, "")
        self.assertEqual(item.status, "open")
        self.assertEqual(item.tier, 2)
        self.assertEqual(item.confidence, "")
        self.assertEqual(item.summary, "partial item")
        self.assertFalse(item.suppressed)

        self.assertEqual(len(view.dimension_scores), 1)
        dim = view.dimension_scores[0]
        self.assertEqual(dim.name, "Code quality")
        self.assertAlmostEqual(dim.score, 91.25)
        self.assertAlmostEqual(dim.strict_score, 91.25)
        self.assertEqual(dim.checks, 14)
        self.assertEqual(dim.issues, 0)
        self.assertEqual(dim.tier, 0)

        self.assertEqual(len(view.scan_coverage), 1)
        cov = view.scan_coverage[0]
        self.assertEqual(cov.detector, "bandit")
        self.assertEqual(cov.status, "reduced")
        self.assertAlmostEqual(cov.confidence, 0.6)
        self.assertEqual(cov.summary, "bandit missing")

    def test_full_state_helpers_immutability_and_roundtrip(self) -> None:
        state: dict[str, Any] = {
            "version": 7,
            "overall_score": 94.2,
            "objective_score": 95.0,
            "strict_score": 92.5,
            "verified_strict_score": 91.0,
            "scan_metadata": {
                "source": "scan",
                "python": {"scan_count": 4},
                "typescript": {"scan_count": 2},
            },
            "work_items": {
                "unused::a.py::foo": {
                    "id": "unused::a.py::foo",
                    "detector": "unused",
                    "file": "a.py",
                    "status": "open",
                    "tier": 2,
                    "confidence": "high",
                    "summary": "Unused symbol foo",
                    "suppressed": False,
                },
                "unused::b.py::bar": {
                    "id": "unused::b.py::bar",
                    "detector": "unused",
                    "file": "b.py",
                    "status": "open",
                    "tier": 2,
                    "confidence": "medium",
                    "summary": "Suppressed unused symbol bar",
                    "suppressed": True,
                },
                "security::c.py::exec": {
                    "id": "security::c.py::exec",
                    "detector": "security",
                    "file": "c.py",
                    "status": "fixed",
                    "tier": 1,
                    "confidence": "high",
                    "summary": "Avoid exec",
                    "suppressed": False,
                },
            },
            "dimension_scores": {
                "Security": {
                    "score": 98.0,
                    "strict": 96.5,
                    "checks": 20,
                    "failing": 1,
                    "tier": 4,
                },
                "Code quality": {
                    "score": 90.0,
                    "strict_score": 88.0,
                    "checks": 30,
                    "issues": 2,
                    "tier": 3,
                },
            },
            "scan_coverage": {
                "python": {
                    "status": "reduced",
                    "confidence": 0.6,
                    "detectors": {
                        "security": {
                            "detector": "security",
                            "status": "reduced",
                            "confidence": 0.6,
                            "summary": "bandit not installed",
                        },
                        "cycles": {
                            "detector": "cycles",
                            "status": "full",
                            "confidence": 1.0,
                            "summary": "",
                        },
                    },
                }
            },
        }

        view = StateSnapshotView.from_state(state)
        self.assertEqual(view.version, 7)
        self.assertEqual(view.scan_count, 6)
        self.assertAlmostEqual(view.overall_score, 94.2)
        self.assertAlmostEqual(view.objective_score, 95.0)
        self.assertAlmostEqual(view.strict_score, 92.5)
        self.assertAlmostEqual(view.verified_strict_score, 91.0)

        # Helper methods
        open_items = view.open_items()
        self.assertEqual([i.id for i in open_items], ["unused::a.py::foo"])
        unused_items = view.items_by_detector("unused")
        self.assertEqual(
            [i.id for i in unused_items],
            ["unused::a.py::foo", "unused::b.py::bar"],
        )
        warnings = view.coverage_warnings()
        self.assertEqual([w.detector for w in warnings], ["security"])

        # Round-trip to_dict()
        first = open_items[0]
        as_dict = first.to_dict()
        self.assertEqual(
            as_dict,
            {
                "id": "unused::a.py::foo",
                "detector": "unused",
                "file": "a.py",
                "status": "open",
                "tier": 2,
                "confidence": "high",
                "summary": "Unused symbol foo",
                "suppressed": False,
            },
        )
        self.assertEqual(WorkItemRecord.from_mapping(first.id, as_dict), first)

        # Immutability
        with self.assertRaises(FrozenInstanceError):
            view.version = 99  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            first.status = "fixed"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            view.dimension_scores[0].score = 0.0  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            view.scan_coverage[0].status = "full"  # type: ignore[misc]

    def test_live_amussis_scan_state_projection(self) -> None:
        repo_root = Path(__file__).resolve().parents[3]
        env = {**os.environ, "PYTHONPATH": str(repo_root)}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample.py").write_text(
                "def compute(x):\n    unused_var = 42\n    return x + 1\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, "-m", "amussis", "scan", "--path", str(root)],
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                msg=f"amussis scan failed:\nstdout={proc.stdout}\nstderr={proc.stderr}",
            )
            state_path = root / ".amussis" / "state.json"
            self.assertTrue(state_path.is_file(), "Expected .amussis/state.json to be generated")
            raw_state = json.loads(state_path.read_text(encoding="utf-8"))

            view = StateSnapshotView.from_state(raw_state)
            self.assertGreaterEqual(view.version, 1)
            self.assertGreaterEqual(view.scan_count, 1)
            self.assertGreaterEqual(view.overall_score, 0.0)
            self.assertLessEqual(view.overall_score, 100.0)
            self.assertGreater(len(view.dimension_scores), 0)
            self.assertTrue(all(isinstance(d, DimensionScoreRecord) for d in view.dimension_scores))
            self.assertTrue(all(isinstance(c, ScanCoverageRecord) for c in view.scan_coverage))
            self.assertTrue(all(isinstance(w, WorkItemRecord) for w in view.work_items))


if __name__ == "__main__":
    unittest.main()
