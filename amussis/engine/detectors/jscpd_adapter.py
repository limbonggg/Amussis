"""Detect repeated code blocks via jscpd.

Replaces boilerplate_duplication.py with a thin adapter around jscpd
(https://github.com/kucherenko/jscpd), which uses proper per-language
tokenisation and supports type-2 clones (renamed identifiers).

Falls back gracefully to None when jscpd/npx is not installed.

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
from pathlib import Path

from amussis.base.discovery.source import (

    collect_exclude_dirs,

    get_exclusions,
    get_gitignore_exclude_relpaths,

)
from amussis.base.exec_resolution import resolve_tool_path
from amussis.base.output.fallbacks import warn_best_effort

# Pinned fallback (SEC-S3): ``npx --yes jscpd`` would fetch whatever the
# registry calls latest at scan time — mutable supply-chain code. The
# npx arm names an exact version instead. Bump deliberately, never to a
# floating range.
_JSCPD_NPX_PIN = "jscpd@5.4.3"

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
    Both are resolved outside *scan_root* (SEC-S3: a repo-shipped
    ``jscpd``/``npx`` at the scan root must never win on Windows). The
    npx fallback is pinned to an exact version — never ``--yes jscpd``
    (mutable registry latest). Returns ``None`` when neither resolves.
    """
    root: Path | str = scan_root if scan_root is not None else Path.cwd()
    jscpd_path = resolve_tool_path("jscpd", root)
    if jscpd_path:
        logger.debug("jscpd: using installed executable at %s", jscpd_path)
        return [jscpd_path]
    npx_path = resolve_tool_path("npx", root)
    if npx_path:
        logger.debug("jscpd: falling back to pinned npx at %s", npx_path)
        return [npx_path, "--yes", _JSCPD_NPX_PIN]
    return None


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Best-effort termination for jscpd and descendants on timeout."""
    if os.name == "nt":
        # No POSIX process groups: taskkill /T walks the tree by pid.
        # Direct ``Popen`` (not ``subprocess.run``, which wraps ``Popen``
        # in a ``with`` block): a substituted ``Popen`` must not recurse
        # into the terminator's own spawn, and termination stays
        # best-effort either way.
        try:
            killer = subprocess.Popen(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            killer.communicate(timeout=10)
        except (OSError, subprocess.TimeoutExpired, TypeError, AttributeError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        return
    except (AttributeError, ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.kill()
    except OSError:
        return


def _reason_text(exc: BaseException) -> str:
    """One-line failure reason for user-facing warnings: strerror only.

    Reduced-coverage honesty: a skipped optional tool must name *why* it
    skipped, or the warning teaches nothing. The text is the exception's
    ``strerror`` only — never ``str(exc)`` (for ``CalledProcessError``
    that embeds the full command line: scan paths and ``--ignore``
    globs), never a traceback, never raw tool output (same discipline
    as ``log_best_effort_failure``). Exceptions without a ``strerror``
    contribute their type name only; callers fold in richer facts
    (exit codes) themselves.
    """
    strerror = getattr(exc, "strerror", None)
    if isinstance(strerror, str) and strerror:
        return " ".join(strerror.split())[:200]
    return type(exc).__name__


def _jscpd_env(cmd_prefix: list[str]) -> dict[str, str] | None:
    """Child env for the npx path: skip npm's per-invocation registry re-check.

    Warm-cache npx overhead measured ~0.27s of a ~0.30s invocation (the
    direct binary runs in ~0.03s); `prefer-offline` cuts that by a third
    and still downloads on a cold cache (`prefer`, never `offline`). A
    user-set value in any spelling wins; the installed-binary path and
    non-jscpd commands are untouched (inherit parent env exactly).
    """
    if not cmd_prefix or "jscpd" not in Path(cmd_prefix[-1]).name:
        return None
    if not any(Path(part).name.lower().startswith("npx") for part in cmd_prefix):
        return None
    for key in os.environ:
        if key.upper().replace("-", "_") == "NPM_CONFIG_PREFER_OFFLINE":
            return None
    return {
        **os.environ,
        "NPM_CONFIG_PREFER_OFFLINE": "true",
        "npm_config_prefer_offline": "true",
    }


def _windows_shim_command_line(cmd: list[str]) -> str:
    """One raw command line for a ``.cmd``/``.bat`` shim under ``cmd.exe``.

    ``CreateProcess`` runs PE images only; a batch shim (``npx.CMD``)
    fails with ``ERROR_BAD_EXE_FORMAT`` when passed as ``argv[0]``.
    ``cmd.exe /d /s /c`` interprets it instead. The line is passed to
    ``Popen`` as a *single string* so ``CreateProcess`` receives it
    verbatim: a list-form argv would be re-escaped by
    ``list2cmdline``, turning the inner double quotes into ``\\"``
    sequences ``cmd.exe`` does not unescape the same way. The whole
    ``/c`` payload is wrapped in one pair of quotes (the shape
    ``cmd.exe /s`` preserves), and each argument inside is
    ``list2cmdline``-quoted (double quotes) — POSIX ``shlex.quote``
    would single-quote, which ``cmd.exe`` treats literally. The
    resolved shim path stays first — resolution judged that exact
    path outside the scan root; no PATH re-lookup, no ``shell=True``.
    """
    inner = subprocess.list2cmdline(cmd)
    return f'cmd.exe /d /s /c "{inner}"'


def _windows_shim_argv(cmd: list[str]) -> list[str]:
    """List-form wrapper kept for callers/tests that inspect argv shape.

    Kept distinct from :func:`_windows_shim_command_line` (the raw
    string the spawn actually uses) so tests can pin both the argv
    shape and the exact string ``cmd.exe`` receives.
    """
    if not cmd:
        return cmd
    suffix = Path(cmd[0]).suffix.lower()
    if suffix not in {".cmd", ".bat"}:
        return cmd
    command_line = subprocess.list2cmdline(cmd)
    return ["cmd.exe", "/d", "/s", "/c", command_line]


def _run_jscpd_command(
    cmd: list[str], *, timeout: int, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    # ``start_new_session`` is POSIX ``setsid``; on Windows CPython raises
    # ``ValueError`` for it, which the caller's arms would misread as a
    # tool failure. The Windows equivalent is a new process group so the
    # timeout path can still terminate the tree.
    popen_kwargs: dict = (
        # The constant exists only on Windows, so it is resolved dynamically:
        # a static reference fails type-checking on POSIX even though this
        # branch never executes there.
        {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    if os.name == "nt" and cmd and Path(cmd[0]).suffix.lower() in {".cmd", ".bat"}:
        spawn_cmd: list[str] | str = _windows_shim_command_line(cmd)
    else:
        spawn_cmd = cmd
    proc = subprocess.Popen(  # nosec B603
        spawn_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        **popen_kwargs,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _terminate_process_tree(proc)
        stdout, stderr = proc.communicate()
        raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr) from exc
    result = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    if proc.returncode:
        raise subprocess.CalledProcessError(
            proc.returncode,
            cmd,
            output=stdout,
            stderr=stderr,
        )
    return result


def detect_with_jscpd(path: Path) -> list[dict] | None:
    """Run jscpd on *path* and return duplication entries, or None on failure."""
    cmd_prefix = _resolve_jscpd_command(path)
    if cmd_prefix is None:
        warn_best_effort(
            "Boilerplate duplication detection skipped: jscpd/npx not found. "
            "Install with `npm install -g jscpd`."
        )
        logger.debug("jscpd: neither jscpd nor npx found — skipping")
        return None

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
            return None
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
            return None
        except OSError as exc:
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd failed to run "
                f"({type(exc).__name__}: {_reason_text(exc)})."
            )
            logger.debug("jscpd: OS error running jscpd: %s", exc)
            return None
        except subprocess.TimeoutExpired:
            warn_best_effort(
                "Boilerplate duplication detection skipped: "
                f"jscpd timed out after {timeout_seconds}s."
            )
            logger.debug("jscpd: timed out")
            return None

        report_file = Path(tmpdir) / "jscpd-report.json"
        if not report_file.exists():
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd produced no report."
            )
            logger.debug("jscpd: no report file produced — treating as unmeasured")
            return None

        try:
            report = json.loads(report_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            warn_best_effort(
                "Boilerplate duplication detection skipped: jscpd report "
                f"unreadable ({type(exc).__name__}: {_reason_text(exc)})."
            )
            logger.debug("jscpd: failed to parse report: %s", exc)
            return None

        return _parse_jscpd_report(report, path)


__all__ = [
    "_parse_jscpd_report",
    "_resolve_jscpd_command",
    "_run_jscpd_command",
    "detect_with_jscpd",
]
