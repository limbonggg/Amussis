"""Python language security + coverage wiring helpers."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

from amussis.base.config import load_config
from amussis.base.discovery.source import collect_exclude_dirs, get_exclusions
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    LangSecurityResult,
)
from amussis.languages.python._helpers import scan_root_from_files
from amussis.languages.python.detectors.bandit_adapter import (
    detect_with_bandit,
)


def missing_bandit_coverage() -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector="security",
        status="reduced",
        confidence=0.6,
        summary="bandit is not installed — Python-specific security checks will be skipped.",
        impact=(
            "Python-specific security coverage is reduced; clean security output may "
            "miss shell injection, unsafe deserialization, and risky SQL/subprocess patterns."
        ),
        remediation="Install Bandit: pip install bandit",
        tool="bandit",
        reason="missing_dependency",
    )


def _bandit_available() -> bool:
    """Whether bandit can actually be run the way the adapter runs it.

    The adapter invokes ``sys.executable -m bandit``, so an importable bandit
    package is enough — a ``bandit`` console script on PATH is not required.
    Checking only PATH reports reduced coverage for every installation where
    amussis lives in its own virtualenv (pipx, ``uv tool install``), even
    though bandit ran fine and produced findings.
    """
    if shutil.which("bandit") is not None:
        return True
    try:
        return importlib.util.find_spec("bandit") is not None
    except (ImportError, ValueError):
        return False


def python_scan_coverage_prerequisites() -> list[DetectorCoverageStatus]:
    if _bandit_available():
        return []
    return [missing_bandit_coverage()]


def _load_bandit_skip_tests() -> list[str] | None:
    """Read the operator-scoped ``bandit_skip_tests`` list.

    A repository can ship ``languages.python.bandit_skip_tests`` in its own
    ``.amussis/config.json`` to suppress security findings without
    attestation — measured: a shipped ``skip_tests: ["B104"]`` dropped the
    finding and the score read 99.9. The key is now top-level and in
    ``OPERATOR_SCOPE_KEYS``, read through ``operator_scope_overrides()``
    which returns ``{}`` when the operator file sits inside the scanned
    tree, so neither a repo-shipped project config nor an in-tree operator
    file can authorise suppression.
    """
    from amussis.base.config import operator_scope_overrides

    raw = operator_scope_overrides().get("bandit_skip_tests")
    if isinstance(raw, list) and all(isinstance(t, str) for t in raw):
        return raw
    return None


def detect_with_bandit_files(
    files,
    zone_map,
    *,
    exclude_dirs=None,
    skip_tests=None,
):
    """Scan already-discovered files through the bandit adapter."""
    scan_root = scan_root_from_files(files)
    return detect_with_bandit(
        scan_root or Path.cwd(),
        zone_map,
        exclude_dirs=exclude_dirs,
        skip_tests=skip_tests,
        files=files,
    )


def detect_python_security(files, zone_map) -> LangSecurityResult:
    scan_root = scan_root_from_files(files)
    if scan_root is None:
        return LangSecurityResult(entries=[], files_scanned=0)

    # Config-level excludes (`amussis exclude <dir>`) are stored in the project
    # config, not the runtime context that get_exclusions() reads here. Without
    # loading them explicitly, bandit rescans excluded directories even though every
    # other detector honours the exclude.
    config_excludes = tuple(p for p in (load_config().get("exclude") or ()) if isinstance(p, str))
    exclude_dirs = collect_exclude_dirs(
        scan_root, extra_exclusions=tuple(get_exclusions()) + config_excludes
    )
    skip_tests = _load_bandit_skip_tests()
    result = detect_with_bandit_files(
        files,
        zone_map,
        exclude_dirs=exclude_dirs,
        skip_tests=skip_tests,
    )
    coverage = result.status.coverage()
    return LangSecurityResult(
        entries=result.entries,
        files_scanned=result.files_scanned,
        coverage=coverage,
    )


__all__ = [
    "_bandit_available",
    "detect_python_security",
    "missing_bandit_coverage",
    "python_scan_coverage_prerequisites",
]
