"""``amussis skill`` command: install or locate the bundled skill document.

``docs/SKILL.md`` is the only integration paradigm: agent harnesses load the
skill document natively, but each harness keeps its skills in a different
directory. ``skill install`` copies the bundled document into the detected
harness skills directory; ``skill path`` prints the bundled location so a
harness can load it directly without installing anything.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from amussis.app.skill_docs import SKILL_VERSION, SKILL_VERSION_RE
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import UsageError
from amussis.base.output.emit import emit_document, emit_line

__all__ = ["bundled_skill_path", "cmd_skill"]

_SKILL_MARKER = "amussis-skill-version"
_DETECTION_ORDER = (
    Path(".agents") / "skills",
    Path(".claude") / "skills",
    Path(".omp") / "skills",
    Path(".codex") / "skills",
)
_DEFAULT_SKILLS_DIR = _DETECTION_ORDER[0]


def bundled_skill_path() -> Path:
    """Return the bundled skill document's path inside the installed package.

    Resolved from this module's location, never from the working directory,
    so ``skill path`` and ``skill install`` read the shipped copy wherever
    the CLI is invoked from.
    """
    return (
        Path(__file__).resolve().parent.parent.parent / "data" / "global" / "SKILL.md"
    )


def _resolve_skills_dir(explicit: str | None) -> Path:
    """Resolve the harness skills directory for an install target.

    An explicit ``--path`` wins. Otherwise the first harness skills
    directory that already exists under the working directory wins, in
    ``_DETECTION_ORDER``; when none exists the default (``.agents/skills``)
    is returned and created by the write.
    """
    if explicit is not None:
        return Path(explicit)
    cwd = Path.cwd()
    for candidate in _DETECTION_ORDER:
        if (cwd / candidate).is_dir():
            return cwd / candidate
    return cwd / _DEFAULT_SKILLS_DIR


def _target_version(text: str) -> int | None:
    """Return the version stamp in *text*, or ``None`` when unstamped."""
    match = SKILL_VERSION_RE.search(text)
    return int(match.group(1)) if match else None


def _refuse(message: str) -> UsageError:
    return UsageError(message)


def _bundled_document() -> tuple[Path, bytes, str, int]:
    """Return the bundled skill's path, raw bytes, text, and stamped version."""
    bundled = bundled_skill_path()
    try:
        # Bytes-first decode: text-mode reads apply universal-newline
        # translation, which would silently rewrite a CRLF bundled copy to
        # LF on write. Decoding the raw bytes preserves the shipped bytes;
        # safe_write_text opens with newline="" so they round-trip.
        raw = bundled.read_bytes()
        content = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _refuse(
            f"Bundled skill document is unreadable at {bundled}: {exc}. "
            "Reinstall amussis, or pass a copy of docs/SKILL.md to your harness directly."
        ) from exc
    version = _target_version(content)
    if version is None:
        version = SKILL_VERSION
    return bundled, raw, content, version


def _skill_install(args: argparse.Namespace) -> None:
    _bundled, bundled_bytes, content, bundled_version = _bundled_document()

    skills_dir = _resolve_skills_dir(getattr(args, "path", None))
    target = skills_dir / "amussis" / "SKILL.md"
    force = bool(getattr(args, "force", False))

    changed = True
    upgraded_from: int | None = None
    refreshed = False
    if target.is_file():
        # Classify lossily: undecodable bytes can carry no version stamp,
        # so a binary foreign file reads as foreign (refused, or replaced
        # under --force) instead of crashing the decode before --force is
        # even consulted.
        existing_bytes: bytes | None = None
        try:
            existing_bytes = target.read_bytes()
            existing = existing_bytes.decode("utf-8", errors="replace")
        except OSError as exc:
            if not force:
                raise _refuse(
                    f"Existing skill target is unreadable at {target}: {exc}. "
                    "Check its permissions, or choose another --path."
                ) from exc
            existing = ""
        existing_version = _target_version(existing)
        if existing_version is not None and existing_version == bundled_version:
            if existing_bytes == bundled_bytes:
                changed = False
            else:
                refreshed = True
        elif existing_version is not None and existing_version < bundled_version:
            upgraded_from = existing_version
        elif not force:
            if existing_version is None and _SKILL_MARKER not in existing:
                raise _refuse(
                    f"Refusing to overwrite {target}: it is not an amussis skill "
                    f"document (no {_SKILL_MARKER!r} marker). "
                    "Pass --force to replace it, or choose another --path."
                )
            if existing_version is None:
                raise _refuse(
                    f"Refusing to overwrite {target}: it carries an "
                    f"{_SKILL_MARKER!r} marker but no parseable version stamp. "
                    "Pass --force to replace it, or choose another --path."
                )
            raise _refuse(
                f"Refusing to overwrite {target}: it is skill v{existing_version}, "
                f"newer than the bundled v{bundled_version}. "
                "Pass --force to replace it, or update amussis."
            )

    if changed:
        try:
            safe_write_text(target, content)
        except OSError as exc:
            raise _refuse(
                f"Could not write skill document to {target}: {exc}. "
                "Choose a writable --path."
            ) from exc

    resolved = str(target.resolve())
    if getattr(args, "json", False):
        emit_document(
            {
                "action": "install",
                "path": resolved,
                "version": bundled_version,
                "changed": changed,
            }
        )
        return

    if not changed:
        emit_line(f"amussis skill already installed (v{bundled_version}) at {resolved}")
    elif upgraded_from is not None:
        emit_line(
            f"amussis skill upgraded (v{upgraded_from} -> v{bundled_version}) at {resolved}"
        )
    elif refreshed:
        emit_line(f"amussis skill refreshed (v{bundled_version}) at {resolved}")
    else:
        emit_line(f"amussis skill installed (v{bundled_version}) at {resolved}")


def _skill_path(args: argparse.Namespace) -> None:
    bundled, _raw, _content, bundled_version = _bundled_document()
    if getattr(args, "json", False):
        emit_document(
            {
                "action": "path",
                "path": str(bundled.resolve()),
                "version": bundled_version,
            }
        )
        return
    emit_line(f"{bundled.resolve()} (v{bundled_version})")


def cmd_skill(args: argparse.Namespace) -> None:
    """Dispatch ``amussis skill`` to its install/path action."""
    action = getattr(args, "skill_action", None)
    if action == "install":
        _skill_install(args)
        return
    if action == "path":
        _skill_path(args)
        return
    raise _refuse(
        "amussis skill needs an action: install or path. "
        "Run `amussis skill install` or `amussis skill path`."
    )
