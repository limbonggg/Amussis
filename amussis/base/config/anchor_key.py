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
import stat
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
MAX_REVIEW_ANCHOR_KEY_BYTES = 4096  # 4 KiB safety cap
_IN_TREE_READ_WARNED: set[str] = set()

__all__ = [
    "AnchorKeyInitResult",
    "MAX_REVIEW_ANCHOR_KEY_BYTES",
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
    repaired: bool = False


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


def _raw_anchor_key_path(config_path: Path | None = None) -> Path:
    """Return the unresolved ``<operator_config_dir>/review_anchor.key`` path."""
    return _operator_config_dir(config_path) / REVIEW_ANCHOR_KEY_FILENAME


def operator_anchor_key_path(config_path: Path | None = None) -> Path:
    """Return the resolved path to ``<operator_config_dir>/review_anchor.key``."""
    return _raw_anchor_key_path(config_path).resolve()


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


def _inspect_raw_key_path(raw_key_path: Path) -> os.stat_result | None:
    try:
        raw_st = os.lstat(raw_key_path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(raw_st.st_mode):
        raise PermissionError(
            f"Refusing to write review anchor key to symlink: {raw_key_path}"
        )
    if not stat.S_ISREG(raw_st.st_mode):
        raise PermissionError(
            "Refusing to write review anchor key to non-regular path: "
            f"{raw_key_path}"
        )
    return raw_st


def _existing_key_result(
    raw_key_path: Path, raw_st: os.stat_result, key_path: Path
) -> AnchorKeyInitResult:
    if os.name != "nt":
        mode = stat.S_IMODE(raw_st.st_mode)
        if mode & 0o077:
            os.chmod(raw_key_path, 0o600)
            return AnchorKeyInitResult(
                path=key_path,
                created=False,
                overwritten=False,
                repaired=True,
            )
    return AnchorKeyInitResult(path=key_path, created=False, overwritten=False)


def _write_temp_key(
    fd: int, tmp_path: Path, key_path: Path, token: str
) -> None:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, key_path)
    if os.name != "nt":
        os.chmod(key_path, 0o600)


def _write_new_key_file(key_path: Path) -> None:
    key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_hex(32)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{REVIEW_ANCHOR_KEY_FILENAME}.",
        suffix=".tmp",
        dir=str(key_path.parent),
    )
    tmp_path = Path(tmp_name)
    fd_owned = True
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        fd_owned = False
        _write_temp_key(fd, tmp_path, key_path, token)
    except BaseException:
        if fd_owned:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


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
    raw_key_path = _raw_anchor_key_path(cfg)
    raw_st = _inspect_raw_key_path(raw_key_path)

    key_path = raw_key_path.resolve()
    if _is_in_project(cfg, key_path):
        raise _in_tree_key_refusal(key_path)

    if raw_st is not None and not force:
        return _existing_key_result(raw_key_path, raw_st, key_path)

    _write_new_key_file(key_path)
    return AnchorKeyInitResult(
        path=key_path, created=True, overwritten=raw_st is not None
    )


def _read_key_stat(raw_key_path: Path) -> os.stat_result | None:
    try:
        raw_st = os.lstat(raw_key_path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning(
            "Could not inspect review anchor key at %s (%s).", raw_key_path, exc
        )
        return None
    if stat.S_ISLNK(raw_st.st_mode) or not stat.S_ISREG(raw_st.st_mode):
        logger.warning(
            "Ignoring review anchor key at %s: must be a regular file (not a symlink).",
            raw_key_path,
        )
        return None
    return raw_st


def _key_permissions_ok(raw_key_path: Path, raw_st: os.stat_result) -> bool:
    if os.name == "nt":
        return True
    mode = stat.S_IMODE(raw_st.st_mode)
    if mode & 0o077:
        logger.warning(
            "Ignoring review anchor key at %s: permissions %04o are more "
            "permissive than 0600.",
            raw_key_path,
            mode,
        )
        return False
    return True


def _warn_in_tree_key_once(key_path: Path) -> None:
    cache_key = str(key_path)
    if cache_key in _IN_TREE_READ_WARNED:
        return
    _IN_TREE_READ_WARNED.add(cache_key)
    logger.warning(
        "Ignoring review anchor key at %s: it resolves inside the "
        "scanned project tree. Move %s outside the repository.",
        key_path,
        OPERATOR_CONFIG_ENV,
    )


def _read_raw_key_bytes(raw_key_path: Path, key_path: Path) -> bytes | None:
    open_flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(raw_key_path, open_flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                return None
            fh = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
        with fh:
            raw_bytes = fh.read(MAX_REVIEW_ANCHOR_KEY_BYTES + 1)
    except OSError as exc:
        logger.warning(
            "Could not read review anchor key at %s (%s).", key_path, exc
        )
        return None
    return raw_bytes


def _decode_anchor_key(raw_bytes: bytes, key_path: Path) -> bytes | None:
    if len(raw_bytes) > MAX_REVIEW_ANCHOR_KEY_BYTES:
        logger.warning(
            "Ignoring review anchor key at %s: exceeds %d bytes.",
            key_path,
            MAX_REVIEW_ANCHOR_KEY_BYTES,
        )
        return None
    try:
        value = raw_bytes.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        logger.warning(
            "Could not decode review anchor key at %s (%s).", key_path, exc
        )
        return None
    if len(value) < MIN_REVIEW_ANCHOR_KEY_LENGTH:
        return None
    return value.encode()


def read_operator_anchor_key(config_path: Path | None = None) -> bytes | None:
    """Read the operator review anchor key file, or ``None`` if absent/unusable.

    Refuses symlinks, oversized files (> 4 KiB), and any key file resolving
    inside the scanned project tree so a repository can never supply its own
    HMAC anchor.
    """
    cfg = (config_path or operator_config_path()).expanduser().resolve()
    raw_key_path = _raw_anchor_key_path(cfg)
    raw_st = _read_key_stat(raw_key_path)
    if raw_st is None:
        return None
    if not _key_permissions_ok(raw_key_path, raw_st):
        return None

    key_path = raw_key_path.resolve()
    if _is_in_project(cfg, key_path):
        _warn_in_tree_key_once(key_path)
        return None

    raw_bytes = _read_raw_key_bytes(raw_key_path, key_path)
    if raw_bytes is None:
        return None
    return _decode_anchor_key(raw_bytes, key_path)
