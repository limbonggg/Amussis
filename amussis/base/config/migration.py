"""State-file to config.json migration helpers."""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable
from pathlib import Path

from .schema import CONFIG_SCHEMA
from .operator import OPERATOR_SCOPE_KEYS
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS
from amussis.base.discovery.backup_rotation import read_document_text
from amussis.base.output.fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

_state_payload_cache: dict[str, tuple[int, int, dict | None]] = {}


def _merge_list_values(target: list, value: list) -> None:
    for item in value:
        if item not in target:
            target.append(item)


def _merge_dict_values(target: dict, value: dict) -> None:
    for dk, dv in value.items():
        if dk not in target:
            target[dk] = copy.deepcopy(dv)


def _merge_config_value(config: dict, key: str, value: object) -> None:
    """Merge a config value into the target dict."""
    if key not in config:
        config[key] = copy.deepcopy(value)
        return
    existing = config[key]
    if isinstance(value, list) and isinstance(existing, list):
        _merge_list_values(existing, value)
        return
    if isinstance(value, dict) and isinstance(existing, dict):
        _merge_dict_values(existing, value)


def _load_state_file_payload(path: Path) -> dict | None:
    try:
        payload = json.loads(read_document_text(path))
    except JSON_PARSE_EXCEPTIONS as exc:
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
        if key in OPERATOR_SCOPE_KEYS:
            logger.warning(
                "Ignoring operator-scoped key %r in legacy state file config: "
                "it is not migrated. Set it deliberately with the attested "
                "command if you reviewed it.",
                key,
            )
            continue
        _merge_config_value(config, key, value)


def _migrate_single_state_file(config: dict, path: Path) -> bool:
    state_data = _load_state_file_payload_cached(path)
    if state_data is None:
        return False
    old_config = state_data.get("config")
    if not isinstance(old_config, dict) or not old_config:
        return False

    _merge_legacy_state_config(config, old_config)
    return True


def _state_files_beside(config_path: Path) -> list[Path]:
    state_dir = config_path.parent
    if not state_dir.exists():
        return []
    return sorted(state_dir.glob("state-*.json"), key=lambda p: p.name) + sorted(
        state_dir.glob("state.json"), key=lambda p: p.name
    )


def _strip_embedded_config_from_state_files(
    config_path: Path, strip_config_fn: Callable[[Path], None]
) -> None:
    """Strip leftover embedded ``config`` blocks after a plain migration.

    A plain ``load_config`` (no strip door registered by its layer) can
    create ``config.json`` while leaving the blocks in the state files,
    and migration only runs while ``config.json`` is missing — so a
    later strip-enabled load must clean the leftovers itself instead of
    assuming the first migration stripped them.  This is a peek only:
    the rewrite happens in *strip_config_fn* (the locked door).
    """
    for sf in _state_files_beside(config_path):
        state_data = _load_state_file_payload_cached(sf)
        if state_data is None:
            continue
        embedded = state_data.get("config")
        if isinstance(embedded, dict) and embedded:
            try:
                strip_config_fn(sf)
            except OSError as exc:
                log_best_effort_failure(
                    logger, f"strip migrated config from {sf}", exc
                )


def _migrate_from_state_files(
    config_path: Path,
    *,
    save_config_fn=None,
    strip_config_fn: Callable[[Path], None] | None = None,
) -> dict:
    """Migrate config keys from the state files into config.json.

    Reads state["config"] from the legacy per-language files and then
    ``state.json``, merges them (first writer wins scalars; lists union,
    dicts fill missing keys), writes config.json, and strips "config" from
    every migrated file through *strip_config_fn* when the caller supplies
    one.  Stripping is deferred until after a successful save so that a
    save failure leaves the source state files intact.  This module never
    rewrites a state file itself: the strip is a locked read-modify-write,
    and the lock door lives above this layer, so the app-layer caller
    supplies it (command setup passes the ``mutate_state`` door).  Without
    a strip function the embedded block stays in the state file, and a
    later load that does supply one removes the leftover even though
    ``config.json`` now exists (see
    :func:`_strip_embedded_config_from_state_files`).

    This runs at config load -- possibly BEFORE the state load door that
    would consolidate the legacy siblings -- so the sibling glob stays:
    without it, a config-first boot migrates only the single document and
    a sibling whose config lives nowhere else rotates away unread.  The
    state-first ordering is covered by the load-side consolidation, which
    absorbs embedded ``config`` dicts (target-first, operator-scoped keys
    dropped) into the single document before rotating a source; after
    that rotation this glob finds only ``state.json`` and both doors agree.
    """
    config: dict = {}
    state_files = _state_files_beside(config_path)
    if not state_files:
        return config
    migrated_files = _migrate_state_files(config, state_files)
    if not migrated_files or not config or save_config_fn is None:
        return config
    if _save_migrated_config(config, config_path, save_config_fn):
        if strip_config_fn is not None:
            _strip_migrated_files(migrated_files, strip_config_fn)
    return config


def _migrate_state_files(config: dict, state_files: list[Path]) -> list[Path]:
    migrated_files: list[Path] = []
    for sf in state_files:
        if _migrate_single_state_file(config, sf):
            migrated_files.append(sf)
    return migrated_files


def _save_migrated_config(
    config: dict,
    config_path: Path,
    save_config_fn: Callable[[dict, Path], object],
) -> bool:
    try:
        save_config_fn(config, config_path)
    except OSError as exc:
        log_best_effort_failure(
            logger, f"save migrated config to {config_path}", exc
        )
        return False
    return True


def _strip_migrated_files(
    migrated_files: list[Path],
    strip_config_fn: Callable[[Path], None],
) -> None:
    for sf in migrated_files:
        try:
            strip_config_fn(sf)
        except OSError as exc:
            log_best_effort_failure(
                logger,
                f"strip migrated config from {sf}",
                exc,
            )


__all__ = ["_migrate_from_state_files"]
