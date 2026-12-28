"""Operator-pinned trust decisions for project-local custom review dimensions.

A scanned repository may ship ``.amussis/dimensions.json`` to propose
project-specific review dimensions. Because custom dimensions alter what
gets reviewed and scored, a repository must never self-approve them.

The operator pins the exact file by resolved path and SHA-256 digest in the
out-of-tree operator config under ``trusted_dimension_overlays``. Any edit
invalidates the pin (``"changed"``) until re-pinned. Symlinks escaping the
project root and in-tree operator configs are always refused.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import stat
from pathlib import Path
from typing import Any

from amussis.base.config.operator import (
    OPERATOR_CONFIG_ENV,
    OperatorConfigInTreeError,
    load_operator_config,
    mutate_operator_config,
    operator_config_in_project,
    operator_config_path,
)

logger = logging.getLogger(__name__)

TRUSTED_DIMENSION_OVERLAYS_KEY = "trusted_dimension_overlays"
MAX_DIMENSION_OVERLAY_BYTES = 1024 * 1024  # 1 MiB safety cap


def project_dimensions_path(project_root: Path) -> Path:
    """Return the project-local review dimension overlay path for *project_root*."""
    return Path(project_root) / ".amussis" / "dimensions.json"


__all__ = [
    "MAX_DIMENSION_OVERLAY_BYTES",
    "TRUSTED_DIMENSION_OVERLAYS_KEY",
    "dimension_overlay_digest",
    "is_dimension_overlay_trusted",
    "pin_dimension_overlay",
    "project_dimensions_path",
    "read_verified_dimension_overlay",
    "trusted_dimension_overlay_pins",
    "unpin_dimension_overlay",
]


def _operator_config_inside_root(resolved_root: Path) -> bool:
    if operator_config_in_project():
        return True
    try:
        return operator_config_path().expanduser().resolve().is_relative_to(resolved_root)
    except OSError:
        return True


def _require_out_of_tree_for(resolved_root: Path) -> None:
    if _operator_config_inside_root(resolved_root):
        op_path = operator_config_path()
        raise OperatorConfigInTreeError(
            f"refusing to write operator config to {op_path}: it is inside the "
            f"scanned tree ({resolved_root}), so the repository could edit it. "
            f"Point {OPERATOR_CONFIG_ENV} outside the project."
        )


def _resolve_candidate(overlay_path: Path, resolved_root: Path) -> Path:
    raw = Path(overlay_path).expanduser()
    return (raw if raw.is_absolute() else resolved_root / raw).resolve()


def _read_regular_overlay_bytes(path: Path) -> tuple[bytes | None, str]:
    """Open *path* once, verify it is a regular file, and read at most 1 MiB."""
    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, open_flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                os.close(fd)
                return None, "not_regular_file"
            fh = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
        with fh:
            data = fh.read(MAX_DIMENSION_OVERLAY_BYTES + 1)
    except IsADirectoryError:
        return None, "not_regular_file"
    except OSError:
        return None, "unreadable"
    if len(data) > MAX_DIMENSION_OVERLAY_BYTES:
        return None, "too_large"
    return data, ""


def dimension_overlay_digest(path: str | Path) -> str:
    """Return the SHA-256 hex digest of *path*'s bytes, or ``""`` on error."""
    data, _reason = _read_regular_overlay_bytes(Path(path))
    if data is None:
        return ""
    return hashlib.sha256(data).hexdigest()


def _overlay_config_in_tree(project_root: Path | None) -> bool:
    if project_root is not None:
        return _operator_config_inside_root(Path(project_root).expanduser().resolve())
    return operator_config_in_project()


def _is_overlay_pin(path: object, digest: object) -> bool:
    return (
        isinstance(path, str)
        and isinstance(digest, str)
        and bool(path.strip())
        and bool(digest.strip())
    )


