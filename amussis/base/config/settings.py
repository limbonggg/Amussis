"""Project config writes and value setters (.amussis/config.json)."""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any

from .certification_policy import validate_certification_policy
from .operator import OPERATOR_SCOPE_KEYS
from .paths import _default_config_file
from .schema import (
    CONFIG_SCHEMA,
    MAX_TARGET_STRICT_SCORE,
    MIN_TARGET_STRICT_SCORE,
    _coerce_target_strict_score,
)
from amussis.base.discovery.file_paths import atomic_write_bytes, safe_write_text

logger = logging.getLogger(__name__)


def save_config(config: dict, path: Path | None = None) -> None:
    """Save project config to disk atomically.

    Operator-scoped keys are stripped before writing: persisting them would put
    the value back inside the scanned tree, where it is ignored on the next load
    -- a silent no-op that looks like it worked.
    """
    p = path or _default_config_file()
    payload = {k: v for k, v in config.items() if k not in OPERATOR_SCOPE_KEYS}
    if p.exists():
        backup = p.with_suffix(".json.bak")
        try:
            atomic_write_bytes(backup, p.read_bytes())
        except OSError as backup_ex:
            logger.debug(
                "Failed to create config backup %s: %s",
                backup,
                backup_ex,
            )
    safe_write_text(p, json.dumps(payload, indent=2) + "\n")


def add_ignore_pattern(config: dict, pattern: str) -> None:
    """Append a pattern to the ignore list (deduplicates)."""
    ignores = config.setdefault("ignore", [])
    if pattern not in ignores:
        ignores.append(pattern)


def add_exclude_pattern(config: dict, pattern: str) -> None:
    """Append a pattern to the exclude list (deduplicates)."""
    excludes = config.setdefault("exclude", [])
    if pattern not in excludes:
        excludes.append(pattern)


def set_ignore_metadata(
    config: dict,
    pattern: str,
    *,
    note: str,
    added_at: str,
    fingerprints: list[str] | None = None,
) -> None:
    """Record note + timestamp for an ignore pattern."""
    meta = config.setdefault("ignore_metadata", {})
    if not isinstance(meta, dict):
        meta = {}
        config["ignore_metadata"] = meta
    entry: dict[str, Any] = {"note": note, "added_at": added_at}
    if fingerprints:
        entry["fingerprints"] = sorted(set(fingerprints))
    meta[pattern] = entry


def _validate_badge_path(raw: str) -> str:
    """Require badge_path to point to a filename (root or nested path)."""
    value = raw.strip()
    path = Path(value)
    if (
        not value
        or value.endswith(("/", "\\"))
        or path.name in {"", ".", ".."}
    ):
        raise ValueError(
            "Expected file path for badge_path "
            f"(example: scorecard.png or assets/scorecard.png), got: {raw}"
        )
    return value


_INT_VALUE_EXPECTATION = (
    "Expected a non-negative integer for {key} (or 'never'), got: {raw}"
)


def _set_int_config_value(config: dict, key: str, raw: str) -> None:
    if raw.strip().lower() == "never":
        config[key] = 0
        return
    try:
        parsed = int(raw)
    except ValueError:
        raise ValueError(_INT_VALUE_EXPECTATION.format(key=key, raw=raw)) from None
    if parsed < 0:
        raise ValueError(_INT_VALUE_EXPECTATION.format(key=key, raw=raw))
    if key != "target_strict_score":
        config[key] = parsed
        return
    target_strict_score, target_valid = _coerce_target_strict_score(parsed)
    if not target_valid:
        raise ValueError(
            f"Expected integer {MIN_TARGET_STRICT_SCORE}-{MAX_TARGET_STRICT_SCORE} "
            f"for {key}, got: {target_strict_score}"
        )
    config[key] = target_strict_score


def _set_bool_config_value(config: dict, key: str, raw: str) -> None:
    normalized = raw.lower()
    if normalized in ("true", "1", "yes"):
        config[key] = True
        return
    if normalized in ("false", "0", "no"):
        config[key] = False
        return
    raise ValueError(f"Expected true/false for {key}, got: {raw}")


def _set_str_config_value(config: dict, key: str, raw: str) -> None:
    if key == "badge_path":
        config[key] = _validate_badge_path(raw)
        return
    if key == "certification_policy":
        config[key] = validate_certification_policy(raw)
        return
    config[key] = raw


def _set_list_config_value(config: dict, key: str, raw: str) -> None:
    config.setdefault(key, [])
    if raw not in config[key]:
        config[key].append(raw)


_SCHEMA_SETTERS = {
    int: _set_int_config_value,
    bool: _set_bool_config_value,
    str: _set_str_config_value,
    list: _set_list_config_value,
}


def set_config_value(config: dict, key: str, raw: str) -> None:
    """Parse and set a config value from a raw string.

    Handles special cases:
    - "never" → 0 for age keys
    - "true"/"false" for bools
    """
    if key not in CONFIG_SCHEMA:
        raise KeyError(f"Unknown config key: {key}")

    schema = CONFIG_SCHEMA[key]
    setter = _SCHEMA_SETTERS.get(schema.type)
    if setter is not None:
        setter(config, key, raw)
        return
    if schema.type is dict:
        raise ValueError(f"Cannot set dict key '{key}' via CLI — use subcommands")
    config[key] = raw


def unset_config_value(config: dict, key: str) -> None:
    """Reset a config key to its default value."""
    if key not in CONFIG_SCHEMA:
        raise KeyError(f"Unknown config key: {key}")
    config[key] = copy.deepcopy(CONFIG_SCHEMA[key].default)


__all__ = [
    "add_exclude_pattern",
    "add_ignore_pattern",
    "save_config",
    "set_config_value",
    "set_ignore_metadata",
    "unset_config_value",
]
