"""Legacy per-language state files remain a config-migration source.

Both doors carry an embedded ``config`` across an upgrade, in whichever
order they first run. The config load migrates from every state file it
can still see (config-first boot: the siblings are stripped in place once
migrated). The load-side consolidation absorbs each source's embedded
``config`` into the single document (target-first) before rotating it away
(state-first boot), and a later config load migrates that absorbed block.
Skipping the sibling glob would strand a legacy-only config in a rotated
``.bak``; skipping the absorb would lose the state-first ordering instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import amussis.base.config.migration as migration_mod


def _run_migration(config_path: Path) -> dict:
    saved: dict = {}

    def _save(config: dict, path: Path) -> None:
        saved.update(config)
        saved["_path"] = path

    from amussis.app.commands.helpers.command_runtime import (
        strip_embedded_state_config,
    )

    result = migration_mod._migrate_from_state_files(
        config_path,
        save_config_fn=_save,
        strip_config_fn=strip_embedded_state_config,
    )
    assert saved.get("_path") == config_path
    return result


def test_state_first_consolidation_absorbs_then_config_load_migrates(
    tmp_path: Path,
) -> None:
    """The state-first ordering: absorbed config migrates from the single doc.

    A sibling consolidates before any config load: its embedded config
    must already live in ``state.json`` (absorbed target-first), and the
    config migration then finds it there -- the rotated ``.bak`` carries
    no settings that only the consolidation door could see.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(
        json.dumps(
            {
                "version": 5,
                "scan_metadata": {
                    "python": {
                        "scan_count": 1,
                        "last_scan": "2026-01-01T00:00:00+00:00",
                        "scan_path": "src",
                    }
                },
                "work_items": {},
                "config": {"review_batch_max_files": 20},
            }
        ),
        encoding="utf-8",
    )
    (state_dir / "state-rust.json").write_text(
        json.dumps(
            {
                "version": 4,
                "scan_count": 2,
                "last_scan": "2026-01-02T00:00:00+00:00",
                "work_items": {},
                "config": {"review_max_age_days": 7},
            }
        ),
        encoding="utf-8",
    )

    from amussis.engine._state.persistence import load_state

    load_state(state_dir / "state.json")

    absorbed = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    assert absorbed["config"]["review_max_age_days"] == 7
    assert absorbed["config"]["review_batch_max_files"] == 20
    assert not (state_dir / "state-rust.json").exists()

    result = _run_migration(state_dir / "config.json")

    assert result["review_max_age_days"] == 7
    assert result["review_batch_max_files"] == 20
    stripped = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    assert "config" not in stripped


def test_legacy_only_embedded_config_migrates_and_strips(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    legacy = tmp_path / "state-python.json"
    legacy.write_text(
        json.dumps({"config": {"review_max_age_days": 7}, "work_items": {}}),
        encoding="utf-8",
    )

    result = _run_migration(config_path)

    assert result["review_max_age_days"] == 7
    assert "config" not in json.loads(legacy.read_text(encoding="utf-8"))


def test_legacy_config_survives_an_empty_single_doc(tmp_path: Path) -> None:
    """An empty consolidated ``state.json`` must not shadow the legacy carrier."""
    config_path = tmp_path / "config.json"
    legacy = tmp_path / "state-python.json"
    legacy.write_text(
        json.dumps({"config": {"review_max_age_days": 7}, "work_items": {}}),
        encoding="utf-8",
    )
    (tmp_path / "state.json").write_text(
        json.dumps({"config": {}, "work_items": {}}), encoding="utf-8"
    )

    result = _run_migration(config_path)

    assert result["review_max_age_days"] == 7
