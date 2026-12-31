"""CLI regression tests for ``amussis state`` storage diagnostics and migration.

These drive the real CLI in a hermetic temp project (no repository state
touched). They cover diagnostics on corrupt/foreign/future databases, symlink
refusal exit code, migration conflict/--force backups, reserved-key refusal,
and huge-int/lone-surrogate round-trips without tracebacks.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.base.exception_sets import EXIT_USAGE
from amussis.engine._state.schema import empty_state
from amussis.engine._state.sqlite_store import (
    load_state_sqlite,
    migrate_json_to_sqlite,
    save_state_sqlite,
    state_db_path,
)
from amussis.tests._hermetic_state import child_sandbox_env

REPO_ROOT = Path(__file__).resolve().parents[3]


def _state(scan_count: int = 3) -> dict[str, object]:
    state = json.loads(json.dumps(empty_state()))
    state["scan_count"] = scan_count
    items = state["work_items"]
    assert isinstance(items, dict)
    items.update(
        {
            "unused::pkg/a.py::foo": {
                "id": "unused::pkg/a.py::foo",
                "status": "open",
                "detector": "unused",
                "file": "pkg/a.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Unused foo",
            }
        }
    )
    state["issues"] = items
    return state


def _write_json(path: Path, state: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, ensure_ascii=True) + "\n"
    path.write_text(payload, encoding="utf-8")


def _run_cli(
    tmp_path: Path, root: Path, *args: str, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        **child_sandbox_env(),
        "AMUSSIS_ROOT": str(root),
        "AMUSSIS_OPERATOR_CONFIG": str(tmp_path / "operator-config.json"),
        "NO_COLOR": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for key in ("AMUSSIS_STATE_BACKEND", "AMUSSIS_COMPACT_STATE"):
        env.pop(key, None)
    return subprocess.run(
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )


def _no_traceback(result: subprocess.CompletedProcess[str]) -> None:
    combined = result.stdout + result.stderr
    assert "Traceback (most recent call last)" not in combined, combined


def test_cli_state_stats_leaves_foreign_state_db_untouched_for_custom_state(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    data_json = state_dir / "data.json"
    _write_json(data_json, _state())
    foreign_state_db = state_dir / "state.db"
    foreign_bytes = b"unrelated foreign state.db bytes"
    foreign_state_db.write_bytes(foreign_bytes)

    result = _run_cli(
        tmp_path,
        root,
        "state",
        "stats",
        "--json",
        "--state",
        str(data_json),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    _no_traceback(result)
    payload = json.loads(result.stdout)
    assert payload["backend"] == "json"
    assert payload["state_db_exists"] is False
    assert Path(payload["state_db"]) == state_dir / "data.db"
    assert payload["work_item_count"] == 1
    assert not (state_dir / "data.db").exists()
    assert foreign_state_db.exists()
    assert foreign_state_db.read_bytes() == foreign_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_cli_rejects_state_db_basename_as_state_path(tmp_path: Path) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    raw_state_db = state_dir / "state.db"
    raw_bytes = b"raw state.db bytes that must remain"
    raw_state_db.write_bytes(raw_bytes)

    result = _run_cli(
        tmp_path,
        root,
        "state",
        "verify",
        "--state",
        str(raw_state_db),
    )

    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    _no_traceback(result)
    assert raw_state_db.exists()
    assert raw_state_db.read_bytes() == raw_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))
    assert not list(state_dir.glob("state.db.bak"))


def test_cli_state_verify_and_stats_fail_closed_on_corrupt_sqlite(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    json_bytes = state_json.read_bytes()
    db_path = state_db_path(state_json)
    # A provably owned database whose pages are corrupt (header intact).
    save_state_sqlite(db_path, _state())
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()
    raw = bytearray(db_path.read_bytes())
    raw[4096:] = b"\xAB" * (len(raw) - 4096)
    db_path.write_bytes(bytes(raw))
    corrupt_bytes = db_path.read_bytes()

    verify = _run_cli(tmp_path, root, "state", "verify")
    assert verify.returncode != 0, verify.stdout + verify.stderr
    assert "OK:" not in verify.stdout
    _no_traceback(verify)
    assert db_path.exists()
    assert db_path.read_bytes() == corrupt_bytes
    assert state_json.read_bytes() == json_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))

    compare = _run_cli(tmp_path, root, "state", "verify", "--compare-json")
    assert compare.returncode != 0, compare.stdout + compare.stderr
    assert "OK:" not in compare.stdout
    _no_traceback(compare)
    assert db_path.exists()
    assert db_path.read_bytes() == corrupt_bytes
    assert state_json.read_bytes() == json_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))

    stats = _run_cli(tmp_path, root, "state", "stats", "--json")
    assert stats.returncode != 0, stats.stdout + stats.stderr
    _no_traceback(stats)
    assert "Traceback" not in (stats.stdout + stats.stderr)
    assert db_path.exists()
    assert db_path.read_bytes() == corrupt_bytes
    assert state_json.read_bytes() == json_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))
    assert "state_db_exists" not in stats.stdout


def test_cli_state_ignores_headerless_state_db_and_leaves_it_untouched(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    json_bytes = state_json.read_bytes()
    db_path = state_db_path(state_json)
    foreign_bytes = b"not a sqlite database at all"
    db_path.write_bytes(foreign_bytes)

    # Auto-detection treats the headerless file as inactive: verify passes on
    # the JSON state, stats reports JSON, and the file is never touched.
    verify = _run_cli(tmp_path, root, "state", "verify")
    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert "OK:" in verify.stdout

    stats = _run_cli(tmp_path, root, "state", "stats", "--json")
    assert stats.returncode == 0, stats.stdout + stats.stderr
    payload = json.loads(stats.stdout)
    assert payload["backend"] == "json"
    assert payload["state_db_exists"] is True

    assert db_path.read_bytes() == foreign_bytes
    assert state_json.read_bytes() == json_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_cli_status_and_stats_ignore_foreign_sqlite(tmp_path: Path) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state_json = state_dir / "state.json"
    state = _state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {
        "source": "scan",
        "python": {"scan_count": 3, "last_scan": "2026-01-01T00:00:00+00:00"},
    }
    state["stats"] = {"open": 1}
    _write_json(state_json, state)
    db_path = state_db_path(state_json)
    with contextlib.closing(sqlite3.connect(str(db_path))) as connection:
        connection.execute("CREATE TABLE other_app (value TEXT)")
        connection.execute("INSERT INTO other_app VALUES ('foreign')")
        connection.commit()
    before_db = db_path.read_bytes()
    before_state = state_json.read_bytes()

    stats = _run_cli(tmp_path, root, "state", "stats", "--json")
    status = _run_cli(tmp_path, root, "status", "--json")

    assert stats.returncode == 0, stats.stdout + stats.stderr
    assert json.loads(stats.stdout)["backend"] == "json"
    assert status.returncode == 0, status.stdout + status.stderr
    assert json.loads(status.stdout)["stats"]["open"] == 1
    assert db_path.read_bytes() == before_db
    assert state_json.read_bytes() == before_state
    assert not db_path.with_name("state.db-wal").exists()
    assert not db_path.with_name("state.db-shm").exists()
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_cli_state_verify_and_stats_fail_closed_on_future_schema(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    json_bytes = state_json.read_bytes()
    db_path = state_db_path(state_json)
    save_state_sqlite(db_path, _state())
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA user_version = 99")
    db_bytes = db_path.read_bytes()

    verify = _run_cli(tmp_path, root, "state", "verify")
    assert verify.returncode != 0, verify.stdout + verify.stderr
    assert "OK:" not in verify.stdout
    _no_traceback(verify)
    assert db_path.read_bytes() == db_bytes
    assert state_json.read_bytes() == json_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))

    stats = _run_cli(tmp_path, root, "state", "stats", "--json")
    assert stats.returncode != 0, stats.stdout + stats.stderr
    _no_traceback(stats)
    assert db_path.read_bytes() == db_bytes
    assert state_json.read_bytes() == json_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 99


@pytest.mark.skipif(
    os.name == "nt",
    reason="creating symlinks needs a privilege Windows CI does not grant",
)
def test_cli_state_migrate_refuses_symlinked_db_exit3_victim_untouched(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    victim = tmp_path / "victim.sqlite"
    with contextlib.closing(sqlite3.connect(str(victim))) as conn:
        conn.executescript(
            "CREATE TABLE victim_data (value TEXT);"
            "INSERT INTO victim_data VALUES ('precious');"
        )
    victim_bytes = victim.read_bytes()

    data_json = root / "data.json"
    _write_json(data_json, _state())
    link = root / "data.db"
    link.symlink_to(victim)

    result = _run_cli(
        tmp_path,
        root,
        "state",
        "migrate",
        "--to",
        "sqlite",
        "--state",
        str(data_json),
    )

    assert result.returncode == 3, result.stdout + result.stderr
    _no_traceback(result)
    assert link.is_symlink()
    assert victim.exists()
    assert victim.read_bytes() == victim_bytes
    with contextlib.closing(
        sqlite3.connect(f"{victim.as_uri()}?mode=ro", uri=True)
    ) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert tables == {"victim_data"}
        assert conn.execute("SELECT value FROM victim_data").fetchall() == [
            ("precious",)
        ]


def test_cli_state_migrate_conflict_exit_usage_then_force_backs_up_db(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state_json = state_dir / "state.json"
    state_a = _state(scan_count=111)
    _write_json(state_json, state_a)
    state_b = _state(scan_count=222)
    b_json = tmp_path / "b.json"
    _write_json(b_json, state_b)
    db_path = migrate_json_to_sqlite(b_json, state_db_path(state_json))
    db_b_bytes = db_path.read_bytes()
    backup = db_path.with_name("state.db.bak")

    conflict = _run_cli(tmp_path, root, "state", "migrate", "--to", "sqlite")
    assert conflict.returncode == EXIT_USAGE, conflict.stdout + conflict.stderr
    _no_traceback(conflict)
    assert "already contains different data" in (conflict.stdout + conflict.stderr)
    assert db_path.read_bytes() == db_b_bytes
    assert not backup.exists()

    forced = _run_cli(
        tmp_path, root, "state", "migrate", "--to", "sqlite", "--force"
    )
    assert forced.returncode == 0, forced.stdout + forced.stderr
    _no_traceback(forced)
    assert "Migrated" in forced.stdout
    assert load_state_sqlite(db_path) == state_a
    assert backup.exists()
    assert load_state_sqlite(backup) == state_b


def test_cli_state_migrate_rejects_reserved_key_without_traceback(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state_json = state_dir / "state.json"
    reserved_state = _state()
    reserved_state["__amussis_content_sha256__"] = "not user data"
    _write_json(state_json, reserved_state)
    json_bytes = state_json.read_bytes()

    result = _run_cli(tmp_path, root, "state", "migrate", "--to", "sqlite")

    assert result.returncode != 0, result.stdout + result.stderr
    _no_traceback(result)
    assert "reserved" in (result.stdout + result.stderr).lower()
    assert state_json.read_bytes() == json_bytes
    assert not state_db_path(state_json).exists()
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_cli_state_roundtrip_huge_int_and_lone_surrogate_without_traceback(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state_json = state_dir / "state.json"
    huge = 10**400
    surrogate = "\ud800"
    state = _state()
    state["overall_score"] = huge
    state["strict_score"] = huge
    state["dimension_scores"] = {
        "security": {"score": huge, "strict_score": huge, "failing": 1}
    }
    item_id = f"unused::pkg/{surrogate}/a.py::fn"
    state["work_items"] = {
        item_id: {
            "id": item_id,
            "status": "open",
            "detector": "unused",
            "file": f"pkg/{surrogate}/a.py",
            "tier": 1,
            "confidence": "high",
            "summary": f"Surrogate {surrogate}",
        }
    }
    state["issues"] = state["work_items"]
    state_json.write_text(
        json.dumps(state, indent=2, ensure_ascii=True) + "\n", encoding="utf-8"
    )

    migrated = _run_cli(
        tmp_path,
        root,
        "state",
        "migrate",
        "--to",
        "sqlite",
        "--state",
        str(state_json),
    )
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    _no_traceback(migrated)
    assert (state_dir / "state.db").exists()

    verified = _run_cli(
        tmp_path,
        root,
        "state",
        "verify",
        "--compare-json",
        "--state",
        str(state_json),
    )
    assert verified.returncode == 0, verified.stdout + verified.stderr
    _no_traceback(verified)
    assert "OK:" in verified.stdout

    stats = _run_cli(
        tmp_path,
        root,
        "state",
        "stats",
        "--json",
        "--state",
        str(state_json),
    )
    assert stats.returncode == 0, stats.stdout + stats.stderr
    _no_traceback(stats)
    payload = json.loads(stats.stdout)
    assert payload["backend"] == "sqlite"
    assert payload["work_item_count"] == 1
    assert payload["dimension_score_count"] == 1

    exported = _run_cli(
        tmp_path,
        root,
        "state",
        "migrate",
        "--to",
        "json",
        "--force",
        "--state",
        str(state_json),
    )
    assert exported.returncode == 0, exported.stdout + exported.stderr
    _no_traceback(exported)
    reloaded = json.loads(state_json.read_text(encoding="utf-8"))
    assert reloaded["overall_score"] == huge
    assert reloaded["dimension_scores"]["security"]["score"] == huge
    assert reloaded["work_items"][item_id]["file"] == f"pkg/{surrogate}/a.py"
    assert reloaded["work_items"][item_id]["summary"] == f"Surrogate {surrogate}"
