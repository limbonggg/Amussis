"""Resolve tool executables without letting the scanned tree answer.

``shutil.which`` is the wrong lookup for any tool executed with the scan
root as the working directory: on Windows it prepends the current directory
to the search, and ``CreateProcess`` tries the current directory before
``PATH``, so a repository shipping ``ruff.exe`` (or ``git.exe``,
``lint-imports``) at the scan root would have its binary executed. Empty,
``.``, and relative ``PATH`` entries mean "the current directory" to the OS
loader on every platform, which is the same hole without Windows.

:func:`resolve_tool_path` is the replacement: it searches ``PATH`` entries
only, skips every entry that could mean "here", and refuses anything at or
inside the scan root, so a hostile repository can neither plant the binary
nor the directory it is found in. Anything the function cannot reason about
-- an unresolvable root, an entry it cannot stat -- fails closed to ``None``.

Callers that have a ``sys.executable -m`` launcher should still prefer it:
the launcher never consults ``PATH`` at all. Use this helper only for tools
with no module arm (``git``), or as the second choice behind the launcher.
"""

from __future__ import annotations

import os

__all__ = ["resolve_tool_path"]


def resolve_tool_path(
    tool: str, scan_root: str | os.PathLike[str], *, path: str | None = None
) -> str | None:
    """Resolve *tool* to an absolute path outside *scan_root*, or ``None``.

    Only absolute ``PATH`` entries are searched: empty entries, ``.``, and
    relative entries all mean "the current directory" to the OS loader, so
    they are skipped on every platform -- not just on Windows, where
    ``shutil.which`` additionally prepends the working directory itself.

    A candidate is refused when it is at or inside *scan_root* after symlink
    resolution, and so is any ``PATH`` entry at or inside *scan_root*: the
    repository owns that tree, so nothing in it is a trustworthy answer.

    *tool* must be a bare command name (``"ruff"``, ``"git"``). Anything
    carrying a directory part, drive syntax, or NUL is rejected: resolving a
    path would let the caller smuggle the scanned tree back into the lookup
    this function exists to prevent.

    *path* overrides ``PATH`` (as in :func:`shutil.which`); ``PATHEXT``
    suffixes are tried when *tool* has no extension, which is what makes the
    Windows ``ruff`` -> ``ruff.exe`` step work -- and what makes it testable
    off Windows by setting ``PATHEXT`` in the environment.

    Returns the fully resolved absolute path, so the string the caller
    executes is the string that was checked -- never a relative spelling or
    a symlink whose target was not judged.
    """
    if not _is_bare_name(tool):
        return None
    try:
        # ``realpath`` raises on a NUL-bearing path on POSIX but not on
        # Windows, where it returns the string back. A path with a NUL cannot
        # name a location, so it can never be resolved: fail closed explicitly
        # rather than let the containment check compare against garbage.
        if "\x00" in os.fspath(scan_root):
            return None
        root = os.path.realpath(scan_root)
    except (OSError, TypeError, ValueError):
        return None
    search = path if path is not None else os.environ.get("PATH", os.defpath)
    spellings = _candidate_spellings(tool)
    for entry in search.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            # Empty, ".", and relative entries resolve against the working
            # directory -- exactly the lookup being refused here.
            continue
        try:
            entry_real = os.path.realpath(entry)
        except (OSError, ValueError):
            continue
        if _at_or_inside(entry_real, root):
            continue
        for spelling in spellings:
            candidate = os.path.join(entry, spelling)
            try:
                if not os.path.isfile(candidate):
                    continue
                if not os.access(candidate, os.X_OK):
                    continue
                resolved = os.path.realpath(candidate)
            except (OSError, ValueError):
                continue
            if _at_or_inside(resolved, root):
                continue
            return resolved
    return None


def _is_bare_name(tool: str) -> bool:
    """True when *tool* is a bare command name rather than a path."""
    if not isinstance(tool, str) or not tool or tool in {".", ".."}:
        return False
    # "/" and "\\" are directory separators (one per platform family), ":"
    # is drive syntax on Windows, NUL never belongs in a path. No real tool
    # is named with any of them, so reject on every platform.
    return not any(char in tool for char in ("\x00", "/", "\\", ":"))


def _at_or_inside(candidate_real: str, root_real: str) -> bool:
    """True when resolved *candidate_real* is at or inside *root_real*.

    ``normcase`` makes the comparison case-insensitive where the platform
    is; the separator boundary keeps ``<root>-evil`` from matching ``<root>``.
    """
    candidate = os.path.normcase(candidate_real)
    root = os.path.normcase(root_real)
    if candidate == root:
        return True
    if root.endswith(os.sep):
        # The tree is the whole volume (``/``, ``C:\\``): everything is inside.
        return True
    return candidate.startswith(root + os.sep)


def _candidate_spellings(tool: str) -> list[str]:
    """Exact name first, then ``PATHEXT`` spellings when extensionless."""
    if "." in tool:
        return [tool]
    # Split on ";" unconditionally: that is the PATHEXT separator on Windows
    # (``os.pathsep`` there), and off Windows PATHEXT only exists in tests
    # simulating Windows, which join it the Windows way.
    extensions = [
        ext if ext.startswith(".") else f".{ext}"
        for ext in (
            part.strip() for part in os.environ.get("PATHEXT", "").split(";")
        )
        if ext and ext != "."
    ]
    return [tool, *(f"{tool}{ext}" for ext in extensions)]
