"""Tests for amussis state command (migrate, stats, verify) and auto-detection."""

from __future__ import annotations

import argparse
import contextlib
import gc
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from amussis.app.commands.state_cmd import cmd_state
from amussis.base.exception_sets import CommandError, EXIT_FAILURE, EXIT_USAGE
from amussis.state_io import empty_state, load_state, save_state, state_db_path


def _populate_state() -> dict[str, object]:
    state = empty_state()
    state["scan_count"] = 3
    state["work_items"] = {
        "unused::pkg/a.py::foo": {
            "id": "unused::pkg/a.py::foo",
            "status": "open",
            "detector": "unused",
            "file": "pkg/a.py",
            "tier": 1,
            "confidence": "high",
            "summary": "Unused foo",
            "detail": {"line": 10},
        },
        "smells::pkg/b.py::bar": {
            "id": "smells::pkg/b.py::bar",
            "status": "fixed",
            "detector": "smells",
            "file": "pkg/b.py",
            "tier": 2,
            "confidence": "medium",
            "summary": "Long bar",
            "detail": {"line": 20},
        },
    }
    state["scan_history"] = [
        {"timestamp": "2026-12-10T00:00:00+00:00", "overall_score": 82.0},
        {"timestamp": "2026-12-18T00:00:00+00:00", "overall_score": 91.5},
    ]
    state["dimension_scores"] = {
        "File health": {"score": 95.0, "strict_score": 90.0},
        "Code quality": {"score": 88.0, "strict_score": 84.0},
    }
    return state



def _corrupt_owned_db(db_path: Path, state: dict[str, object]) -> None:
    """Write an owned database then scramble its pages, keeping the header."""
    from amussis.engine._state.sqlite_store import save_state_sqlite
    import sqlite3

    save_state_sqlite(db_path, state)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()
    raw = bytearray(db_path.read_bytes())
    raw[4096:] = b"\xAB" * (len(raw) - 4096)
    db_path.write_bytes(bytes(raw))


