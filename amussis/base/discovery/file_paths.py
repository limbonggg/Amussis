"""Path resolution and exclusion matching helpers."""

from __future__ import annotations

import contextlib
import fnmatch
import os
import stat
import tempfile
import time
from pathlib import Path

from amussis.base.discovery.paths import get_project_root


def _normalize_exclusion(exclusion: str) -> str:
    """Canonicalise an exclusion pattern to forward slashes, no `./`, no trailing slash.

    ``vendor/``, ``./vendor`` and ``./vendor/`` all name the same directory as
    ``vendor``. Before this, only the bare form matched anything: ``vendor/``
    narrowed to the top-level directory, and either ``./`` form matched nothing
    at all -- while ``amussis exclude`` printed success for both.

    A leading ``/`` is *stripped*, not treated as filesystem-absolute: this
    grammar is expressed in project-relative paths. So ``/vendor`` is exactly
    ``vendor`` (a name, matched at any depth) and ``/src/vendor`` is exactly
    ``src/vendor`` (root-relative). It used to survive normalisation, so
    ``/vendor`` could never match a project-relative path -- while
    ``collect_exclude_dirs`` handed the same pattern to bandit/jscpd as the
    filesystem path ``/vendor``. One configured pattern was honoured by the
    external tools and by nothing else: not by discovery, not by the dependency
    graph, not by exclude-pruning.
    """
    pattern = exclusion.replace(os.sep, "/") if os.sep != "/" else exclusion
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    pattern = _reanchor_absolute_pattern(pattern)
    return pattern.rstrip("/")

def _reanchor_absolute_pattern(pattern: str) -> str:
    """Turn a rooted or absolute path pattern into its project-relative spelling.

    An absolute path inside the project root (what ``amussis exclude``
    receives from shell completion) names the same directory as its
    project-relative spelling. Anything else rooted -- ``/vendor`` on POSIX, or
    ``/vendor`` on Windows where ``PureWindowsPath('/vendor').is_absolute()`` is
    ``False`` -- loses its leading slash, which is what ``matches_exclusion``
    expects. The ``startswith('/')`` test is explicit for exactly that Windows
    case; gating only on ``Path(...).is_absolute()`` made the fix a no-op there.
    """
    if not pattern:
        return pattern
    if not pattern.startswith("/") and not Path(pattern).is_absolute():
        return pattern
    try:
        return Path(pattern).resolve().relative_to(get_project_root()).as_posix()
    except (OSError, ValueError):
        return pattern.lstrip("/")


def matches_exclusion(rel_path: str, exclusion: str) -> bool:
    """Check if a relative path matches an exclusion pattern.

    Grammar, after normalisation (see ``_normalize_exclusion``):

    - a pattern **with** a ``/`` is root-relative -- ``src/vendor`` matches
      ``src/vendor`` and everything beneath it, but not ``lib/src/vendor``;
    - a pattern **without** one is a directory-or-file *name* and matches at
      any depth -- ``vendor`` matches ``src/vendor/lib.py``;
    - ``*`` globs work per path component, and per whole path when the pattern
      contains a separator (``Wan2GP/**`` matches ``Wan2GP/models/rf.py``).
    """
    pattern = _normalize_exclusion(exclusion)
    if not pattern:
        return False
    parts = Path(rel_path).parts
    if pattern in parts:
        return True
    if "*" in pattern:
        if any(fnmatch.fnmatch(part, pattern) for part in parts):
            return True
        if "/" in pattern:
            normalized_path = rel_path.removeprefix("./")
            if fnmatch.fnmatch(normalized_path, pattern):
                return True
    if "/" in pattern:
        normalized_path = rel_path.removeprefix("./")
        return (
            normalized_path == pattern
            or normalized_path.startswith(pattern + "/")
        )
    return False


def normalize_path_separators(path: str) -> str:
    return path.replace("\\", "/")


def safe_relpath(path: str | Path, start: str | Path) -> str:
    try:
        return os.path.relpath(str(path), str(start))
    except ValueError:
        return str(Path(path).resolve())


