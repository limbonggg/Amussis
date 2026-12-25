"""Detect repeated code blocks via jscpd.

Replaces boilerplate_duplication.py with a thin adapter around jscpd
(https://github.com/kucherenko/jscpd), which uses proper per-language
tokenisation and supports type-2 clones (renamed identifiers).

Falls back gracefully (``entries=None``) when jscpd/npx is not installed.

The scan root's gitignored set (computed by the discovery layer) is
threaded in as ``--ignore`` globs together with ``--no-gitignore``:
jscpd's own gitignore reading would also drop tracked files matching a
pattern, which amussis always scans, and re-enumerating large ignored
trees is what made jscpd burn its timeout inside them. Without a
classified set (non-git tree, ``respect_gitignore`` off) the invocation
is exactly what it was before threading existed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import signal
import subprocess  # nosec B404
import tempfile
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.source import (

    collect_exclude_dirs,

    get_exclusions,
    get_gitignore_exclude_relpaths,

)
from amussis.base.exec_resolution import UnsafeToolInvocationError, resolve_tool_path
from amussis.base.process_runner import LARGE_MAX_OUTPUT_BYTES
from amussis.base.output.fallbacks import warn_best_effort
from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.base.config import operator_scope_overrides
from amussis.engine.detectors import jscpd_version
from amussis.engine.detectors.jscpd_process import (  # noqa: F401  (patch seam)
    _jscpd_env,
    _reason_text,
    _run_jscpd_command,
    _terminate_process_tree,
)

# Pinned fallback: npx names an exact version instead of a
# mutable registry latest. Bump deliberately, never to a floating range.
_JSCPD_NPX_PIN = f"jscpd@{jscpd_version._JSCPD_PINNED_VERSION}"

logger = logging.getLogger(__name__)

_BASE_IGNORES = (
    "**/node_modules/**",
    "**/.git/**",
    "**/__pycache__/**",
    "**/.venv*/**",
    "**/venv/**",
    "**/.amussis/**",
    "**/.claude/**",
)

_ARTIFACT_PREFIXES = ("build/", "dist/", ".amussis/", ".claude/")
_BUILD_MIRROR_PREFIX = "build/lib/"
_DEFAULT_JSCPD_TIMEOUT_SECONDS = 120

#: Bounded read for the jscpd JSON report file: an oversize report is
#: unmeasured (degraded), never parsed as a clean complete report.
#: Shares the runner's large-output cap so the two bounds cannot drift.
_JSCPD_REPORT_MAX_BYTES = LARGE_MAX_OUTPUT_BYTES


def _jscpd_timeout_seconds(default: int = _DEFAULT_JSCPD_TIMEOUT_SECONDS) -> int:
    """Return the jscpd timeout, allowing local long-scan overrides."""

    raw_timeout = os.environ.get("AMUSSIS_JSCPD_TIMEOUT_SECONDS")
    if raw_timeout is None:
        return default
    try:
        timeout = int(raw_timeout)
    except ValueError:
        warn_best_effort(
            "Ignoring invalid AMUSSIS_JSCPD_TIMEOUT_SECONDS value; "
            f"expected integer seconds, got {raw_timeout!r}."
        )
        return default
    return max(1, timeout)


def _to_scan_relative(path_resolved: Path, name: str) -> str | None:
    """Return scan-relative path, or None when file is outside scan path."""
    if not name:
        return None
    # The Windows jscpd binary canonicalises report names with Rust's
    # fs::canonicalize, which yields extended-length UNC-prefixed paths
    # (\\?\C:\...) — proven in CI: every location failed relative_to and
    # real scans parsed to empty. Strip the prefix before comparison;
    # \\?\UNC\server\share collapses to the plain share form.
    for prefix, replacement in (
        ("\\\\?\\UNC\\", "\\\\"),
        ("\\\\?\\", ""),
        ("//?/UNC/", "//"),
        ("//?/", ""),
    ):
        if name.startswith(prefix):
            name = replacement + name[len(prefix):]
            break
    candidate = Path(name)
    if not candidate.is_absolute():
        # Relative report names are scan-root relative (jscpd's default
        # without --absolute); anchor them at the scan root, never cwd.
        candidate = path_resolved / candidate
    try:
        rel = candidate.resolve().relative_to(path_resolved)
    except (ValueError, OSError):
        return None
    return str(rel).replace("\\", "/")


def _is_artifact_path(rel_path: str) -> bool:
    return rel_path.startswith(_ARTIFACT_PREFIXES)


def _is_build_mirror_pair(first_rel: str, second_rel: str) -> bool:
    if first_rel.startswith(_BUILD_MIRROR_PREFIX):
        return first_rel[len(_BUILD_MIRROR_PREFIX):] == second_rel
    if second_rel.startswith(_BUILD_MIRROR_PREFIX):
        return second_rel[len(_BUILD_MIRROR_PREFIX):] == first_rel
    return False


def _as_jscpd_globs(pattern: str) -> list[str]:
    raw = pattern.strip().replace("\\", "/").strip("/")
    if not raw:
        return []
    globs = [f"**/{raw}/**"]
    basename = raw.rsplit("/", 1)[-1]
    if "." in basename or "*" in basename:
        globs.append(f"**/{raw}")
    return globs


def _jscpd_ignore_arg(
    scan_path: Path,
    *,
    gitignore_relpaths: frozenset[str] | None = None,
) -> str:
    """Build jscpd ignore globs from defaults + runtime excludes + gitignore.

    *gitignore_relpaths* is the discovery layer's classified set for
    *scan_path*; ``None`` (the default) queries the seam, and the caller
    passes the set it already fetched when it also needs to know whether
    threading is active. Gitignored entries are threaded as absolute
    globs anchored at the resolved scan root: jscpd matches relative
    patterns unanchored (suffix match), so ``src/req.gen.js`` or
    ``**/src/req.gen.js`` would also exclude a tracked
    ``other/src/req.gen.js`` -- verified against jscpd 5.4.3, where only
    the absolute forms kept tracked same-suffix survivors scanned.
    """
    patterns = set(_BASE_IGNORES)
    for dirname in collect_exclude_dirs(scan_path):
        base = Path(dirname).name
        patterns.update(_as_jscpd_globs(base))
    for pattern in get_exclusions():
        if "*" in pattern:
            patterns.update(_as_jscpd_globs(pattern))
    ignored = (
        get_gitignore_exclude_relpaths(scan_path)
        if gitignore_relpaths is None
        else gitignore_relpaths
    )
    if ignored:
        # rstrip: a filesystem-root scan root already ends in one slash.
        root_posix = scan_path.resolve().as_posix().rstrip("/")
        for relpath in ignored:
            trimmed = relpath.strip("/")
            if not trimmed:
                continue
            # Posix form on every platform: minimatch treats backslashes as
            # escape characters, so the native Windows path form would be a
            # malformed glob that never matches — or worse.
            absolute = f"{root_posix}/{trimmed}"
            patterns.add(absolute)
            if relpath.endswith("/"):
                patterns.add(f"{absolute}/**")
    return ",".join(sorted(patterns))


def _parse_jscpd_report(report: dict, scan_path: Path) -> list[dict]:
    """Parse a jscpd JSON report dict and return clustered duplication entries.

    Clusters pairwise duplicates that share the same fragment into multi-file
    groups, producing the same output shape as the old boilerplate_duplication
    detector so that phase_boilerplate_duplication() needs no further changes.
    """
    duplicates = report.get("duplicates", [])
    if not duplicates:
        return []

    path_resolved = scan_path.resolve()

    clusters: dict[str, dict] = {}

    for dup in duplicates:
        fragment = dup.get("fragment", "")
        fragment_key = hashlib.sha256(
            fragment.strip()[:200].encode("utf-8", errors="replace")
        ).hexdigest()[:16]

        first = dup.get("firstFile", {})
        second = dup.get("secondFile", {})
        first_name = first.get("name", "")
        second_name = second.get("name", "")

        first_rel = _to_scan_relative(path_resolved, first_name)
        second_rel = _to_scan_relative(path_resolved, second_name)
        if first_rel is None or second_rel is None:
            continue
        if (
            first_rel == second_rel
            or _is_artifact_path(first_rel)
            or _is_artifact_path(second_rel)
            or _is_build_mirror_pair(first_rel, second_rel)
        ):
            continue

        lines = dup.get("lines", 0)
        if fragment_key not in clusters:
            clusters[fragment_key] = {
                "id": fragment_key,
                "lines": lines,
                "fragment": fragment,
                "files": {},
            }

        cluster = clusters[fragment_key]
        for name, info in [(first_rel, first), (second_rel, second)]:
            if name not in cluster["files"]:
                cluster["files"][name] = info.get("start", 0)

    entries: list[dict] = []
    for cluster in clusters.values():
        files = cluster["files"]
        if len(files) < 2:
            continue
        locations = [
            {"file": f, "line": line}
            for f, line in sorted(files.items(), key=lambda kv: kv[0])
        ]
        entries.append(
            {
                "id": cluster["id"],
                "distinct_files": len(files),
                "window_size": cluster["lines"],
                "locations": locations,
                "sample": cluster["fragment"].splitlines()[:4],
            }
        )

    entries.sort(key=lambda e: (-e["distinct_files"], e["id"]))
    return entries


def _resolve_jscpd_command(scan_root: Path | str | None = None) -> list[str] | None:
    """Return the best available command prefix for running jscpd.

    Prefers a locally/globally installed ``jscpd`` executable over ``npx``.
    Both are resolved outside *scan_root* — a repo-shipped
    ``jscpd``/``npx`` at the scan root must never win on Windows. The
    npx fallback is pinned to an exact version — never ``--yes jscpd``
    (mutable registry latest). Returns ``None`` when neither resolves.

    The npx fallback additionally requires the operator-scoped
    ``allow_jscpd_npx`` lever (deny by default): without it the fallback
    behaves as if ``npx`` did not exist, so a scanned repository can
    never cause a registry fetch on the operator's machine.
    """
    root: Path | str = scan_root if scan_root is not None else Path.cwd()
    jscpd_path = resolve_tool_path("jscpd", root)
    if jscpd_path:
        logger.debug("jscpd: using installed executable at %s", jscpd_path)
        # The version probe spawns the binary too, so it sits under the
        # same consent as the run itself: no probe when a refusal applies.
        if tool_execution_refusal(_JSCPD_LOCAL_CAPABILITIES) is None:
            jscpd_version.warn_if_jscpd_version_mismatch(jscpd_path)
        return [jscpd_path]
    npx_path = resolve_tool_path("npx", root)
    if npx_path and operator_scope_overrides().get("allow_jscpd_npx") is True:
        logger.debug("jscpd: falling back to pinned npx at %s", npx_path)
        return [npx_path, "--yes", _JSCPD_NPX_PIN]
    return None


@dataclass(frozen=True)
class JscpdResult:
    """Duplication entries plus the consent-refusal detail, when refused.

    ``entries=None`` means nothing was measured (tool missing, failed, or
    refused); ``entries=[]`` means jscpd ran and found no duplicates.
    ``refusal`` carries the exact ``tool_execution_refusal(...)`` message
    when ``--untrusted-project`` consent denied the run, so a caller can
    surface the operator remedy instead of generic missing-tool advice.
    """

    entries: list[dict] | None
    refusal: str | None = None


# Consent declarations for --untrusted-project mode: a locally installed
# jscpd interprets the project's .jscpd.json configuration; the pinned
# npx fallback additionally fetches the exact-version package from the
# registry and executes it (the operator allow_jscpd_npx lever above
# still gates that fallback first, deny by default).
_JSCPD_LOCAL_CAPABILITIES = ("reads_project_config",)
_JSCPD_NPX_CAPABILITIES = ("reads_project_config", "network", "executes_project_tool")


def detect_with_jscpd_result(path: Path) -> JscpdResult:
    """Run jscpd on *path*; return entries, or ``entries=None`` on failure.

    A consent refusal returns ``entries=None`` with ``refusal`` set to the
    exact policy message, distinguishing "operator denied this tool" from
    a missing or broken jscpd.
    """
    cmd_prefix = _resolve_jscpd_command(path)
    if cmd_prefix is not None:
        capabilities = (
            _JSCPD_NPX_CAPABILITIES if len(cmd_prefix) > 1 else _JSCPD_LOCAL_CAPABILITIES
        )
        refusal = tool_execution_refusal(capabilities)
        if refusal is not None:
            warn_best_effort(
                "Boilerplate duplication detection skipped: " + refusal
            )
            logger.debug("jscpd: %s", refusal)
            return JscpdResult(entries=None, refusal=refusal)
    if cmd_prefix is None:
        warn_best_effort(
            "Boilerplate duplication detection skipped: jscpd/npx not found. "
            "Install with `npm install -g jscpd`, or enable the pinned npx "
            "fallback with operator-scoped `allow_jscpd_npx`."
        )
        logger.debug("jscpd: neither jscpd nor npx found — skipping")
        return JscpdResult(entries=None)

    timeout_seconds = _jscpd_timeout_seconds()
    gitignore_relpaths = get_gitignore_exclude_relpaths(path)
    with tempfile.TemporaryDirectory() as tmpdir:
        try:
            _run_jscpd_command(
                [
                    *cmd_prefix,
                    str(path),
                    "--reporters",
                    "json",
                    "--output",
                    tmpdir,
                    "--min-lines",
                    "4",
                    "--min-tokens",
                    "50",
                    "--threshold",
                    "100",
                    "--ignore",
                    _jscpd_ignore_arg(
                        path,
                        gitignore_relpaths=(
                            gitignore_relpaths
                            if gitignore_relpaths is not None
                            else frozenset()
                        ),
                    ),
                    # Threading active: amussis's classified set replaces
                    # jscpd's own gitignore reading (tracked files matching
                    # a pattern must still be scanned). No set: unchanged.
                    *(["--no-gitignore"] if gitignore_relpaths is not None else []),
                    # Absolute report names: _parse_jscpd_report resolves
                    # names against the scan root, never the process cwd.
                    "--absolute",
                    "--silent",
                ],
                timeout=timeout_seconds,
                env=_jscpd_env(cmd_prefix),
            )
        except FileNotFoundError as exc:
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd/npx not found "
                f"({type(exc).__name__}: {_reason_text(exc)}). "
                "Install with `npm install -g jscpd`."
            )
            logger.debug("jscpd: command not found at runtime — skipping")
            return JscpdResult(entries=None)
        except subprocess.CalledProcessError as exc:
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd exited with "
                f"errors (exit {exc.returncode})."
            )
            logger.debug(
                "jscpd: non-zero exit (%s): %s",
                exc.returncode,
                (exc.stderr or "").strip()[:500],
            )
            return JscpdResult(entries=None)
        except UnsafeToolInvocationError as exc:
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd batch-shim "
                f"invocation refused ({exc})."
            )
            logger.debug("jscpd: batch shim invocation refused: %s", exc)
            return JscpdResult(entries=None)
        except OSError as exc:
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd failed to run "
                f"({type(exc).__name__}: {_reason_text(exc)})."
            )
            logger.debug("jscpd: OS error running jscpd: %s", exc)
            return JscpdResult(entries=None)
        except subprocess.TimeoutExpired:
            warn_best_effort(
                "Boilerplate duplication detection skipped: "
                f"jscpd timed out after {timeout_seconds}s."
            )
            logger.debug("jscpd: timed out")
            return JscpdResult(entries=None)

        report_file = Path(tmpdir) / "jscpd-report.json"
        if not report_file.is_file():
            # A directory/FIFO/symlink-to-non-file at the report path is
            # not a report: ``exists()`` would pass it to ``open()``
            # (a FIFO would block). Unmeasured, like a missing report.
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd produced no report."
            )
            logger.debug("jscpd: no report file produced — treating as unmeasured")
            return JscpdResult(entries=None)

        try:
            with report_file.open("rb") as handle:
                raw_report = handle.read(_JSCPD_REPORT_MAX_BYTES + 1)
            if len(raw_report) > _JSCPD_REPORT_MAX_BYTES:
                warn_best_effort(
                    "Boilerplate duplication detection skipped: jscpd report "
                    "exceeded the size cap; treating as unmeasured."
                )
                logger.debug(
                    "jscpd: report exceeded the size cap — treating as unmeasured"
                )
                return JscpdResult(entries=None)
            report = json.loads(raw_report.decode("utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd report "
                f"unreadable ({type(exc).__name__}: {_reason_text(exc)})."
            )
            logger.debug("jscpd: failed to parse report: %s", exc)
            return JscpdResult(entries=None)

        return JscpdResult(entries=_parse_jscpd_report(report, path))


__all__ = [
    "_parse_jscpd_report",
    "_resolve_jscpd_command",
    "_run_jscpd_command",
    "JscpdResult",
    "detect_with_jscpd_result",
]