class TestCmdState(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name).resolve()
        self.state_dir = self.root / ".amussis"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_json = self.state_dir / "state.json"
        self.state_db = state_db_path(self.state_json)

    def tearDown(self) -> None:
        gc.collect()
        self._tmpdir.cleanup()

    def _run_cmd(self, **kwargs: object) -> str:
        args = argparse.Namespace(state=str(self.state_json), **kwargs)
        buf = io.StringIO()
        with (
            mock.patch(
                "amussis.app.commands.helpers.state.get_project_root",
                return_value=self.root,
            ),
            contextlib.redirect_stdout(buf),
        ):
            cmd_state(args)
        return buf.getvalue()

    def test_migrate_to_sqlite_and_auto_detect_without_env_var(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            os.environ.pop("AMUSSIS_COMPACT_STATE", None)

            initial = _populate_state()
            save_state(initial, self.state_json)
            self.assertTrue(self.state_json.exists())
            self.assertFalse(self.state_db.exists())

            out = self._run_cmd(state_action="migrate", to="sqlite", compact=False)
            self.assertIn("Migrated", out)
            self.assertIn("Size:", out)
            self.assertTrue(self.state_db.exists())

            # Remove state.json: load_state must auto-detect state.db with no env var.
            self.state_json.unlink()
            reloaded = load_state(self.state_json)
            self.assertEqual(len(reloaded["work_items"]), 2)
            self.assertIn("unused::pkg/a.py::foo", reloaded["work_items"])

            # Mutate and save_state with no env var: state.db must stay updated.
            reloaded["work_items"]["unused::pkg/c.py::baz"] = {
                "id": "unused::pkg/c.py::baz",
                "status": "open",
                "detector": "unused",
                "file": "pkg/c.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Unused baz",
                "detail": {"line": 30},
            }
            save_state(reloaded, self.state_json)
            self.state_json.unlink()
            reloaded_again = load_state(self.state_json)
            self.assertEqual(len(reloaded_again["work_items"]), 3)
            self.assertIn("unused::pkg/c.py::baz", reloaded_again["work_items"])

            # Explicit AMUSSIS_STATE_BACKEND=json overrides auto-detection.
            with mock.patch.dict(os.environ, {"AMUSSIS_STATE_BACKEND": "json"}):
                # state.json is absent, so forcing JSON returns empty state.
                forced_json = load_state(self.state_json)
                self.assertEqual(len(forced_json["work_items"]), 0)

    def test_stats_json_and_verify(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            save_state(_populate_state(), self.state_json)

            # Before migration: backend is json, verify passes.
            stats_before = json.loads(self._run_cmd(state_action="stats", json=True))
            self.assertEqual(stats_before["backend"], "json")
            self.assertEqual(stats_before["work_item_count"], 2)
            self.assertEqual(stats_before["scan_history_count"], 2)
            self.assertEqual(stats_before["dimension_score_count"], 2)
            self.assertGreater(stats_before["state_json_bytes"], 0)
            self.assertEqual(stats_before["state_db_bytes"], 0)

            verify_json_out = self._run_cmd(state_action="verify")
            self.assertIn("OK:", verify_json_out)

            # After migration: backend auto-detects sqlite, verify checks integrity.
            self._run_cmd(state_action="migrate", to="sqlite", compact=False)
            stats_after = json.loads(self._run_cmd(state_action="stats", json=True))
            self.assertEqual(stats_after["backend"], "sqlite")
            self.assertGreater(stats_after["state_db_bytes"], 0)
            self.assertEqual(stats_after["work_item_count"], 2)
            self.assertEqual(stats_after["scan_history_count"], 2)
            self.assertEqual(stats_after["dimension_score_count"], 2)

            verify_db_out = self._run_cmd(state_action="verify")
            self.assertIn("PRAGMA integrity_check=ok", verify_db_out)

    def test_verify_detects_corruption_and_mismatch(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            save_state(_populate_state(), self.state_json)
            self._run_cmd(state_action="migrate", to="sqlite", compact=False)

            # Corrupt owned state.db -> verify exits 1 (CommandError with EXIT_FAILURE).
            _corrupt_owned_db(self.state_db, _populate_state())
            with self.assertRaises(CommandError) as ctx:
                self._run_cmd(state_action="verify")
            self.assertEqual(ctx.exception.exit_code, EXIT_FAILURE)

    def test_migrate_to_json_compact(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            save_state(_populate_state(), self.state_json)
            pretty_size = self.state_json.stat().st_size

            self._run_cmd(state_action="migrate", to="sqlite", compact=False)
            out = self._run_cmd(state_action="migrate", to="json", compact=True)
            self.assertIn("compact JSON", out)
            self.assertIn("Size:", out)
            self.assertIn("AMUSSIS_STATE_BACKEND=json", out)
            self.assertIn("preserved on disk", out)

            compact_text = self.state_json.read_text(encoding="utf-8")
            self.assertEqual(compact_text.count("\n"), 1)
            self.assertLess(len(compact_text), pretty_size)
            self.assertEqual(len(json.loads(compact_text)["work_items"]), 2)

            # Verify passes after exporting compact JSON from state.db.
            self._run_cmd(state_action="verify")

    def test_unknown_action_raises_usage_error(self) -> None:
        with self.assertRaises(CommandError) as ctx:
            self._run_cmd(state_action="unknown")
        self.assertEqual(ctx.exception.exit_code, EXIT_USAGE)


    def test_verify_passes_after_migrate_and_subsequent_save_state(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            save_state(_populate_state(), self.state_json)
            self._run_cmd(state_action="migrate", to="sqlite", compact=False)

            # Subsequent save_state updates state.db; even if state.json is stale,
            # default `state verify` checks the active SQLite state and passes.
            state = load_state(self.state_json)
            state["scan_count"] = 42
            save_state(state, self.state_json)
            # Simulate a stale/divergent state.json file on disk.
            stale = _populate_state()
            stale["scan_count"] = 1
            self.state_json.write_text(json.dumps(stale) + "\n", encoding="utf-8")

            verify_out = self._run_cmd(state_action="verify")
            self.assertIn("PRAGMA integrity_check=ok", verify_out)

            # Explicit --compare-json detects the divergence between state.db and state.json.
            with self.assertRaises(CommandError) as ctx:
                self._run_cmd(state_action="verify", compare_json=True)
            self.assertEqual(ctx.exception.exit_code, EXIT_FAILURE)

    def test_format_savings_and_stats_format_json(self) -> None:
        from amussis.app.commands.state_cmd import _format_savings

        self.assertEqual(
            _format_savings(1000, 400),
            "1,000 B -> 400 B (-600 B, -60.0%)",
        )
        self.assertEqual(
            _format_savings(400, 1000),
            "400 B -> 1,000 B (+600 B, +150.0%)",
        )

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            save_state(_populate_state(), self.state_json)
            out = self._run_cmd(state_action="stats", format="json")
            parsed = json.loads(out)
            self.assertEqual(parsed["backend"], "json")
            self.assertEqual(parsed["work_item_count"], 2)

    def test_corrupt_json_and_sqlite_raise_clean_command_error(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)

            # Invalid UTF-8 bytes in state.json -> CommandError on verify and migrate.
            self.state_json.write_bytes(b"\xff\xfe\x00bad")
            with self.assertRaises(CommandError) as ctx1:
                self._run_cmd(state_action="verify")
            self.assertEqual(ctx1.exception.exit_code, EXIT_FAILURE)

            with self.assertRaises(CommandError) as ctx2:
                self._run_cmd(state_action="migrate", to="sqlite", compact=False)
            self.assertEqual(ctx2.exception.exit_code, EXIT_FAILURE)

            # Invalid JSON syntax -> CommandError.
            self.state_json.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(CommandError) as ctx3:
                self._run_cmd(state_action="migrate", to="sqlite", compact=False)
            self.assertEqual(ctx3.exception.exit_code, EXIT_FAILURE)

            # Corrupt SQLite -> CommandError on migrate --to json.
            self.state_db.write_bytes(b"not a valid sqlite database")
            with self.assertRaises(CommandError) as ctx4:
                self._run_cmd(state_action="migrate", to="json", compact=False)
            self.assertEqual(ctx4.exception.exit_code, EXIT_FAILURE)

    def test_stats_corrupt_state_raises_command_error_and_absent_forced_json(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)

            # Corrupt state.json -> stats raises CommandError.
            self.state_json.write_text("{broken json", encoding="utf-8")
            with self.assertRaises(CommandError) as ctx_json:
                self._run_cmd(state_action="stats")
            self.assertEqual(ctx_json.exception.exit_code, EXIT_FAILURE)

            # Corrupt owned state.db -> stats raises CommandError without
            # deleting or rewriting the database.
            self.state_json.unlink()
            _corrupt_owned_db(self.state_db, _populate_state())
            corrupt_bytes = self.state_db.read_bytes()
            with self.assertRaises(CommandError) as ctx_db:
                self._run_cmd(state_action="stats")
            self.assertEqual(ctx_db.exception.exit_code, EXIT_FAILURE)
            self.assertEqual(self.state_db.read_bytes(), corrupt_bytes)
            self.assertTrue(self.state_db.exists())

        # Forced AMUSSIS_STATE_BACKEND=json with absent state.json must not crash.
        with mock.patch.dict(os.environ, {"AMUSSIS_STATE_BACKEND": "json"}, clear=False):
            stats = json.loads(self._run_cmd(state_action="stats", json=True))
            self.assertEqual(stats["backend"], "json")
            self.assertFalse(stats["state_json_exists"])
            self.assertTrue(stats["state_db_exists"])
            self.assertEqual(stats["work_item_count"], 0)

    def test_verify_compare_json_symmetric_in_json_backend(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            save_state(_populate_state(), self.state_json)
            self._run_cmd(state_action="migrate", to="sqlite", compact=False)

        # Diverge state.json from state.db while forcing JSON backend.
        diverged = _populate_state()
        diverged["scan_count"] = 777
        self.state_json.write_text(json.dumps(diverged) + "\n", encoding="utf-8")

        with mock.patch.dict(os.environ, {"AMUSSIS_STATE_BACKEND": "json"}, clear=False):
            # Default verify (without --compare-json) verifies state.json only and passes.
            verify_out = self._run_cmd(state_action="verify")
            self.assertIn("OK:", verify_out)

            # Explicit --compare-json compares against state.db and detects mismatch.
            with self.assertRaises(CommandError) as ctx_mismatch:
                self._run_cmd(state_action="verify", compare_json=True)
            self.assertEqual(ctx_mismatch.exception.exit_code, EXIT_FAILURE)

            # With state.db absent, --compare-json is a usage error (exit 2).
            self.state_db.unlink()
            with self.assertRaises(CommandError) as ctx_missing:
                self._run_cmd(state_action="verify", compare_json=True)
            self.assertEqual(ctx_missing.exception.exit_code, EXIT_USAGE)

if __name__ == "__main__":
    unittest.main()
