"""Operator-scoped review anchor key file outside the scanned repository.

Provides an ergonomic, persistent alternative to exporting
``AMUSSIS_REVIEW_ANCHOR_KEY`` on every shell session while preserving the
exact same adversarial trust boundary as :mod:`amussis.base.config.operator`:

* The key file lives beside the operator config at
  ``<operator_config_dir>/review_anchor.key`` (never inside the scanned repo).
* Reads and writes both refuse any path resolving inside the scanned project
  or its enclosing git repository.
* New keys are generated with ``secrets.token_hex(32)`` (64 hex chars, 256 bits)
  and written atomically with ``0o600`` permissions.
* The key is never injected into ``os.environ`` and therefore cannot leak to
  spawned child tools.
"""

from __future__ import annotations

import contextlib
import logging
import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .operator import (
    OPERATOR_CONFIG_ENV,
    OperatorConfigInTreeError,
    operator_config_in_project,
    operator_config_path,
)
from .operator_paths import _default_operator_config_path

logger = logging.getLogger(__name__)

REVIEW_ANCHOR_KEY_FILENAME = "review_anchor.key"
MIN_REVIEW_ANCHOR_KEY_LENGTH = 32
_IN_TREE_READ_WARNED: set[str] = set()

__all__ = [
    "AnchorKeyInitResult",
    "MIN_REVIEW_ANCHOR_KEY_LENGTH",
    "REVIEW_ANCHOR_KEY_FILENAME",
    "clear_anchor_key_warning_cache_for_tests",
    "init_review_anchor_key",
    "operator_anchor_key_path",
    "read_operator_anchor_key",
]


@dataclass(frozen=True)
class AnchorKeyInitResult:
    """Outcome of :func:`init_review_anchor_key` (never carries key material)."""

    path: Path
    created: bool
    overwritten: bool = False


def clear_anchor_key_warning_cache_for_tests() -> None:
    """Reset the in-tree read warning deduplication set."""
    _IN_TREE_READ_WARNED.clear()


def _operator_config_dir(config_path: Path | None = None) -> Path:
    """Return the operator config directory for *config_path*.

    ``AMUSSIS_OPERATOR_CONFIG`` normally names a file (``.../config.json``),
    whose parent is the operator config directory. If a caller points it at an
    existing directory, use that directory directly.
    """
    cfg = (config_path or operator_config_path()).expanduser().resolve()
    if cfg.is_dir():
        return cfg
    return cfg.parent


def operator_anchor_key_path(config_path: Path | None = None) -> Path:
    """Return the resolved path to ``<operator_config_dir>/review_anchor.key``."""
    return (_operator_config_dir(config_path) / REVIEW_ANCHOR_KEY_FILENAME).resolve()


def _in_tree_key_refusal(key_path: Path) -> OperatorConfigInTreeError:
    default_dir = _default_operator_config_path().parent
    return OperatorConfigInTreeError(
        f"refusing to write review anchor key to {key_path}: it is inside the "
        f"scanned tree, so the repository could read or forge it. Point "
        f"{OPERATOR_CONFIG_ENV} outside the project, or unset it to use "
        f"{default_dir / REVIEW_ANCHOR_KEY_FILENAME}."
    )


def _is_in_project(cfg: Path, key_path: Path) -> bool:
    return operator_config_in_project(key_path) or operator_config_in_project(cfg)


def init_review_anchor_key(
    *,
    force: bool = False,
    config_path: Path | None = None,
) -> AnchorKeyInitResult:
    """Create ``<operator_config_dir>/review_anchor.key`` with ``0o600`` mode.

    Refuses to write inside the scanned project tree. Does not overwrite an
    existing key file unless *force* is True.
    """
    cfg = (config_path or operator_config_path()).expanduser().resolve()
    key_path = operator_anchor_key_path(cfg)
    if _is_in_project(cfg, key_path):
        raise _in_tree_key_refusal(key_path)

    existed = key_path.exists()
    if existed and not force:
        return AnchorKeyInitResult(path=key_path, created=False, overwritten=False)

    key_path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{REVIEW_ANCHOR_KEY_FILENAME}.",
        suffix=".tmp",
        dir=str(key_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, key_path)
        if os.name != "nt":
            os.chmod(key_path, 0o600)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise

    return AnchorKeyInitResult(path=key_path, created=True, overwritten=existed)


def read_operator_anchor_key(config_path: Path | None = None) -> bytes | None:
    """Read the operator review anchor key file, or ``None`` if absent/unusable.

    Refuses any key file resolving inside the scanned project tree so a
    repository can never supply its own HMAC anchor.
    """
    cfg = (config_path or operator_config_path()).expanduser().resolve()
    key_path = operator_anchor_key_path(cfg)
    if _is_in_project(cfg, key_path):
        cache_key = str(key_path)
        if cache_key not in _IN_TREE_READ_WARNED:
            _IN_TREE_READ_WARNED.add(cache_key)
            logger.warning(
                "Ignoring review anchor key at %s: it resolves inside the "
                "scanned project tree. Move %s outside the repository.",
                key_path,
                OPERATOR_CONFIG_ENV,
            )
        return None
    if not key_path.is_file():
        return None
    try:
        value = key_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Could not read review anchor key at %s (%s).", key_path, exc)
        return None
    if len(value) < MIN_REVIEW_ANCHOR_KEY_LENGTH:
        return None
    return value.encode()
