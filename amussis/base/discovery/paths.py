"""Public path and snippet helpers used by command/runtime code."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from amussis.base import text_utils as _text_utils
from amussis.base.runtime_state import RuntimeContext, resolve_runtime_context


_default_project_root_cache: tuple[tuple[str, str], Path] | None = None


def _default_project_root() -> Path:
    """Resolve default project root from current environment and CWD.

    Memoized per (input path, cwd): a scan issues thousands of
    ``get_project_root()`` calls against an unchanged environment, and
    ``Path.resolve()`` stats every path component. Keying by the inputs keeps
    the cache correct when a caller changes directory or the env override.
    """
    global _default_project_root_cache
    base = Path(os.environ.get("AMUSSIS_ROOT", Path.cwd()))
    key = (str(base), str(Path.cwd()))
    cached = _default_project_root_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    resolved = base.resolve()
    _default_project_root_cache = (key, resolved)
    return resolved


def get_project_root(
    *,
    project_root: Path | str | None = None,
    runtime: RuntimeContext | None = None,
) -> Path:
    """Return the active project root.

    Priority order:
    1. Explicit ``project_root`` argument
    2. Explicit/ambient ``RuntimeContext.project_root``
    3. Environment/CWD default
    """
    if project_root is not None:
        return Path(project_root).resolve()

    override = resolve_runtime_context(runtime).project_root
    if override is not None:
        return Path(override).resolve()
    return _default_project_root()


def get_default_path(
    *,
    project_root: Path | str | None = None,
    runtime: RuntimeContext | None = None,
) -> Path:
    """Return the legacy ``src/`` fallback scan path.

    Prefer ``get_default_scan_path()`` when the active language's
    ``default_src`` should be honored.  Like it, this falls back to the
    project root when ``<root>/src`` does not exist -- a legacy export must
    not hand a caller a directory that was never there.
    """
    return get_default_scan_path(
        project_root=project_root,
        runtime=runtime,
        default_src="src",
    )


def get_default_scan_path(
    *,
    project_root: Path | str | None = None,
    runtime: RuntimeContext | None = None,
    default_src: str | os.PathLike[str] | None = None,
) -> Path:
    """Return the canonical default scan path for the active runtime.

    The language's ``default_src`` is honoured only when it names a directory
    that exists.  A project whose sources live at its own root -- a flat
    Python package, a single-file Rust crate, a Go module -- has no ``src/``,
    and returning ``<root>/src`` there invents a directory the user never
    mentioned.  Every command that resolves a defaulted ``--path`` then
    refuses to run at all ("scan --path must point to an existing directory:
    <root>/src") against a target that was perfectly readable, so the
    language's own default blocked the language.

    The project root is the fallback: it always exists (the caller is
    standing in it) and it is where a root-level project keeps its sources.
    """
    root = get_project_root(project_root=project_root, runtime=runtime)
    candidate = root / Path(default_src or "src")
    return candidate if candidate.is_dir() else root


def get_src_path(
    *,
    project_root: Path | str | None = None,
    runtime: RuntimeContext | None = None,
) -> Path:
    """Return the configured source root directory."""
    return get_project_root(project_root=project_root, runtime=runtime) / os.environ.get(
        "AMUSSIS_SRC", "src"
    )


class _PathProxy(os.PathLike[str]):
    """Backwards-compatible dynamic path reference."""

    def __init__(self, resolver: Callable[[], Path]) -> None:
        self._resolver = resolver

    def _path(self) -> Path:
        return self._resolver()

    def __fspath__(self) -> str:
        return str(self._path())

    def __str__(self) -> str:
        return str(self._path())

    def __repr__(self) -> str:
        return repr(self._path())

    def __truediv__(self, other: str | os.PathLike[str]) -> Path:
        return self._path() / other

    def __rtruediv__(self, other: str | os.PathLike[str]) -> Path:
        return Path(other) / self._path()

    def __eq__(self, other: object) -> bool:
        return self._path() == other

    def __hash__(self) -> int:
        return hash(self._path())

    def __getattr__(self, name: str) -> object:
        return getattr(self._path(), name)


PROJECT_ROOT = _PathProxy(get_project_root)
DEFAULT_PATH = _PathProxy(get_default_path)
SRC_PATH = _PathProxy(get_src_path)


def read_code_snippet(
    filepath: str,
    line: int,
    context: int = 1,
    *,
    project_root: Path | str | None = None,
) -> str | None:
    """Read a snippet around a 1-based line number."""
    return _text_utils.read_code_snippet(
        filepath,
        line,
        context,
        project_root=(
            Path(project_root).resolve()
            if project_root is not None
            else get_project_root()
        ),
    )


def is_within(path: Path, root: Path) -> bool:
    """True when *path* is *root* or lies at or under it.

    Lexical containment, like ``Path.is_relative_to``: ``..`` is an ordinary
    component, so callers that need symlink or dot-segment resolution apply
    it to their inputs first (each caller's policy differs, so resolution is
    not bundled here).  ``os.path.commonpath`` compares canonical strings,
    which adds two things ``is_relative_to`` lacks: a case-insensitive
    filesystem (Windows) compares case-folded, and mixed absolute/relative
    input or a different drive raises ``ValueError`` that reads as outside.
    """
    try:
        return os.path.commonpath(
            [os.path.normcase(str(root)), os.path.normcase(str(path))]
        ) == os.path.normcase(str(root))
    except ValueError:
        return False


def read_contained_code_snippet(
    filepath: str,
    line: int,
    context: int = 1,
    *,
    project_root: Path | str | None = None,
) -> str | None:
    """Read a snippet only when *filepath* resolves inside the project root.

    ``read_code_snippet`` deliberately honours absolute paths and trusts
    relative ones; issue entries come from persisted state and are untrusted,
    so rendering them must not reach host files outside the project.  The
    containment check runs on the *resolved* path, which refuses ``..``
    escapes and in-project symlinks whose target lies outside the root.

    ``line`` is persisted alongside the path, so a non-integer (including a
    ``bool``, which is an ``int`` subclass) is refused here rather than raising
    a comparison error inside the generic reader.
    """
    if not isinstance(filepath, str):
        return None
    if not isinstance(line, int) or isinstance(line, bool):
        return None
    root = get_project_root(project_root=project_root)
    try:
        candidate = Path(filepath)
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (root / candidate).resolve()
        )
    except (OSError, RuntimeError, ValueError):
        return None
    if not is_within(resolved, root):
        return None
    return read_code_snippet(str(resolved), line, context, project_root=root)


def get_area(filepath: str, *, min_depth: int = 2) -> str:
    """Derive an area name from a file path (generic: first 2 components)."""
    text = (filepath or "").strip()
    if not text:
        return "(unknown)"
    parts = Path(text).parts
    if not parts:
        return "(unknown)"
    return "/".join(parts[:2]) if len(parts) >= min_depth else parts[0]


__all__ = [
    "PROJECT_ROOT",
    "DEFAULT_PATH",
    "SRC_PATH",
    "get_area",
    "get_project_root",
    "get_default_path",
    "is_within",
    "get_default_scan_path",
    "get_src_path",
    "read_code_snippet",
    "read_contained_code_snippet",
]