def rel(path: str | Path, *, project_root: str | Path | None = None) -> str:
    """Return a normalized project-relative path for a CWD-anchored input.

    A *relative* ``path`` is interpreted against the process CWD (``Path.resolve``
    semantics), then made relative to the project root. Use this for paths the
    user supplied on the command line or in a shell, where a relative spelling
    means "relative to where I am standing".

    Do **not** pass a discovery key (a path already stated relative to the
    project root, e.g. ``"a.js"`` from file discovery or a detector entry); use
    :func:`rel_to_project` for those. Re-anchoring such a key at the CWD makes
    it escape the project (``"../a.js"``) whenever the CWD is not the root.
    """
    root = get_project_root(project_root=project_root)
    resolved = Path(path).resolve()
    try:
        return normalize_path_separators(str(resolved.relative_to(root)))
    except ValueError:
        return normalize_path_separators(safe_relpath(resolved, root))


def rel_to_project(path: str | Path, *, project_root: str | Path | None = None) -> str:
    """Return a normalized project-relative path for a project-root-anchored input.

    Accepts exactly two input classes:

    * a **discovery key** — a path already relative to the project root
      (``"a.js"``, ``"pkg/mod.py"``, ``"."``), as produced by file discovery,
      detectors, issue entries, or review reports;
    * an **absolute path** inside the project.

    Relative input is anchored at the project root and never at the process CWD,
    so the result does not depend on where the process was started. An absolute
    path under the root and its relative spelling yield the same value, which
    makes the helper idempotent. Input that lies outside the project root falls
    back to a ``..``-prefixed path via :func:`safe_relpath` instead of raising.

    Use :func:`rel` instead for user-supplied paths whose relative spelling is
    meant to be resolved against the CWD.
    """
    root = get_project_root(project_root=project_root)
    p = Path(path)
    resolved = p.resolve() if p.is_absolute() else (root / p).resolve()
    try:
        return normalize_path_separators(str(resolved.relative_to(root)))
    except ValueError:
        return normalize_path_separators(safe_relpath(resolved, root))


def resolve_path(filepath: str, *, project_root: str | Path | None = None) -> str:
    """Resolve a filepath to absolute, handling both relative and absolute."""
    p = Path(filepath)
    if p.is_absolute():
        return str(p.resolve())
    return str((get_project_root(project_root=project_root) / filepath).resolve())


def resolve_scan_file(
    filepath: str | Path,
    *,
    scan_root: str | Path | None = None,
    project_root: str | Path | None = None,
) -> Path:
    """Resolve a scan file path with explicit scan-root-first semantics.

    Relative file paths are resolved against ``scan_root`` first (when provided)
    and then against the process project root as a fallback.
    """
    p = Path(filepath)
    if p.is_absolute():
        return p.resolve()

    root = get_project_root(project_root=project_root)
    if scan_root is not None:
        scan_root_path = Path(scan_root)
        scan_root_abs = (
            scan_root_path.resolve()
            if scan_root_path.is_absolute()
            else (root / scan_root_path).resolve()
        )
        scan_candidate = (scan_root_abs / p).resolve()
        if scan_candidate.exists():
            return scan_candidate

    return (root / p).resolve()


def fsync_dir(directory: Path) -> None:
    """Flush a directory entry so a rename survives a crash (POSIX only).

    Windows has no directory handle to flush; ``os.replace`` ordering is the
    platform's job there, so this is a no-op.
    """
    if os.name == "nt":  # pragma: no cover - platform dependent
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
    except OSError:  # pragma: no cover - platform dependent
        return
    try:
        os.fsync(dir_fd)
    except OSError:  # pragma: no cover - platform dependent
        pass
    finally:
        os.close(dir_fd)


def _process_umask() -> int:
    """Read the process umask.

    ``os.umask`` has no getter: the only way to learn it is to set it and
    restore it. Done once at import so no write path mutates process state.
    """
    current = os.umask(0o022)
    os.umask(current)
    return current


_PROCESS_UMASK = _process_umask()


