"""Scan-path option sentinel shared by queue options, context, and policy.

A leaf engine module (no imports) so every consumer can ``isinstance`` against
the sentinel without a private-package facade bypass or an import cycle.
"""

from __future__ import annotations


class _ScanPathFromState:
    """Sentinel type: resolve scan_path from state."""


_SCAN_PATH_FROM_STATE = _ScanPathFromState()
ScanPathOption = str | None | _ScanPathFromState


__all__ = ["ScanPathOption", "_SCAN_PATH_FROM_STATE", "_ScanPathFromState"]
