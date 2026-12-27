"""Private helpers for :mod:`amussis.base.exec_resolution`.

Split out for module-size headroom: PATH-entry and candidate checks,
child-env override application, and Windows command-string tokenization.
The public surface and its module attributes stay in
:mod:`amussis.base.exec_resolution`.
"""

from __future__ import annotations

from collections.abc import Mapping
import os


def _is_bare_name(tool: str) -> bool:
    """True when *tool* is a bare command name rather than a path."""
    if not isinstance(tool, str) or not tool or tool in {".", ".."}:
        return False
    return not any(char in tool for char in ("\x00", "/", "\\", ":"))


def _at_or_inside(candidate_real: str, root_real: str) -> bool:
    """True when *candidate_real* is at/inside *root_real* (normcase + separator boundary)."""
    candidate = os.path.normcase(candidate_real)
    root = os.path.normcase(root_real)
    if candidate == root:
        return True
    if root.endswith(os.sep):
        return True
    return candidate.startswith(root + os.sep)


def _candidate_spellings(tool: str) -> list[str]:
    """``PATHEXT`` spellings first on Windows, exact name first elsewhere.

    POSIX executables are extensionless, so the bare name leads. On
    Windows it is almost never a PE image (Node ships bare ``npx``
    beside runnable ``npx.CMD``), so try ``PATHEXT`` spellings first
    and keep the bare name as last resort (else WinError 193).
    """
    if "." in tool:
        return [tool]
    extensions = [
        ext if ext.startswith(".") else f".{ext}"
        for ext in (
            part.strip() for part in os.environ.get("PATHEXT", "").split(";")
        )
        if ext and ext != "."
    ]
    spellings = [f"{tool}{ext}" for ext in extensions]
    if os.name == "nt":
        return [*spellings, tool]
    return [tool, *spellings]


def _resolve_scan_root(scan_root: str | os.PathLike[str]) -> str | None:
    """Realpath *scan_root*, or ``None`` when it carries NUL or cannot resolve."""
    try:
        if "\x00" in os.fspath(scan_root):
            return None
        return os.path.realpath(scan_root)
    except (OSError, TypeError, ValueError):
        return None


def _path_entry_outside_root(entry: str, root_real: str) -> bool:
    """True when absolute *entry* realpaths outside *root_real*."""
    if not entry or not os.path.isabs(entry):
        return False
    try:
        entry_real = os.path.realpath(entry)
    except (OSError, ValueError):
        return False
    return not _at_or_inside(entry_real, root_real)


def _resolve_candidate(
    entry: str, spelling: str, root_real: str
) -> str | None:
    """Absolute path of a runnable *spelling* in *entry* outside *root_real*."""
    candidate = os.path.join(entry, spelling)
    try:
        if not os.path.isfile(candidate):
            return None
        if not os.access(candidate, os.X_OK):
            return None
        resolved = os.path.realpath(candidate)
    except (OSError, ValueError):
        return None
    if _at_or_inside(resolved, root_real):
        return None
    return os.path.abspath(candidate)


def _resolve_in_entry(
    entry: str, spellings: list[str], root_real: str
) -> str | None:
    """First runnable candidate in *entry* matching *spellings*."""
    for spelling in spellings:
        resolved = _resolve_candidate(entry, spelling, root_real)
        if resolved is not None:
            return resolved
    return None


def _remove_env_key(source: dict[str, str], key: str) -> None:
    """Remove every case-variant of *key* from *source* in place."""
    upper = key.upper()
    for existing in [name for name in source if name.upper() == upper]:
        source.pop(existing, None)


def _apply_env_overrides(
    source: dict[str, str], overrides: Mapping[str, str | None] | None
) -> None:
    """Apply *overrides* onto *source* in place; ``None`` deletes any casing."""
    if not overrides:
        return
    override_ids = {key.upper() for key in overrides}
    for existing in [
        name for name in source if name.upper() in override_ids
    ]:
        source.pop(existing, None)
    for key, value in overrides.items():
        if value is None:
            _remove_env_key(source, key)
        else:
            source[key] = value


def _strip_scrub_keys(
    source: dict[str, str], scrub_keys_upper: frozenset[str]
) -> None:
    """Remove every key in *scrub_keys_upper* (any casing) from *source*."""
    for key in [
        name for name in source if name.upper() in scrub_keys_upper
    ]:
        source.pop(key, None)


def _next_quote_state(ch: str, quote: str, parts: list[str]) -> str | None:
    """Consume one character inside *quote*; return the next quote state."""
    if ch == quote:
        return None
    parts.append(ch)
    return quote


def _consume_backslashes(
    cmd: str, start: int, state: str | None, parts: list[str]
) -> tuple[int, str | None]:
    """Consume the backslash run at *start*; return next index and quote state."""
    end = start
    while end < len(cmd) and cmd[end] == "\\":
        end += 1
    run = end - start
    if end < len(cmd) and cmd[end] == '"':
        parts.append("\\" * (run // 2))
        if run % 2:
            parts.append('"')
            return end + 1, state
        return end + 1, None if state == '"' else '"'
    parts.append("\\" * run)
    return end, state


def _advance_token(
    cmd: str, i: int, state: str | None, parts: list[str]
) -> tuple[int, str | None]:
    """Consume one character of a Windows command token; return index and state."""
    ch = cmd[i]
    if state == "'":
        return i + 1, _next_quote_state(ch, "'", parts)
    if ch == "\\":
        return _consume_backslashes(cmd, i, state, parts)
    if state == '"':
        return i + 1, _next_quote_state(ch, '"', parts)
    if ch in "\"'":
        return i + 1, ch
    parts.append(ch)
    return i + 1, state


def _consume_token(cmd: str, start: int) -> tuple[str, int]:
    """Consume one Windows command token at *start*; return token and next index."""
    parts: list[str] = []
    state: str | None = None
    i = start
    while i < len(cmd):
        ch = cmd[i]
        if state is None and ch in " \t\r\n":
            break
        i, state = _advance_token(cmd, i, state, parts)
    if state is not None:
        raise ValueError("No closing quotation")
    return "".join(parts), i
