"""Tests for the opt-in SQLite WAL state backend and compact JSON mode."""

from __future__ import annotations

import contextlib
import gc
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from amussis.base.exception_sets import StateStorageCorruptError
from amussis.engine._state.persistence import load_state, save_state
from amussis.engine._state.schema import empty_state
from amussis.engine._state.sqlite_store import (
    SCHEMA_VERSION,
    STATE_DB_FILENAME,
    export_sqlite_to_json,
    is_compact_json_enabled,
    is_sqlite_backend_enabled,
    load_state_sqlite,
    migrate_json_to_sqlite,
    query_work_items_sqlite,
    save_state_sqlite,
    state_db_path,
)


def _sample_state() -> dict[str, object]:
    """Build a realistic multi-key state dictionary exercising all JSON types."""
    return {
        "version": 5,
        "created": "2026-12-01T00:00:00+00:00",
        "last_scan": "2026-12-18T01:23:45+00:00",
        "scan_count": 7,
        "overall_score": 88.45,
        "objective_score": 91.2,
        "strict_score": 84.0,
        "verified_strict_score": 82.75,
        "active_flags": {"strict": True, "dry_run": False, "override": None},
        "tags": ["python", "engine", "state"],
        "nested": {"deep": [{"k": 1, "v": [True, False, None, 3.14]}]},
        "work_items": {
            "unused::amussis/engine/foo.py::bar": {
                "id": "unused::amussis/engine/foo.py::bar",
                "status": "open",
                "detector": "unused",
                "file": "amussis/engine/foo.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Unused helper bar",
                "detail": {"line": 42, "exported": False, "note": None},
            },
            "smells::amussis/engine/baz.py::fn": {
                "id": "smells::amussis/engine/baz.py::fn",
                "status": "fixed",
                "detector": "smells",
                "file": "amussis/engine/baz.py",
                "tier": 2,
                "confidence": "medium",
                "summary": "Long function fn",
                "detail": {"lines": [10, 20, 30], "ratio": 0.75},
            },
            "unused::amussis/cli/main.py::run": {
                "id": "unused::amussis/cli/main.py::run",
                "status": "open",
                "detector": "unused",
                "file": "amussis/cli/main.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Unused variable in run",
                "detail": {"line": 99, "suppressed": False},
            },
        },
        "scan_history": [
            {
                "timestamp": "2026-12-10T10:00:00+00:00",
                "overall_score": 80.0,
                "open_count": 12,
                "verified": False,
            },
            {
                "timestamp": "2026-12-18T01:23:45+00:00",
                "overall_score": 88.45,
                "open_count": 2,
                "verified": True,
            },
        ],
        "dimension_scores": {
            "File health": {
                "score": 92.5,
                "strict_score": 89.0,
                "checks": 40,
                "issues": 1,
            },
            "Code quality": {
                "score": 84.4,
                "strict_score": 79.0,
                "checks": 120,
                "issues": 2,
            },
        },
    }


class TestSQLiteStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        self.state_dir = self.root / ".amussis"
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        gc.collect()
        self._tmpdir.cleanup()

    def test_env_flag_helpers_and_db_path(self) -> None:
        state_json = self.state_dir / "state.json"
        self.assertEqual(state_db_path(state_json), self.state_dir / STATE_DB_FILENAME)

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(is_sqlite_backend_enabled())
            self.assertFalse(is_compact_json_enabled())

        with mock.patch.dict(
            os.environ,
            {"AMUSSIS_STATE_BACKEND": " SQLITE ", "AMUSSIS_COMPACT_STATE": "yes"},
            clear=True,
        ):
            self.assertTrue(is_sqlite_backend_enabled())
            self.assertTrue(is_compact_json_enabled())

        with mock.patch.dict(
            os.environ,
            {"AMUSSIS_STATE_BACKEND": "json", "AMUSSIS_COMPACT_STATE": "0"},
            clear=True,
        ):
            self.assertFalse(is_sqlite_backend_enabled())
            self.assertFalse(is_compact_json_enabled())

    def test_lossless_round_trip_and_wal_pragmas(self) -> None:
        db_path = self.state_dir / "nested" / STATE_DB_FILENAME
        original = _sample_state()

        save_state_sqlite(db_path, original)
        loaded = load_state_sqlite(db_path)
        self.assertEqual(loaded, original)

        # Verify exact Python scalar types survived (bool vs int, float, None).
        self.assertIs(loaded["active_flags"]["strict"], True)
        self.assertIs(loaded["active_flags"]["dry_run"], False)
        self.assertIsNone(loaded["active_flags"]["override"])
        self.assertIs(type(loaded["scan_count"]), int)
        self.assertIs(type(loaded["overall_score"]), float)

        # Verify WAL mode, schema version, and indexes.
        with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
            journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            user_version = conn.execute("PRAGMA user_version").fetchone()[0]
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
        self.assertEqual(journal_mode.lower(), "wal")
        self.assertEqual(user_version, SCHEMA_VERSION)
        self.assertTrue(
            {
                "idx_work_items_status",
                "idx_work_items_detector",
                "idx_work_items_file",
            }.issubset(indexes)
        )

    def test_query_work_items_filters_and_uses_indexes(self) -> None:
        db_path = self.state_dir / STATE_DB_FILENAME
        save_state_sqlite(db_path, _sample_state())

        open_items = query_work_items_sqlite(db_path, status="open")
        self.assertEqual(
            [item["id"] for item in open_items],
            [
                "unused::amussis/engine/foo.py::bar",
                "unused::amussis/cli/main.py::run",
            ],
        )

        smell_items = query_work_items_sqlite(db_path, detector="smells")
        self.assertEqual(
            [item["id"] for item in smell_items],
            ["smells::amussis/engine/baz.py::fn"],
        )

        engine_items = query_work_items_sqlite(db_path, file_prefix="amussis/engine/")
        self.assertEqual(
            [item["id"] for item in engine_items],
            [
                "unused::amussis/engine/foo.py::bar",
                "smells::amussis/engine/baz.py::fn",
            ],
        )

        combined = query_work_items_sqlite(
            db_path,
            status="open",
            detector="unused",
            file_prefix="amussis/engine/",
        )
        self.assertEqual(
            [item["id"] for item in combined],
            ["unused::amussis/engine/foo.py::bar"],
        )

        # Verify SQLite query planner uses the indexes for status, detector, and file prefix.
        with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
            plan_status = " ".join(
                row[3]
                for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT payload_json FROM work_items WHERE status = ?",
                    ("open",),
                )
            )
            plan_detector = " ".join(
                row[3]
                for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT payload_json FROM work_items WHERE detector = ?",
                    ("unused",),
                )
            )
            plan_file = " ".join(
                row[3]
                for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT payload_json FROM work_items "
                    "WHERE file >= ? AND file < ?",
                    ("amussis/engine/", "amussis/engine0"),
                )
            )
        self.assertIn("idx_work_items_status", plan_status)
        self.assertIn("idx_work_items_detector", plan_detector)
        self.assertIn("idx_work_items_file", plan_file)

    def test_migrate_json_to_sqlite_and_export_compact_and_pretty(self) -> None:
        json_path = self.state_dir / "state.json"
        original = _sample_state()
        json_path.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")

        db_path = migrate_json_to_sqlite(json_path)
        self.assertEqual(db_path, self.state_dir / STATE_DB_FILENAME)
        self.assertEqual(load_state_sqlite(db_path), original)

        pretty_out = export_sqlite_to_json(
            db_path, self.state_dir / "pretty.json", compact=False
        )
        compact_out = export_sqlite_to_json(
            db_path, self.state_dir / "compact.json", compact=True
        )

        pretty_text = pretty_out.read_text(encoding="utf-8")
        compact_text = compact_out.read_text(encoding="utf-8")
        self.assertEqual(json.loads(pretty_text), original)
        self.assertEqual(json.loads(compact_text), original)
        self.assertLess(len(compact_text), len(pretty_text))
        self.assertEqual(compact_text.count("\n"), 1)

    def test_end_to_end_save_and_load_with_sqlite_and_compact_env(self) -> None:
        pretty_path = self.state_dir / "pretty-state.json"
        compact_path = self.state_dir / "state.json"

        state = empty_state()
        for i in range(25):
            item_id = f"unused::amussis/pkg/mod_{i}.py::sym_{i}"
            state["work_items"][item_id] = {
                "id": item_id,
                "detector": "unused",
                "file": f"amussis/pkg/mod_{i}.py",
                "tier": 1,
                "confidence": "high",
                "summary": f"Unused symbol sym_{i}",
                "status": "open",
                "detail": {"line": i + 1, "category": "imports"},
            }

        # Default mode: pretty-printed JSON only, no state.db created.
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AMUSSIS_STATE_BACKEND", None)
            os.environ.pop("AMUSSIS_COMPACT_STATE", None)
            save_state(state, pretty_path)
            self.assertTrue(pretty_path.exists())
            self.assertFalse(state_db_path(pretty_path).exists())

        # Opt-in SQLite + compact JSON mode.
        with mock.patch.dict(
            os.environ,
            {"AMUSSIS_STATE_BACKEND": "sqlite", "AMUSSIS_COMPACT_STATE": "1"},
            clear=False,
        ):
            save_state(state, compact_path)
            db_path = state_db_path(compact_path)
            self.assertTrue(compact_path.exists())
            self.assertTrue(db_path.exists())

            pretty_size = pretty_path.stat().st_size
            compact_size = compact_path.stat().st_size
            self.assertLess(compact_size, int(pretty_size * 0.8))

            # Loading with SQLite enabled reads from state.db even if state.json is removed.
            compact_path.unlink()
            reloaded = load_state(compact_path)
            self.assertEqual(len(reloaded["work_items"]), 25)
            self.assertIn("unused::amussis/pkg/mod_0.py::sym_0", reloaded["work_items"])

            # Falling back to state.json when state.db does not exist yet.
            db_path.unlink()
            fallback_loaded = load_state(pretty_path)
            self.assertEqual(len(fallback_loaded["work_items"]), 25)


    def test_empty_state_lossless_round_trip(self) -> None:
        db_path = self.state_dir / STATE_DB_FILENAME
        original = empty_state()
        self.assertNotIn("scan_history", original)
        self.assertNotIn("dimension_scores", original)

        save_state_sqlite(db_path, original)
        loaded = load_state_sqlite(db_path)
        self.assertEqual(loaded, original)
        self.assertNotIn("scan_history", loaded)
        self.assertNotIn("dimension_scores", loaded)
        self.assertNotIn("__amussis_present_tables__", loaded)
        self.assertNotIn("__amussis_content_sha256__", loaded)

    def test_read_only_db_load_and_query(self) -> None:
        db_path = self.state_dir / STATE_DB_FILENAME
        original = _sample_state()
        save_state_sqlite(db_path, original)

        # Checkpoint WAL and make state.db read-only.
        with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db_path.chmod(0o444)
        try:
            loaded = load_state_sqlite(db_path)
            self.assertEqual(loaded, original)
            items = query_work_items_sqlite(db_path, status="open")
            self.assertEqual(len(items), 2)
        finally:
            db_path.chmod(0o644)

    def test_write_connection_uses_full_sync_and_guards_nan_and_max_codepoint(self) -> None:
        from amussis.engine._state import sqlite_store

        db_path = self.state_dir / STATE_DB_FILENAME
        probe_path = self.state_dir / "pragma-probe.db"
        with contextlib.closing(sqlite_store._open_connection(probe_path, read_only=False)) as conn:
            sync_mode = conn.execute("PRAGMA synchronous").fetchone()[0]
        # PRAGMA synchronous = FULL corresponds to integer 2 in SQLite.
        self.assertEqual(sync_mode, 2)
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(f"{probe_path}{suffix}").unlink(missing_ok=True)

        # Non-finite floats are rejected by _as_optional_float and allow_nan=False.
        self.assertIsNone(sqlite_store._as_optional_float(float("nan")))
        self.assertIsNone(sqlite_store._as_optional_float(float("inf")))
        self.assertIsNone(sqlite_store._as_optional_float(float("-inf")))
        with self.assertRaises(ValueError):
            save_state_sqlite(db_path, {"bad": float("nan")})

        # file_prefix ending with U+10FFFF must not raise ValueError.
        state = _sample_state()
        state["work_items"]["max::item"] = {
            "id": "max::item",
            "status": "open",
            "detector": "unused",
            "file": "a\U0010ffff/file.py",
        }
        state["work_items"]["allmax::item"] = {
            "id": "allmax::item",
            "status": "open",
            "detector": "unused",
            "file": "\U0010ffff/file.py",
        }
        save_state_sqlite(db_path, state)
        matched_a = query_work_items_sqlite(db_path, file_prefix="a\U0010ffff")
        self.assertEqual([item["id"] for item in matched_a], ["max::item"])
        matched_all = query_work_items_sqlite(db_path, file_prefix="\U0010ffff")
        self.assertEqual([item["id"] for item in matched_all], ["allmax::item"])

    def test_dual_write_split_brain_and_json_override_cleanup(self) -> None:
        from amussis.engine._state import persistence_io

        state_json = self.state_dir / "state.json"
        db_path = state_db_path(state_json)
        initial = _sample_state()

        with mock.patch.dict(os.environ, {"AMUSSIS_STATE_BACKEND": "sqlite"}, clear=False):
            save_state(initial, state_json)
            original_json_text = state_json.read_text(encoding="utf-8")

            # If save_state_sqlite fails, state.json must NOT be updated.
            mutated = _sample_state()
            mutated["scan_count"] = 99
            with mock.patch(
                "amussis.engine._state.sqlite_store.save_state_sqlite",
                side_effect=sqlite3.OperationalError("disk full"),
            ):
                with self.assertRaises(sqlite3.OperationalError):
                    save_state(mutated, state_json)
            self.assertEqual(state_json.read_text(encoding="utf-8"), original_json_text)

            # Corrupt state.db with no state.json fails closed (never JSON-fallback).
            state_json.unlink()
            db_path.write_bytes(b"corrupt sqlite bytes")
            before_count = len(list(self.state_dir.glob("state.db.corrupt.*")))
            with self.assertRaises(StateStorageCorruptError):
                persistence_io._load_state_raw(state_json, lambda p: {})
            self.assertEqual(
                len(list(self.state_dir.glob("state.db.corrupt.*"))), before_count
            )

        # Forcing AMUSSIS_STATE_BACKEND=json on save must PRESERVE state.db.
        with mock.patch.dict(os.environ, {"AMUSSIS_STATE_BACKEND": "json"}, clear=False):
            db_bytes = db_path.read_bytes()
            save_state(initial, state_json)
            self.assertTrue(state_json.exists())
            self.assertTrue(db_path.exists())
            self.assertEqual(db_path.read_bytes(), db_bytes)

    def test_corrupt_sqlite_db_quarantined_and_write_recovers(self) -> None:
        from amussis.engine._state import persistence_io

        state_json = self.state_dir / "state.json"
        db_path = state_db_path(state_json)
        wal_path = Path(f"{db_path}-wal")
        shm_path = Path(f"{db_path}-shm")
        initial = _sample_state()

        # An owned database whose pages are damaged (header intact) plus its
        # sidecars: save_state quarantines and retries cleanly.
        save_state_sqlite(db_path, initial)
        with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.exists():
                sidecar.unlink()
        raw = bytearray(db_path.read_bytes())
        raw[4096:] = b"\xAB" * (len(raw) - 4096)
        db_path.write_bytes(bytes(raw))
        wal_path.write_bytes(b"corrupt wal")
        shm_path.write_bytes(b"corrupt shm")

        with mock.patch.dict(os.environ, {"AMUSSIS_STATE_BACKEND": "sqlite"}, clear=False):
            save_state(initial, state_json)
            quarantined = list(self.state_dir.glob("state.db.corrupt.*"))
            # The corrupt owned primary is preserved under the quarantine name;
            # invalid sidecars are discarded by SQLite itself on open.
            self.assertTrue(
                any(p.name.count("-wal") == 0 and p.name.count("-shm") == 0 for p in quarantined)
            )
            self.assertFalse(db_path.with_name("state.db-wal").exists())

            reloaded = load_state_sqlite(db_path)
            self.assertEqual(len(reloaded["work_items"]), len(initial["work_items"]))
            self.assertIn("unused::amussis/engine/foo.py::bar", reloaded["work_items"])

            # Corrupt state.db on read fails closed; JSON mirror is never a fallback.
            db_path.write_bytes(b"corrupt on read")
            before_count = len(list(self.state_dir.glob("state.db.corrupt.*")))
            with self.assertRaises(StateStorageCorruptError):
                load_state(state_json)
            after_count = len(list(self.state_dir.glob("state.db.corrupt.*")))
            self.assertEqual(after_count, before_count)
            self.assertTrue(db_path.exists())

        # _dumps_state must reject non-finite floats in both pretty and compact modes.
        with mock.patch.dict(os.environ, {"AMUSSIS_COMPACT_STATE": "0"}, clear=False):
            with self.assertRaises(ValueError):
                persistence_io._dumps_state({"bad": float("nan")}, default=str)
        with mock.patch.dict(os.environ, {"AMUSSIS_COMPACT_STATE": "1"}, clear=False):
            with self.assertRaises(ValueError):
                persistence_io._dumps_state({"bad": float("inf")}, default=str)

    def test_query_work_items_surrogate_boundary_0xd7ff(self) -> None:
        db_path = self.state_dir / STATE_DB_FILENAME
        state = _sample_state()
        state["work_items"]["surrogate_edge::a"] = {
            "id": "surrogate_edge::a",
            "status": "open",
            "detector": "unused",
            "file": "pkg/\ud7ff/a.py",
        }
        state["work_items"]["surrogate_edge::b"] = {
            "id": "surrogate_edge::b",
            "status": "open",
            "detector": "unused",
            "file": "pkg/\ue000/b.py",
        }
        save_state_sqlite(db_path, state)
        matched = query_work_items_sqlite(db_path, file_prefix="pkg/\ud7ff")
        self.assertEqual([item["id"] for item in matched], ["surrogate_edge::a"])

if __name__ == "__main__":
    unittest.main()