def _destination_mode(p: Path) -> int:
    """The mode the renamed file should end up with.

    ``mkstemp`` creates 0600, and ``os.replace`` carries the temp file's mode
    onto the destination -- so every atomic write silently downgraded the file
    it replaced. A 0644 source file rewritten by a fixer became 0600, a 0755
    helper script became 0600, and ``move`` did the same to every file it
    relocated. Two call sites hand-compensated with their own chmod, which is
    what exposed it.

    Preserve the destination's mode when it exists; for a new file use what a
    plain ``open(..., "w")`` would have produced -- 0666 filtered by the umask
    -- so the tool creates files the same way everything else does.
    """
    try:
        return stat.S_IMODE(p.stat().st_mode)
    except FileNotFoundError:
        return 0o666 & ~_PROCESS_UMASK
    except OSError:
        return 0o600


def atomic_write_bytes(filepath: str | Path, content: bytes, *, durable: bool = True) -> None:
    """Atomically write bytes to a file via temp+fsync+rename.

    The rename replaces whatever occupied ``filepath`` -- including a symlink.
    That is the property callers rely on: ``Path.write_bytes`` and
    ``shutil.copy2`` open the destination for writing and therefore *follow* a
    symlink, which lets a repository that ships ``.amussis/state.json.corrupted
    -> ../../.config/autostart/x.desktop`` write attacker-chosen bytes outside
    the project. A rename cannot follow anything.

    The temp file lives in the destination directory so the rename stays on one
    filesystem, and ``mkstemp`` gives it a unique name so two concurrent writers
    never share one temp.
    """
    p = Path(filepath)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        os.chmod(tmp, _destination_mode(p))
        os.replace(tmp, str(p))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    if durable:
        fsync_dir(p.parent)


def safe_write_text(filepath: str | Path, content: str, *, durable: bool = False) -> None:
    """Atomically write text to a file using temp+rename.

    ``durable=True`` additionally ``fsync``s the temp file before the rename and
    the containing directory after it, so the write survives a power loss. It is
    opt-in because only the state/plan artifacts carry data the user cannot
    regenerate; report and cache writes stay cheap.

    The temp file is opened with ``newline=""``: the caller's text is written
    byte-for-byte. With the default translation, a Windows host rewrote every
    ``\\n`` as ``\\r\\n`` -- a prompt the runner persisted no longer matched the
    prompt it passed to the subprocess, and a moved module gained CRLF.
    """
    p = Path(filepath)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
            if durable:
                f.flush()
                os.fsync(f.fileno())
        os.chmod(tmp, _destination_mode(p))
        os.replace(tmp, str(p))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    if durable:
        fsync_dir(p.parent)


QUARANTINE_SUFFIX = "corrupted"


def quarantine_path(path: Path, suffix: str = QUARANTINE_SUFFIX) -> Path:
    """Pick a non-colliding quarantine name beside *path*.

    Two rules, each learned from a live defect in a family that had only one of
    them (see ``tests/state/test_state_backup_integrity.py``):

    * **Append to the full name; never ``with_suffix``.**  ``with_suffix``
      replaces only the last suffix, so a corrupted backup is labelled
      ``config.json.json.corrupted`` instead of ``config.json.bak.corrupted``
      -- and a source whose stem differs (``config.bak``) lands on
      ``config.json.corrupted``, which is the *primary's* forensic name: the
      new archive overwrites the evidence of an earlier corruption.
    * **Never return a name that is taken.**  A move onto an existing file
      raises ``FileExistsError`` on Windows and silently replaces it on POSIX,
      so a second corruption would either fail or destroy the first archive.

    The collision test is ``exists()``, which follows symlinks on purpose: a
    link whose target exists counts as occupying the name and the archive moves
    to ``.1``, leaving the link and its target untouched.  A dangling link does
    not occupy a name, because the write below replaces it.
    """
    candidate = path.with_name(f"{path.name}.{suffix}")
    if not candidate.exists():
        return candidate
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.name}.{suffix}.{index}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{path.name}.{suffix}.{int(time.time())}")


_STREAM_CHUNK = 64 * 1024


def _same_contents(source: Path, candidate: Path) -> bool:
    """Chunked byte comparison so large files never load whole."""
    if source.stat().st_size != candidate.stat().st_size:
        return False
    with source.open("rb") as left, candidate.open("rb") as right:
        while True:
            chunk = left.read(_STREAM_CHUNK)
            if not chunk:
                return right.read(1) == b""
            if right.read(len(chunk)) != chunk:
                return False


