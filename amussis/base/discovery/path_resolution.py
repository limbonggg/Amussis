"""Path resolution helpers and the scan-scoped path memo plumbing.

Split out of :mod:`amussis.base.discovery.file_paths` when that module crossed
the 500-line convention: the I/O helpers (atomic writes, quarantine, line
counting) and the public re-exports stay in the facade, while the cohesive
resolution family lives here.

Every helper resolves paths with ``Path.resolve()`` (a stat per component),
and detectors call them once per file per detector. ``RuntimeContext.path_memo``
is enabled and dropped at the same pass boundaries as ``FileTextCache``, so a
resolved path is reused inside one scan pass and can never outlive it.
"""

from __future__ import annotations

import os

from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.runtime_state import PathMemo, current_runtime_context


def normalize_path_separators(path: str) -> str:
    return path.replace("\\", "/")


def safe_relpath(path: str | Path, start: str | Path) -> str:
    try:
        return os.path.relpath(str(path), str(start))
    except ValueError:
        return str(Path(path).resolve())


def _cwd() -> str:
    """Return the process CWD, or an empty discriminator when it is gone."""
    try:
        return os.getcwd()
    except OSError:
        # A removed CWD must not break pure path helpers; the empty
        # discriminator still separates entries resolved without one.
        return ""


def _root_needs_cwd(
    project_root: str | Path | None, runtime_root: str | Path | None
) -> bool:
    """Whether resolving the project root can depend on the process CWD.

    Priority matches :func:`get_project_root`: explicit ``project_root``,
    then ``runtime_root``, then ``AMUSSIS_ROOT``, then the CWD default. Only a
    relative winning source (or the absent-source default) consults the CWD.
    """
    if project_root is not None:
        return not Path(project_root).is_absolute()
    if runtime_root is not None:
        return not Path(runtime_root).is_absolute()
    env_root = os.environ.get("AMUSSIS_ROOT")
    if env_root is None:
        return True
    return not Path(env_root).is_absolute()


def _resolve_project_root(
    project_root: str | Path | None,
) -> tuple[Path, PathMemo, str | None]:
    """Return the project root, its memo, and the CWD spelling when queried.

    The root is itself a ``Path.resolve()`` (every component stat'ed) in
    ``get_project_root``, and the path helpers run it once per file. Inside a
    scan pass the memo holds it under a key carrying every input that can
    change the answer -- explicit root, runtime root, CWD and
    ``AMUSSIS_ROOT`` -- so a pass cannot serve another pass's or another
    language child's root. CWD is queried and keyed only when the effective
    root source is absent or relative; an absolute explicit, runtime, or
    ``AMUSSIS_ROOT`` root cannot depend on it. The third item is the fetched
    CWD spelling, or ``None`` when the root did not need one, so CWD-anchored
    callers know whether they still have to query it.
    """
    runtime = current_runtime_context()
    memo = runtime.path_memo
    if not memo.enabled:
        return get_project_root(project_root=project_root), memo, None
    cwd = _cwd() if _root_needs_cwd(project_root, runtime.project_root) else None
    key = (
        "project_root",
        "" if project_root is None else str(project_root),
        "" if runtime.project_root is None else str(runtime.project_root),
        "" if cwd is None else cwd,
        os.environ.get("AMUSSIS_ROOT", ""),
    )
    cached = memo.get(key)
    if isinstance(cached, Path):
        return cached, memo, cwd
    root = get_project_root(project_root=project_root)
    memo.put(key, root)
    return root, memo, cwd


def rel(path: str | Path, *, project_root: str | Path | None = None) -> str:
    """Return a normalized project-relative path for a CWD-anchored input.

    A *relative* ``path`` is interpreted against the process CWD (``Path.resolve``
    semantics), then made relative to the project root. Use this for paths the
    user supplied on the command line or in a shell, where a relative spelling
    means "relative to where I am standing". Only a relative path spelling (or
    a relative root source) needs the CWD; an absolute path under an absolute
    root resolves without querying it.

    Do **not** pass a discovery key (a path already stated relative to the
    project root, e.g. ``"a.js"`` from file discovery or a detector entry); use
    :func:`rel_to_project` for those. Re-anchoring such a key at the CWD makes
    it escape the project (``"../a.js"``) whenever the CWD is not the root.
    """
    root, memo, cwd = _resolve_project_root(project_root)
    p = Path(path)
    # rel() is CWD-anchored only for a relative path spelling; reuse the
    # root's CWD capture when it fetched one, otherwise query it here.
    if memo.enabled and cwd is None and not p.is_absolute():
        cwd = _cwd()
    key = ("rel", str(path), str(root), cwd or "")
    cached = memo.get(key)
    if isinstance(cached, str):
        return cached
    resolved = p.resolve()
    try:
        result = normalize_path_separators(str(resolved.relative_to(root)))
    except ValueError:
        result = normalize_path_separators(safe_relpath(resolved, root))
    memo.put(key, result)
    return result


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
    root, memo, _ = _resolve_project_root(project_root)
    key = ("rel_to_project", str(path), str(root))
    cached = memo.get(key)
    if isinstance(cached, str):
        return cached
    p = Path(path)
    resolved = p.resolve() if p.is_absolute() else (root / p).resolve()
    try:
        result = normalize_path_separators(str(resolved.relative_to(root)))
    except ValueError:
        result = normalize_path_separators(safe_relpath(resolved, root))
    memo.put(key, result)
    return result


def resolve_path(filepath: str, *, project_root: str | Path | None = None) -> str:
    """Resolve a filepath to absolute, handling both relative and absolute."""
    p = Path(filepath)
    memo = current_runtime_context().path_memo
    if p.is_absolute():
        key: tuple[str, ...] = ("resolve_path_abs", filepath)
        cached = memo.get(key)
        if isinstance(cached, str):
            return cached
        resolved = str(p.resolve())
        memo.put(key, resolved)
        return resolved
    root, memo, _ = _resolve_project_root(project_root)
    key = ("resolve_path", filepath, str(root))
    cached = memo.get(key)
    if isinstance(cached, str):
        return cached
    resolved = str((root / filepath).resolve())
    memo.put(key, resolved)
    return resolved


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
    memo = current_runtime_context().path_memo
    if p.is_absolute():
        key: tuple[str, ...] = ("resolve_scan_file_abs", str(p))
        cached = memo.get(key)
        if isinstance(cached, Path):
            return cached
        resolved = p.resolve()
        memo.put(key, resolved)
        return resolved

    root, memo, _ = _resolve_project_root(project_root)
    key = (
        "resolve_scan_file",
        str(filepath),
        "" if scan_root is None else str(scan_root),
        str(root),
    )
    cached = memo.get(key)
    if isinstance(cached, Path):
        return cached
    if scan_root is not None:
        scan_root_path = Path(scan_root)
        scan_root_abs = (
            scan_root_path.resolve()
            if scan_root_path.is_absolute()
            else (root / scan_root_path).resolve()
        )
        scan_candidate = (scan_root_abs / p).resolve()
        if scan_candidate.exists():
            memo.put(key, scan_candidate)
            return scan_candidate

    resolved = (root / p).resolve()
    memo.put(key, resolved)
    return resolved


__all__ = [
    "normalize_path_separators",
    "rel",
    "rel_to_project",
    "resolve_path",
    "resolve_scan_file",
    "safe_relpath",
]
