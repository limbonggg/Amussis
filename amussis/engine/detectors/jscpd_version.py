"""Version probe for locally installed jscpd executables.

The npx fallback pins an exact jscpd version; a locally installed
``jscpd`` is accepted at any version. This module probes the installed
version once per resolved path (cached) and warns when its major/minor
line differs from the pin, so a report-format drift between versions is
visible instead of silent. The probe is bounded and never raises: any
failure degrades to ``None`` and the caller proceeds with the local
binary unchanged.
"""

from __future__ import annotations

import logging
import re
import subprocess

from amussis.base.process_runner import run_bounded

_JSCPD_PINNED_VERSION = "5.4.3"
_JSCPD_VERSION_TIMEOUT_SECONDS = 5
_JSCPD_VERSION_RE = re.compile(r"\bv?(\d+)\.(\d+)(?:\.(\d+))?\b")

logger = logging.getLogger(__name__)

_jscpd_version_cache: dict[str, str | None] = {}


def clear_jscpd_version_cache_for_tests() -> None:
    """Drop every cached probe result (test seam)."""
    _jscpd_version_cache.clear()


def _parse_jscpd_version_output(output: str) -> str | None:
    """Extract the first ``major.minor[.patch]`` from ``--version`` output."""
    match = _JSCPD_VERSION_RE.search(output or "")
    if match is None:
        return None
    major, minor, patch = match.groups()
    if patch is None:
        return f"{major}.{minor}"
    return f"{major}.{minor}.{patch}"


def _major_minor(version: str) -> tuple[int, int] | None:
    parts = version.strip().lstrip("v").split(".")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _probe_jscpd_version(path: str) -> str | None:
    """Return the installed jscpd version string, or ``None`` when unknown.

    Cached per resolved path so repeated scans do not re-spawn the probe.
    Spawn, invocation and timeout failures degrade to ``None``; cancellation
    still propagates from the bounded runner.
    """
    if path in _jscpd_version_cache:
        return _jscpd_version_cache[path]
    version: str | None = None
    try:
        # Bounded runner: direct argv (shim wrapping and env scrubbing
        # happen inside), capped streams, ambient deadline, tree kill
        # on timeout. The probe has no scanned root of its own — *path*
        # is an already-resolved tool — so the runner's default
        # taskkill resolution root applies.
        result = run_bounded(
            [path, "--version"],
            timeout=_JSCPD_VERSION_TIMEOUT_SECONDS,
            check=False,
        )
        # A truncated stream is not evidence of a version: degrade to
        # unknown instead of parsing a kept prefix as advisory metadata.
        if not getattr(result, "truncated", False):
            output = (result.stdout or "") + (result.stderr or "")
            version = _parse_jscpd_version_output(output)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        version = None
    _jscpd_version_cache[path] = version
    return version


def warn_if_jscpd_version_mismatch(path: str) -> None:
    """Warn when a locally installed jscpd differs from the pinned line."""
    installed = _probe_jscpd_version(path)
    if installed is None:
        return
    if _major_minor(installed) == _major_minor(_JSCPD_PINNED_VERSION):
        return
    logger.warning(
        "Installed jscpd version %s at %s differs from pinned version %s; "
        "report format may differ between versions",
        installed,
        path,
        _JSCPD_PINNED_VERSION,
    )


__all__ = [
    "_JSCPD_PINNED_VERSION",
    "_jscpd_version_cache",
    "_parse_jscpd_version_output",
    "_probe_jscpd_version",
    "clear_jscpd_version_cache_for_tests",
    "warn_if_jscpd_version_mismatch",
]