def _stream_copy_atomic(source: Path, target: Path) -> None:
    """Copy *source* to *target* via temp+fsync+replace without loading it."""
    with source.open("rb") as src:
        fd, tmp = tempfile.mkstemp(
            dir=target.parent, prefix=target.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "wb") as dst:
                while chunk := src.read(_STREAM_CHUNK):
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())
            os.chmod(tmp, _destination_mode(target))
            os.replace(tmp, str(target))
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    fsync_dir(target.parent)


def _existing_quarantine_copy(
    path: Path, *, suffix: str = QUARANTINE_SUFFIX
) -> Path | None:
    """Return an existing quarantine holding *path*'s bytes, if there is one.

    One corruption is met again on every load: a scan calls ``load_config``
    a dozen times against the same unparseable file, so without this each
    observation would cost another identical archive. The comparison streams
    both files, so an oversized source is never read whole.

    Symlinked candidates are skipped.  Reporting a repository-shipped
    ``config.json.corrupted -> elsewhere`` as "the archive" would tell the
    caller the bytes are preserved while the copy is a link to bytes the
    repository controls, and it would defeat the guarantee that an archive is a
    real file.
    """
    for candidate in sorted(path.parent.glob(f"{path.name}.{suffix}*")):
        try:
            if candidate.is_file() and not candidate.is_symlink():
                if _same_contents(path, candidate):
                    return candidate
        except OSError:
            continue
    return None


def quarantine_copy(path: Path, *, suffix: str = QUARANTINE_SUFFIX) -> Path:
    """Preserve *path*'s bytes beside it under a quarantine name; return the name.

    Copy, not rename.  A rename is the one operation that *takes a path away*,
    and nothing here has established that this tool wrote the file: the loaders
    accept a path, so a caller can point them at anybody's file, and an
    unparseable ``~/notes.json`` used to be renamed out of existence.  A copy
    keeps the bytes and leaves the file where its owner left it -- which is why
    this primitive needs no ownership test, while a rename does.

    The write goes through a streamed temp + ``os.replace``, never
    ``write_bytes``: opening a destination for writing *follows* a symlink,
    so a repository shipping ``<artifact>.corrupted ->
    ../../.config/autostart/x.desktop`` would choose where the tool writes.  A
    rename cannot follow anything. The copy streams chunks so an oversized
    corrupt file is preserved without materialising it in memory.

    Raises ``OSError`` from the read or the write.  The caller owns the
    artifact, so the caller owns the diagnostic and the fallback.
    """
    existing = _existing_quarantine_copy(path, suffix=suffix)
    if existing is not None:
        return existing
    target = quarantine_path(path, suffix)
    _stream_copy_atomic(path, target)
    return target


def count_lines(path: Path) -> int:
    """Count lines in a file without loading full contents into memory."""
    count = 0
    try:
        with path.open("rb") as handle:
            for _ in handle:
                count += 1
    except (OSError, UnicodeDecodeError):
        return 0
    return count


SERVER_ONLY_PATH_HINTS = (
    "/api/",
    "/server/",
    "/backend/",
    "/functions/",
    "/supabase/functions/",
    "/scripts/",
)


def is_server_only_path(path: str) -> bool:
    """Best-effort classification for server-only source paths."""
    if not path:
        return False
    normalized = path.replace("\\", "/")
    prefixed = normalized if normalized.startswith("/") else f"/{normalized}"
    return any(hint in prefixed for hint in SERVER_ONLY_PATH_HINTS)


__all__ = [
    "QUARANTINE_SUFFIX",
    "SERVER_ONLY_PATH_HINTS",
    "atomic_write_bytes",
    "count_lines",
    "fsync_dir",
    "is_server_only_path",
    "matches_exclusion",
    "normalize_path_separators",
    "quarantine_copy",
    "quarantine_path",
    "rel",
    "rel_to_project",
    "resolve_path",
    "resolve_scan_file",
    "safe_relpath",
    "safe_write_text",
]