def _pinned_overlay_entries(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        if raw is not None:
            logger.warning(
                "Trusted dimension overlays setting is not an object; ignoring it."
            )
        return {}
    return {
        path: digest.strip().lower()
        for path, digest in raw.items()
        if _is_overlay_pin(path, digest)
    }


def trusted_dimension_overlay_pins(project_root: Path | None = None) -> dict[str, str]:
    """Return pinned dimension overlays as ``{resolved_path: sha256}``, or ``{}`` if in-tree."""
    if _overlay_config_in_tree(project_root):
        logger.warning(
            "Ignoring pinned dimension overlays: operator config (%s) is inside the scanned tree.",
            operator_config_path(),
        )
        return {}
    raw = load_operator_config().get(TRUSTED_DIMENSION_OVERLAYS_KEY)
    return _pinned_overlay_entries(raw)


def pin_dimension_overlay(overlay_path: Path, project_root: Path) -> str:
    """Pin *overlay_path* by SHA-256 in the operator config and return its digest."""
    resolved_root = Path(project_root).expanduser().resolve()
    _require_out_of_tree_for(resolved_root)

    resolved_overlay = _resolve_candidate(overlay_path, resolved_root)
    if not resolved_overlay.is_relative_to(resolved_root):
        raise ValueError(
            f"Refusing to pin {overlay_path}: resolves to {resolved_overlay}, "
            f"which is outside project root {resolved_root}."
        )
    data, reason = _read_regular_overlay_bytes(resolved_overlay)
    if data is None:
        if reason == "not_regular_file":
            raise ValueError(f"Refusing to pin {resolved_overlay}: not a regular file.")
        if reason == "too_large":
            raise ValueError(
                f"Refusing to pin {resolved_overlay}: exceeds {MAX_DIMENSION_OVERLAY_BYTES} bytes."
            )
        raise ValueError(f"Dimension overlay file not found or unreadable: {resolved_overlay}")

    digest = hashlib.sha256(data).hexdigest()

    def _apply_pin(current: dict[str, Any]) -> None:
        stored = current.get(TRUSTED_DIMENSION_OVERLAYS_KEY)
        if not isinstance(stored, dict):
            stored = {}
        stored[str(resolved_overlay)] = digest
        current[TRUSTED_DIMENSION_OVERLAYS_KEY] = stored

    mutate_operator_config(_apply_pin)
    return digest


def unpin_dimension_overlay(overlay_path: Path, project_root: Path) -> bool:
    """Remove the operator pin for *overlay_path*. Returns True if removed."""
    resolved_root = Path(project_root).expanduser().resolve()
    _require_out_of_tree_for(resolved_root)
    key = str(_resolve_candidate(overlay_path, resolved_root))

    def _drop_pin(current: dict[str, Any]) -> bool:
        stored = current.get(TRUSTED_DIMENSION_OVERLAYS_KEY)
        if not isinstance(stored, dict) or key not in stored:
            return False
        del stored[key]
        current[TRUSTED_DIMENSION_OVERLAYS_KEY] = stored
        return True

    return mutate_operator_config(_drop_pin)


def read_verified_dimension_overlay(
    overlay_path: Path, project_root: Path
) -> tuple[bytes | None, str, str]:
    """Open *overlay_path* once, verify its SHA-256 against the operator pin, and return bytes.

    Returns ``(verified_bytes, sha256_hex, "trusted")`` on success, or
    ``(None, "", reason)`` when untrusted, unreadable, oversized, or escaping.
    """
    try:
        resolved_root = Path(project_root).expanduser().resolve()
        resolved_overlay = _resolve_candidate(overlay_path, resolved_root)
    except OSError:
        return None, "", "unresolvable"
    if not resolved_overlay.is_relative_to(resolved_root):
        return None, "", "outside_project"
    data, read_reason = _read_regular_overlay_bytes(resolved_overlay)
    if data is None:
        return None, "", read_reason
    if _operator_config_inside_root(resolved_root):
        return None, "", "operator_config_in_project"

    pinned = trusted_dimension_overlay_pins(resolved_root).get(str(resolved_overlay))
    if not pinned:
        return None, "", "unpinned"
    actual = hashlib.sha256(data).hexdigest()
    if hmac.compare_digest(actual, pinned):
        return data, actual, "trusted"
    return None, "", "changed"


def is_dimension_overlay_trusted(
    overlay_path: Path, project_root: Path
) -> tuple[bool, str]:
    """Verify *overlay_path* against an operator-side SHA-256 pin."""
    data, _digest, reason = read_verified_dimension_overlay(overlay_path, project_root)
    return (data is not None, reason)
