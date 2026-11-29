"""State-file to config.json migration helpers."""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path

from .schema import CONFIG_SCHEMA
from .operator import OPERATOR_SCOPE_KEYS
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.output.fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

# State files are re-read on every ``load_config`` call while a scan runs, yet
# most are unchanged between those calls. Cache each file's parsed payload keyed
# by (path, mtime_ns, size) so an unchanged state file is parsed once per scan
# instead of once per load_config. One entry per path bounds memory; a rewrite
# changes mtime/size and forces a fresh parse. Payloads are only read by the
# migration probe (``state.get("config")``), never mutated, so sharing the parsed
# object is safe.
_state_payload_cache: dict[str, tuple[int, int, dict | None]] = {}

def _merge_config_value(config: dict, key: str, value: object) -> None:
    """Merge a config value into the target dict."""
    if key not in config:
        config[key] = copy.deepcopy(value)
        return
    if isinstance(value, list) and isinstance(config[key], list):
        for item in value:
            if item not in config[key]:
                config[key].append(item)
        return
    if isinstance(value, dict) and isinstance(config[key], dict):
        for dk, dv in value.items():
            if dk not in config[key]:
                config[key][dk] = copy.deepcopy(dv)
        return


def _load_state_file_payload(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        logger.debug("Skipping unreadable state file %s: %s", path, exc)
        return None
    if isinstance(payload, dict):
        return payload
    return None


def _load_state_file_payload_cached(path: Path) -> dict | None:
    """Load a state file payload, memoized by (path, mtime_ns, size).

    Falls back to an uncached read when the file cannot be stat'ed, preserving
    the original error handling for unreadable files.
    """
    try:
        stat = path.stat()
        mtime_ns, size = stat.st_mtime_ns, stat.st_size
    except OSError:
        return _load_state_file_payload(path)
    key = str(path)
    cached = _state_payload_cache.get(key)
    if cached is not None and cached[0] == mtime_ns and cached[1] == size:
        return cached[2]
    payload = _load_state_file_payload(path)
    _state_payload_cache[key] = (mtime_ns, size, payload)
    return payload


def _merge_legacy_state_config(config: dict, old_config: dict) -> None:
    for key, value in old_config.items():
        if key not in CONFIG_SCHEMA:
            continue
        # Operator-scoped keys decide what the tool does, so a scanned
        # repository's value is never authority -- merging it here would carry
        # the repository's choice into config.json only for `save_config` to
        # strip it back out, silently destroying a legacy suppression/exclude
        # the operator never reviewed. Refuse them like the rest of the trust
        # model does and say so, once per key.
        if key in OPERATOR_SCOPE_KEYS:
            logger.warning(
                "Ignoring operator-scoped key %r in legacy state file config: "
                "it is not migrated. Set it deliberately with the attested "
                "command if you reviewed it.",
                key,
            )
            continue
        _merge_config_value(config, key, value)


def _strip_config_from_state_file(path: Path, state_data: dict) -> None:
    if "config" not in state_data:
        return
    del state_data["config"]
    try:
        safe_write_text(path, json.dumps(state_data, indent=2) + "\n")
    except OSError as exc:
        log_best_effort_failure(
            logger,
            f"rewrite state file {path} after config migration",
            exc,
        )


def _migrate_single_state_file(config: dict, path: Path) -> bool:
    state_data = _load_state_file_payload_cached(path)
    if state_data is None:
        return False
    old_config = state_data.get("config")
    if not isinstance(old_config, dict) or not old_config:
        return False

    _merge_legacy_state_config(config, old_config)
    return True


def _migrate_from_state_files(config_path: Path, *, save_config_fn=None) -> dict:
    """Migrate config keys from state-*.json files into config.json.

    Reads state["config"] from all state files, merges them (union for
    lists, merge for dicts), writes config.json, and strips "config" from
    the state files.  Stripping is deferred until after a successful save
    so that a save failure leaves the source state files intact.
    """
    config: dict = {}
    state_dir = config_path.parent
    if not state_dir.exists():
        return config

    state_files = sorted(state_dir.glob("state-*.json"), key=lambda p: p.name) + sorted(
        state_dir.glob("state.json"), key=lambda p: p.name
    )
    migrated_any = False
    migrated_files: list[Path] = []
    for sf in state_files:
        if _migrate_single_state_file(config, sf):
            migrated_any = True
            migrated_files.append(sf)

    if migrated_any and config and save_config_fn is not None:
        try:
            save_config_fn(config, config_path)
        except OSError as exc:
            log_best_effort_failure(
                logger, f"save migrated config to {config_path}", exc
            )
        else:
            for sf in migrated_files:
                state_data = _load_state_file_payload(sf)
                if state_data is None:
                    continue
                _strip_config_from_state_file(sf, state_data)

    return config


__all__ = ["_migrate_from_state_files"]
