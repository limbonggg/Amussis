"""Direct coverage for config migration helpers."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import amussis.base.config.migration as migration_mod
from amussis.app.commands.helpers.command_runtime import (
    strip_embedded_state_config,
)
from amussis.engine._state.persistence import mutate_state
from amussis.engine._state.schema import empty_state


def test_merge_config_value_deduplicates_lists_and_keeps_existing_dict_keys() -> None:
    config = {
        "ignore": ["a"],
        "zone_overrides": {"keep.py": "script"},
    }
    migration_mod._merge_config_value(config, "ignore", ["a", "b"])
    migration_mod._merge_config_value(
        config,
        "zone_overrides",
        {"keep.py": "vendor", "new.py": "test"},
    )

    assert config["ignore"] == ["a", "b"]
    assert config["zone_overrides"]["keep.py"] == "script"
    assert config["zone_overrides"]["new.py"] == "test"


def test_load_state_file_payload_rejects_non_dict_payloads(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps(["not", "a", "dict"]))

    assert migration_mod._load_state_file_payload(path) is None


def test_load_state_file_payload_skips_deeply_nested_state(tmp_path: Path) -> None:
    """Deep nesting raises ``RecursionError``, which must read as unreadable."""
    path = tmp_path / "state.json"
    path.write_text("[" * 200_000 + "]" * 200_000)

    assert migration_mod._load_state_file_payload(path) is None


def test_migrate_from_state_files_migrates_project_keys_and_refuses_operator_keys(
    tmp_path: Path,
) -> None:
    """Legacy migration carries project-scoped keys but refuses operator-scoped ones.

    ``ignore``/``exclude`` decide what the tool does, so a scanned repository's
    value is never authority: merging them would carry the choice into
    config.json only for ``save_config`` to strip it back out, silently losing a
    legacy suppression the operator never reviewed. They are refused with a
    warning instead.
    """
    config_path = tmp_path / "config.json"
    state_file = tmp_path / "state-python.json"
    state_file.write_text(
        json.dumps(
            {
                "version": 1,
                "config": {
                    "ignore": ["smells::*"],
                    "exclude": ["dist"],
                    "review_max_age_days": 14,
                    "unknown_key": "drop-me",
                },
                "issues": {},
            }
        )
    )

    captured: list[tuple[dict, Path]] = []

    def _save_config(config: dict, path: Path) -> None:
        captured.append((dict(config), path))

    result = migration_mod._migrate_from_state_files(
        config_path,
        save_config_fn=_save_config,
        strip_config_fn=strip_embedded_state_config,
    )

    assert "ignore" not in result
    assert "exclude" not in result
    assert result["review_max_age_days"] == 14
    assert "unknown_key" not in result
    assert captured and captured[0][1] == config_path

    rewritten = json.loads(state_file.read_text())
    assert "config" not in rewritten


def test_migrate_from_state_files_returns_empty_when_state_dir_missing(tmp_path: Path) -> None:
    config_path = tmp_path / "missing-dir" / "config.json"

    assert migration_mod._migrate_from_state_files(config_path) == {}


def test_migration_without_a_strip_function_leaves_the_embedded_block(
    tmp_path: Path,
) -> None:
    """Base migration never rewrites a state file unlocked.

    Without a caller-supplied locked strip door, the migrated embedded
    ``config`` block stays in the state file for the next locked strip.
    """
    config_path = tmp_path / "config.json"
    state_file = tmp_path / "state-python.json"
    state_file.write_text(
        json.dumps({"config": {"review_max_age_days": 7}, "work_items": {}})
    )

    result = migration_mod._migrate_from_state_files(
        config_path,
        save_config_fn=lambda _config, _path: None,
    )

    assert result["review_max_age_days"] == 7
    assert json.loads(state_file.read_text())["config"] == {
        "review_max_age_days": 7
    }


def test_plain_load_first_then_locked_load_strips_the_leftover_block(
    tmp_path: Path,
) -> None:
    """A plain load creates config.json; a later locked load still strips.

    Migration only runs while ``config.json`` is missing, so a plain
    ``load_config`` (from a layer that cannot supply the locked strip
    door) leaves the embedded block behind — the next strip-enabled
    load must remove that leftover instead of never seeing it again.
    """
    from amussis.base.config import load_config

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    config_path = state_dir / "config.json"
    state_path = state_dir / "state.json"
    doc = empty_state()
    doc["config"] = {"review_max_age_days": 7}
    state_path.write_text(json.dumps(doc))

    plain = load_config(config_path)
    assert plain["review_max_age_days"] == 7
    assert config_path.exists()
    assert json.loads(state_path.read_text())["config"] == {
        "review_max_age_days": 7
    }

    locked = load_config(
        config_path, strip_config_fn=strip_embedded_state_config
    )

    assert locked["review_max_age_days"] == 7
    assert "config" not in json.loads(state_path.read_text())
    assert json.loads(config_path.read_text())["review_max_age_days"] == 7


def test_strip_embedded_state_config_preserves_a_concurrent_mutate_update(
    tmp_path: Path,
) -> None:
    """The strip takes the state lock, so a concurrent update survives it.

    A concurrent ``mutate_state`` holds the lock while it writes its
    marker; the strip must wait for that lock instead of rewriting a
    snapshot read before the marker landed.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    doc = empty_state()
    doc["config"] = {"review_max_age_days": 7}
    state_path.write_text(json.dumps(doc))

    started = threading.Event()
    release = threading.Event()
    strip_done = threading.Event()

    def concurrent_update() -> None:
        def mark(state: dict) -> None:
            state["tool_version"] = "concurrent-marker"
            started.set()
            release.wait(timeout=10)

        mutate_state(mark, state_path)

    def strip() -> None:
        strip_embedded_state_config(state_path)
        strip_done.set()

    writer = threading.Thread(target=concurrent_update, daemon=True)
    stripper = threading.Thread(target=strip, daemon=True)
    writer.start()
    assert started.wait(timeout=10)
    stripper.start()
    # The writer holds the state lock, so the strip cannot finish yet.
    assert not strip_done.wait(timeout=0.5)
    release.set()
    writer.join(timeout=10)
    stripper.join(timeout=10)
    assert not writer.is_alive()
    assert not stripper.is_alive()

    final = json.loads(state_path.read_text())
    assert "config" not in final
    assert final["tool_version"] == "concurrent-marker"
