"""Unit tests for historical trend and regression analytics."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from amussis.app.commands.trend import cmd_trend
from amussis.base.exception_sets import TargetOutsideProjectError
from amussis.engine.trend import TrendPoint, TrendReport, compute_trend


class TestTrendAnalytics(unittest.TestCase):
    def test_empty_history_returns_empty_report(self) -> None:
        report = compute_trend({})
        self.assertEqual(
            report,
            TrendReport(
                points=(),
                window=10,
                strict_delta=0.0,
                objective_delta=0.0,
                open_delta=0,
                velocity_per_scan=0.0,
                regressed=False,
            ),
        )
        self.assertEqual(report.points, ())
        self.assertEqual(report.window, 10)
        self.assertEqual(report.strict_delta, 0.0)
        self.assertEqual(report.objective_delta, 0.0)
        self.assertEqual(report.open_delta, 0)
        self.assertEqual(report.velocity_per_scan, 0.0)
        self.assertFalse(report.regressed)

    def test_single_scan_snapshot_fallback(self) -> None:
        state = {
            "scan_count": 1,
            "last_scan": "2026-12-10T10:00:00Z",
            "strict_score": 81.5,
            "objective_score": 84.0,
            "overall_score": 82.75,
            "work_items": {
                "a": {"id": "a", "status": "open", "suppressed": False},
                "b": {"id": "b", "status": "open", "suppressed": True},
                "c": {"id": "c", "status": "fixed", "suppressed": False},
            },
            "scan_history": [],
        }
        report = compute_trend(state)
        self.assertEqual(len(report.points), 1)
        point = report.points[0]
        self.assertEqual(
            point,
            TrendPoint(
                scan_number=1,
                timestamp="2026-12-10T10:00:00Z",
                strict_score=81.5,
                objective_score=84.0,
                overall_score=82.75,
                open_count=1,
            ),
        )
        self.assertEqual(report.strict_delta, 0.0)
        self.assertEqual(report.velocity_per_scan, 0.0)
        self.assertFalse(report.regressed)

    def test_multi_scan_improvement_velocity_and_alternate_keys(self) -> None:
        state = {
            "scan_history": [
                {
                    "scanned_at": "2026-12-01T00:00:00Z",
                    "strict": 70.0,
                    "objective": 72.0,
                    "overall": 71.0,
                    "open": 10,
                },
                {
                    "timestamp": "2026-12-02T00:00:00Z",
                    "strict_score": 76.0,
                    "objective_score": 78.0,
                    "overall_score": 77.0,
                    "open_count": 7,
                },
                {
                    "timestamp": "2026-12-03T00:00:00Z",
                    "strict_score": 82.0,
                    "objective_score": 84.0,
                    "overall_score": 83.0,
                    "open": 4,
                },
            ]
        }
        report = compute_trend(state, window=10)
        self.assertEqual(len(report.points), 3)
        self.assertAlmostEqual(report.strict_delta, 12.0)
        self.assertAlmostEqual(report.objective_delta, 12.0)
        self.assertEqual(report.open_delta, -6)
        self.assertAlmostEqual(report.velocity_per_scan, 6.0)
        self.assertFalse(report.regressed)

    def test_skips_none_score_history_rows_without_false_regression(self) -> None:
        state = {
            "scan_history": [
                {
                    "timestamp": "2026-12-01T00:00:00Z",
                    "strict_score": 85.0,
                    "objective_score": 86.0,
                    "overall_score": 85.5,
                    "open": 3,
                },
                {
                    "timestamp": "2026-12-02T00:00:00Z",
                    "strict_score": None,
                    "objective_score": None,
                    "overall_score": None,
                    "open": 3,
                },
                {
                    "timestamp": "2026-12-03T00:00:00Z",
                    "strict_score": 86.5,
                    "objective_score": 87.5,
                    "overall_score": 87.0,
                    "open": 2,
                },
            ]
        }
        report = compute_trend(state, window=10)
        self.assertEqual(len(report.points), 2)
        self.assertAlmostEqual(report.strict_delta, 1.5)
        self.assertAlmostEqual(report.objective_delta, 1.5)
        self.assertEqual(report.open_delta, -1)
        self.assertFalse(report.regressed)

    def test_over_20_scans_does_not_duplicate_matching_latest_snapshot(self) -> None:
        history = [
            {
                "timestamp": f"2026-12-{idx:02d}T00:00:00Z",
                "strict_score": 70.0 + idx * 0.5,
                "objective_score": 72.0 + idx * 0.5,
                "overall_score": 71.0 + idx * 0.5,
                "open": 25 - idx,
            }
            for idx in range(6, 26)  # 20 capped entries for scans 6..25
        ]
        latest = history[-1]
        state = {
            "scan_count": 25,
            "last_scan": latest["timestamp"],
            "strict_score": latest["strict_score"],
            "objective_score": latest["objective_score"],
            "overall_score": latest["overall_score"],
            "stats": {"open": latest["open"]},
            "scan_history": history,
        }
        report = compute_trend(state, window=25)
        self.assertEqual(len(report.points), 20)
        self.assertEqual(
            [point.scan_number for point in report.points],
            list(range(6, 26)),
        )
        self.assertEqual(report.points[-1].timestamp, latest["timestamp"])
        self.assertAlmostEqual(report.points[-1].strict_score, latest["strict_score"])

    def test_capped_history_same_timestamp_between_scans_is_not_appended(
        self,
    ) -> None:
        history = [
            {
                "timestamp": f"2026-12-{idx:02d}T00:00:00Z",
                "strict_score": 70.0 + idx * 0.5,
                "objective_score": 72.0 + idx * 0.5,
                "overall_score": 71.0 + idx * 0.5,
                "open": 25 - idx,
            }
            for idx in range(6, 26)  # 20 capped entries for scans 6..25
        ]
        latest = history[-1]
        state = {
            "scan_count": 25,
            "last_scan": latest["timestamp"],
            # Resolving findings between scans mutates scores and open count
            # while keeping the recorded scan's timestamp and number.
            "strict_score": latest["strict_score"] + 1.0,
            "objective_score": latest["objective_score"] + 1.0,
            "overall_score": latest["overall_score"] + 1.0,
            "stats": {"open": 3},
            "scan_history": history,
        }
        report = compute_trend(state, window=25)
        self.assertEqual(len(report.points), 20)
        self.assertEqual(
            [point.scan_number for point in report.points],
            list(range(6, 26)),
        )
        self.assertEqual(report.points[-1].timestamp, latest["timestamp"])
        self.assertAlmostEqual(
            report.points[-1].strict_score, latest["strict_score"]
        )
        self.assertEqual(report.open_delta, latest["open"] - history[0]["open"])

    def test_history_offset_keeps_global_position_across_malformed_row(self) -> None:
        state = {
            "scan_count": 5,
            "scan_history": [
                {
                    "timestamp": "2026-12-01T00:00:00Z",
                    "strict_score": 70.0,
                    "objective_score": 72.0,
                    "overall_score": 71.0,
                    "open": 4,
                },
                {
                    "timestamp": "2026-12-02T00:00:00Z",
                    "strict_score": None,
                    "objective_score": None,
                    "overall_score": None,
                    "open": 3,
                },
                {
                    "timestamp": "2026-12-03T00:00:00Z",
                    "strict_score": 74.0,
                    "objective_score": 76.0,
                    "overall_score": 75.0,
                    "open": 2,
                },
            ],
        }
        report = compute_trend(state)
        self.assertEqual([point.scan_number for point in report.points], [3, 5])

    def test_empty_placeholder_state_has_no_phantom_point(self) -> None:
        placeholder_states = [
            {
                "version": 7,
                "overall_score": 0,
                "objective_score": 0,
                "strict_score": 0,
                "work_items": {},
                "scan_metadata": {"source": "empty"},
            },
            {
                "version": 7,
                "overall_score": 90.0,
                "objective_score": 90.0,
                "strict_score": 90.0,
                "work_items": {},
                "scan_metadata": {"source": "empty"},
            },
            {
                "version": 7,
                "overall_score": 0,
                "objective_score": 0,
                "strict_score": 0,
                "work_items": {},
            },
        ]
        for state in placeholder_states:
            with self.subTest(state=state):
                self.assertEqual(compute_trend(state).points, ())

    def test_v7_timestamp_and_authoritative_snapshot_number(self) -> None:
        state = {
            "version": 7,
            "scan_metadata": {
                "source": "scan",
                "python": {
                    "scan_count": 3,
                    "last_scan": "2026-12-03T00:00:00Z",
                    "scan_path": ".",
                },
            },
            "strict_score": 88.0,
            "objective_score": 90.0,
            "overall_score": 89.0,
            "stats": {"open": 1},
            "work_items": {},
            "scan_history": [
                {
                    "timestamp": "2026-12-01T00:00:00Z",
                    "strict_score": 80.0,
                    "objective_score": 82.0,
                    "overall_score": 81.0,
                    "open": 4,
                },
                {
                    "timestamp": "2026-12-02T00:00:00Z",
                    "strict_score": 84.0,
                    "objective_score": 86.0,
                    "overall_score": 85.0,
                    "open": 2,
                },
            ],
        }
        report = compute_trend(state)
        self.assertEqual(len(report.points), 3)
        self.assertEqual([point.scan_number for point in report.points], [1, 2, 3])
        self.assertEqual(report.points[-1].timestamp, "2026-12-03T00:00:00Z")
        self.assertAlmostEqual(report.strict_delta, 8.0)

    def test_v7_equal_metrics_with_newer_metadata_timestamp_appends_snapshot(self) -> None:
        state = {
            "version": 7,
            "scan_metadata": {
                "source": "scan",
                "python": {
                    "scan_count": 2,
                    "last_scan": "2026-12-02T00:00:00Z",
                },
            },
            "strict_score": 85.0,
            "objective_score": 86.0,
            "overall_score": 85.5,
            "stats": {"open": 2},
            "work_items": {},
            "scan_history": [
                {
                    "timestamp": "2026-12-01T00:00:00Z",
                    "strict_score": 85.0,
                    "objective_score": 86.0,
                    "overall_score": 85.5,
                    "open": 2,
                }
            ],
        }
        report = compute_trend(state)
        self.assertEqual([point.scan_number for point in report.points], [1, 2])
        self.assertEqual(report.points[-1].timestamp, "2026-12-02T00:00:00Z")

    def test_v7_deferred_scan_uses_deferred_timestamp_and_deduplicates(self) -> None:
        state = {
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
            "strict_score": 86.0,
            "objective_score": 88.0,
            "overall_score": 87.0,
            "stats": {"open": 2},
            "work_items": {},
            "scan_history": [
                {
                    "timestamp": "2026-12-01T00:00:00Z",
                    "strict_score": 84.0,
                    "objective_score": 86.0,
                    "overall_score": 85.0,
                    "open": 3,
                },
                {
                    "timestamp": "2026-12-02T00:00:00Z",
                    "strict_score": 86.0,
                    "objective_score": 88.0,
                    "overall_score": 87.0,
                    "open": 2,
                },
            ],
        }
        report = compute_trend(state)
        self.assertEqual([point.scan_number for point in report.points], [1, 2])
        self.assertEqual(report.points[-1].timestamp, "2026-12-02T00:00:00Z")

    def test_v7_first_ever_deferred_scan_has_timestamp(self) -> None:
        state = {
            "version": 7,
            "scan_metadata": {
                "source": "scan",
                "python": {
                    "scan_count": 1,
                    "last_scan": None,
                    "deferred_scans_since_boundary": 1,
                    "last_deferred_scan": "2026-12-02T00:00:00Z",
                },
            },
            "strict_score": 86.0,
            "objective_score": 88.0,
            "overall_score": 87.0,
            "stats": {"open": 2},
            "work_items": {},
        }
        report = compute_trend(state)
        self.assertEqual(len(report.points), 1)
        self.assertEqual(report.points[0].scan_number, 1)
        self.assertEqual(report.points[0].timestamp, "2026-12-02T00:00:00Z")

    def test_mixed_explicit_and_missing_scan_numbers_stay_contiguous(self) -> None:
        base = {
            "strict_score": 80.0,
            "objective_score": 82.0,
            "overall_score": 81.0,
            "open": 3,
        }
        cases = [
            ("missing_before_explicit", [dict(base), {**base, "scan_number": 4}], [3, 4]),
            ("missing_after_explicit", [{**base, "scan_number": 3}, dict(base)], [3, 4]),
            ("sparse_explicit_pair", [{**base, "scan_number": 3}, {**base, "scan_number": 4}], [3, 4]),
        ]
        for label, history, expected in cases:
            state = {"scan_count": 10, "scan_history": history}
            with self.subTest(case=label):
                report = compute_trend(state)
                self.assertEqual([p.scan_number for p in report.points], expected)

    def test_v7_multi_language_single_scan_uses_latest_metadata_timestamp(self) -> None:
        state = {
            "version": 7,
            "scan_metadata": {
                "source": "scan",
                "python": {
                    "scan_count": 1,
                    "last_scan": "2026-12-01T00:00:00Z",
                },
                "typescript": {
                    "scan_count": 1,
                    "last_scan": "2026-12-02T00:00:00Z",
                },
            },
            "strict_score": 90.0,
            "objective_score": 91.0,
            "overall_score": 90.5,
            "work_items": {},
        }
        report = compute_trend(state)
        self.assertEqual(len(report.points), 1)
        self.assertEqual(report.points[0].scan_number, 2)
        self.assertEqual(report.points[0].timestamp, "2026-12-02T00:00:00Z")

    def test_duplicate_suppression_handles_timestamp_holes(self) -> None:
        base_metrics = {
            "strict_score": 85.0,
            "objective_score": 86.0,
            "overall_score": 85.5,
            "open": 2,
        }
        hole_cases = [
            (
                "history_timestamp_snapshot_hole",
                {**base_metrics, "timestamp": "2026-12-01T00:00:00Z"},
                {},
            ),
            (
                "history_hole_snapshot_timestamp",
                dict(base_metrics),
                {"last_scan": "2026-12-01T00:00:00Z"},
            ),
            ("both_holes", dict(base_metrics), {}),
        ]
        for label, row, extra in hole_cases:
            state = {
                "scan_count": 2,
                "strict_score": 85.0,
                "objective_score": 86.0,
                "overall_score": 85.5,
                "stats": {"open": 2},
                "scan_history": [row],
                **extra,
            }
            with self.subTest(case=label):
                report = compute_trend(state)
                self.assertEqual(len(report.points), 1)
                self.assertEqual(report.points[0].scan_number, 2)

        differing = {
            "scan_count": 2,
            "last_scan": "2026-12-02T00:00:00Z",
            "strict_score": 85.0,
            "objective_score": 86.0,
            "overall_score": 85.5,
            "stats": {"open": 2},
            "scan_history": [
                {
                    **base_metrics,
                    "timestamp": "2026-12-01T00:00:00Z",
                }
            ],
        }
        report = compute_trend(differing)
        self.assertEqual([point.scan_number for point in report.points], [1, 2])

    def test_appends_current_snapshot_when_history_lags(self) -> None:
        state = {
            "scan_count": 3,
            "last_scan": "2026-12-03T00:00:00Z",
            "strict_score": 85.0,
            "objective_score": 86.0,
            "overall_score": 85.5,
            "stats": {"open": 2},
            "scan_history": [
                {
                    "timestamp": "2026-12-01T00:00:00Z",
                    "strict_score": 80.0,
                    "objective_score": 81.0,
                    "overall_score": 80.5,
                    "open": 5,
                },
                {
                    "timestamp": "2026-12-02T00:00:00Z",
                    "strict_score": 82.5,
                    "objective_score": 83.5,
                    "overall_score": 83.0,
                    "open": 3,
                },
            ],
        }
        report = compute_trend(state)
        self.assertEqual(len(report.points), 3)
        self.assertEqual([p.scan_number for p in report.points], [1, 2, 3])
        self.assertEqual(report.points[-1].scan_number, 3)
        self.assertAlmostEqual(report.strict_delta, 5.0)
        self.assertEqual(report.open_delta, -3)
        self.assertFalse(report.regressed)

    def test_between_scans_snapshot_does_not_duplicate_the_last_scan(self) -> None:
        """A live state edited between scans is not a second scan point.

        After scan 1 the history row and the live document describe the same
        scan: same timestamp, same scan number. Resolving findings between
        scans changes only the mutable scores/open count, so appending the
        live view fabricated a duplicate scan 1 with ``open_count`` 0 next to
        the recorded N -- and ``--json`` reported a bogus ``open_delta``.
        """
        state = {
            "scan_count": 1,
            "last_scan": "2026-12-01T00:00:00Z",
            "strict_score": 90.0,
            "objective_score": 91.0,
            "overall_score": 90.5,
            "work_items": {},
            "scan_history": [
                {
                    "timestamp": "2026-12-01T00:00:00Z",
                    "strict_score": 85.0,
                    "objective_score": 86.0,
                    "overall_score": 85.5,
                    "open": 4,
                }
            ],
        }

        report = compute_trend(state)

        self.assertEqual(len(report.points), 1)
        self.assertEqual(report.points[0].scan_number, 1)
        self.assertEqual(report.points[0].open_count, 4)
        self.assertEqual(report.open_delta, 0)
        self.assertEqual(report.strict_delta, 0.0)

    def test_regression_detection_on_score_drop_and_open_increase(self) -> None:
        score_drop_state = {
            "scan_history": [
                {"timestamp": "2026-12-01", "strict_score": 90.0, "objective_score": 90.0, "overall_score": 90.0, "open": 2},
                {"timestamp": "2026-12-02", "strict_score": 89.0, "objective_score": 89.5, "overall_score": 89.2, "open": 2},
            ]
        }
        drop_report = compute_trend(score_drop_state)
        self.assertAlmostEqual(drop_report.strict_delta, -1.0)
        self.assertEqual(drop_report.open_delta, 0)
        self.assertTrue(drop_report.regressed)

        open_increase_state = {
            "scan_history": [
                {"timestamp": "2026-12-01", "strict_score": 90.0, "objective_score": 90.0, "overall_score": 90.0, "open": 2},
                {"timestamp": "2026-12-02", "strict_score": 89.8, "objective_score": 90.0, "overall_score": 89.9, "open": 3},
            ]
        }
        open_report = compute_trend(open_increase_state)
        self.assertAlmostEqual(open_report.strict_delta, -0.2)
        self.assertEqual(open_report.open_delta, 1)
        self.assertTrue(open_report.regressed)

    def test_window_slicing(self) -> None:
        history = [
            {
                "timestamp": f"2026-12-0{idx}T00:00:00Z",
                "strict_score": 60.0 + idx * 5.0,
                "objective_score": 60.0 + idx * 5.0,
                "overall_score": 60.0 + idx * 5.0,
                "open": 10 - idx,
            }
            for idx in range(1, 6)
        ]
        report = compute_trend({"scan_history": history}, window=3)
        self.assertEqual(report.window, 3)
        self.assertEqual(len(report.points), 3)
        self.assertEqual([p.scan_number for p in report.points], [3, 4, 5])
        self.assertAlmostEqual(report.strict_delta, 10.0)
        self.assertAlmostEqual(report.velocity_per_scan, 5.0)
        self.assertEqual(report.open_delta, -2)

    def test_cmd_trend_refuses_state_path_outside_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            with self.assertRaises(TargetOutsideProjectError):
                cmd_trend(argparse.Namespace(state=str(outside), window=5, json=True))

    def test_cmd_trend_json_format_json_and_text_output(self) -> None:
        fake_state = {
            "scan_history": [
                {"timestamp": "2026-12-01T00:00:00Z", "strict_score": 75.0, "objective_score": 77.0, "overall_score": 76.0, "open": 5},
                {"timestamp": "2026-12-02T00:00:00Z", "strict_score": 80.0, "objective_score": 82.0, "overall_score": 81.0, "open": 3},
            ]
        }

        buf = io.StringIO()
        with patch("amussis.app.commands.trend.command_runtime", return_value=SimpleNamespace(state=fake_state)), redirect_stdout(buf):
            cmd_trend(argparse.Namespace(window=5, json=True))
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["window"], 5)
        self.assertEqual(len(payload["points"]), 2)
        self.assertAlmostEqual(payload["strict_delta"], 5.0)
        self.assertAlmostEqual(payload["velocity_per_scan"], 5.0)
        self.assertFalse(payload["regressed"])

        fmt_buf = io.StringIO()
        with patch("amussis.app.commands.trend.command_runtime", return_value=SimpleNamespace(state=fake_state)), redirect_stdout(fmt_buf):
            cmd_trend(argparse.Namespace(window=5, json=False, format="json"))
        fmt_payload = json.loads(fmt_buf.getvalue())
        self.assertEqual(fmt_payload, payload)

        text_buf = io.StringIO()
        with patch("amussis.app.commands.trend.command_runtime", return_value=SimpleNamespace(state=fake_state)), redirect_stdout(text_buf):
            cmd_trend(argparse.Namespace(window=5, json=False))
        rendered = text_buf.getvalue()
        self.assertIn("Historical Trend", rendered)
        self.assertIn("+5.00", rendered)
        self.assertIn("Status: OK", rendered)

    def test_short_alias_snapshot_scores_without_false_regression(self) -> None:
        single_state = {
            "scan_count": 1,
            "last_scan": "2026-12-10T00:00:00Z",
            "strict": 88.0,
            "objective": 90.0,
            "overall": 89.0,
            "scan_history": [],
        }
        single_report = compute_trend(single_state)
        self.assertEqual(len(single_report.points), 1)
        self.assertAlmostEqual(single_report.points[0].strict_score, 88.0)
        self.assertAlmostEqual(single_report.points[0].objective_score, 90.0)
        self.assertAlmostEqual(single_report.points[0].overall_score, 89.0)

        lagging_state = {
            "scan_count": 2,
            "last_scan": "2026-12-11T00:00:00Z",
            "strict": 91.0,
            "objective": 92.0,
            "overall": 91.5,
            "stats": {"open": 1},
            "scan_history": [
                {
                    "timestamp": "2026-12-10T00:00:00Z",
                    "strict_score": 88.0,
                    "objective_score": 90.0,
                    "overall_score": 89.0,
                    "open": 2,
                },
            ],
        }
        lagging_report = compute_trend(lagging_state)
        self.assertEqual(len(lagging_report.points), 2)
        self.assertEqual([p.scan_number for p in lagging_report.points], [1, 2])
        self.assertAlmostEqual(lagging_report.points[-1].strict_score, 91.0)
        self.assertAlmostEqual(lagging_report.strict_delta, 3.0)
        self.assertFalse(lagging_report.regressed)

    def test_appended_snapshot_scan_number_never_decreases(self) -> None:
        state = {
            "scan_count": 6,
            "last_scan": "2026-12-06T00:00:00Z",
            "strict_score": 86.0,
            "objective_score": 88.0,
            "overall_score": 87.0,
            "stats": {"open": 1},
            "scan_history": [
                {
                    "scan_number": 5,
                    "timestamp": "2026-12-05T00:00:00Z",
                    "strict_score": 84.0,
                    "objective_score": 86.0,
                    "overall_score": 85.0,
                    "open": 2,
                },
            ],
        }
        report = compute_trend(state)
        self.assertEqual(len(report.points), 2)
        self.assertEqual([p.scan_number for p in report.points], [5, 6])

    def test_appended_snapshot_number_never_exceeds_authoritative_scan_count(self) -> None:
        state = {
            "scan_count": 2,
            "last_scan": "2026-12-06T00:00:00Z",
            "strict_score": 86.0,
            "objective_score": 88.0,
            "overall_score": 87.0,
            "stats": {"open": 1},
            "scan_history": [
                {
                    "scan_number": 5,
                    "timestamp": "2026-12-05T00:00:00Z",
                    "strict_score": 84.0,
                    "objective_score": 86.0,
                    "overall_score": 85.0,
                    "open": 2,
                },
            ],
        }
        report = compute_trend(state)
        self.assertEqual(len(report.points), 2)
        self.assertEqual(report.points[-1].scan_number, 2)
        self.assertLessEqual(report.points[-1].scan_number, 2)

    def test_cmd_trend_empty_placeholder_prints_no_scan_history(self) -> None:
        placeholder = {
            "version": 7,
            "overall_score": 0,
            "objective_score": 0,
            "strict_score": 0,
            "work_items": {},
            "scan_metadata": {"source": "empty"},
        }
        buf = io.StringIO()
        with patch("amussis.app.commands.trend.command_runtime", return_value=SimpleNamespace(state=placeholder)), redirect_stdout(buf):
            cmd_trend(argparse.Namespace(window=5, json=True))
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["points"], [])

        text_buf = io.StringIO()
        with patch("amussis.app.commands.trend.command_runtime", return_value=SimpleNamespace(state=placeholder)), redirect_stdout(text_buf):
            cmd_trend(argparse.Namespace(window=5, json=False))
        self.assertIn("No scan history available.", text_buf.getvalue())

    def test_cmd_trend_window_zero_clamps_to_one(self) -> None:
        fake_state = {
            "scan_history": [
                {"timestamp": "2026-12-01T00:00:00Z", "strict_score": 75.0, "objective_score": 77.0, "overall_score": 76.0, "open": 5},
                {"timestamp": "2026-12-02T00:00:00Z", "strict_score": 80.0, "objective_score": 82.0, "overall_score": 81.0, "open": 3},
            ]
        }
        buf = io.StringIO()
        with patch("amussis.app.commands.trend.command_runtime", return_value=SimpleNamespace(state=fake_state)), redirect_stdout(buf):
            cmd_trend(argparse.Namespace(window=0, json=True))
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["window"], 1)
        self.assertEqual(len(payload["points"]), 1)


if __name__ == "__main__":
    unittest.main()
