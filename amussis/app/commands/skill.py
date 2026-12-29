"""``amussis skill`` command: install or locate the bundled skill document.

``docs/SKILL.md`` is the only integration paradigm: agent harnesses load the
skill document natively, but each harness keeps its skills in a different
directory. ``skill install`` copies the bundled document into the detected
harness skills directory; ``skill path`` prints the bundled location so a
harness can load it directly without installing anything.

Skill versions are compared as integers. The 0.1.2 release intentionally reset
the skill document counter to 1 from the pre-release lineage (which ended at
53); a pre-reset install stamped above the bundled version is refused as newer
and migrates explicitly with ``--force``.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from amussis.app.skill_docs import SKILL_VERSION, SKILL_VERSION_RE
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import UsageError
from amussis.base.output.emit import emit_document, emit_line

__all__ = ["bundled_scoring_path", "bundled_skill_path", "cmd_skill"]

_SKILL_MARKER = "amussis-skill-version"
_DETECTION_ORDER = (
    Path(".agents") / "skills",
    Path(".claude") / "skills",
    Path(".omp") / "skills",
    Path(".codex") / "skills",
)
_DEFAULT_SKILLS_DIR = _DETECTION_ORDER[0]


def _bundled_doc(name: str) -> Path:
    return Path(__file__).resolve().parent.parent.parent / "data" / "global" / name


def bundled_skill_path() -> Path:
    """Return the bundled skill document's path inside the installed package.

    Resolved from this module's location, never from the working directory,
    so ``skill path`` and ``skill install`` read the shipped copy wherever
    the CLI is invoked from.
    """
    return _bundled_doc("SKILL.md")


def bundled_scoring_path() -> Path:
    """Return the scoring reference bundled beside the skill document."""
    return _bundled_doc("scoring.md")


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

def _install_scoring_reference(target: Path) -> bool:
    """Keep the scoring reference beside the installed skill document.

    SKILL.md points at ``scoring.md`` for the full model, so an install
    that copied only the skill would leave a dangling pointer. Content is
    compared before writing so an idempotent install stays a no-op; the
    returned flag says whether the reference was (re)written.
    """
    bundled = bundled_scoring_path()
    try:
        content = bundled.read_bytes()
    except OSError as exc:
        raise _refuse(
            f"Bundled scoring reference is unreadable at {bundled}: {exc}. "
            "Reinstall amussis."
        ) from exc
    try:
        if target.is_file() and target.read_bytes() == content:
            return False
        safe_write_text(target, content.decode("utf-8"))
        return True
    except (OSError, UnicodeDecodeError) as exc:
        raise _refuse(
            f"Could not install scoring reference at {target}: {exc}. "
            "Choose a writable --path."
        ) from exc


def _read_bundled_skill(bundled: Path) -> str:
    try:
        # Bytes-first decode: text-mode reads apply universal-newline
        # translation, which would silently rewrite a CRLF bundled copy to
        # LF on write. Decoding the raw bytes preserves the shipped bytes;
        # safe_write_text opens with newline="" so they round-trip.
        return bundled.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _refuse(
            f"Bundled skill document is unreadable at {bundled}: {exc}. "
            "Reinstall amussis, or pass a copy of docs/SKILL.md to your harness directly."
        ) from exc


def _read_existing_skill(target: Path, *, force: bool) -> str:
    # Classify lossily: undecodable bytes can carry no version stamp,
    # so a binary foreign file reads as foreign (refused, or replaced
    # under --force) instead of crashing the decode before --force is
    # even consulted.
    try:
        return target.read_bytes().decode("utf-8", errors="replace")
    except OSError as exc:
        if not force:
            raise _refuse(
                f"Existing skill target is unreadable at {target}: {exc}. "
                "Check its permissions, or choose another --path."
            ) from exc
        return ""


def _foreign_skill_refusal(
    target: Path,
    existing: str,
    existing_version: int | None,
    bundled_version: int,
) -> UsageError:
    if existing_version is None and _SKILL_MARKER not in existing:
        return _refuse(
            f"Refusing to overwrite {target}: it is not an amussis skill "
            f"document (no {_SKILL_MARKER!r} marker). "
            "Pass --force to replace it, or choose another --path."
        )
    if existing_version is None:
        return _refuse(
            f"Refusing to overwrite {target}: it carries an "
            f"{_SKILL_MARKER!r} marker but no parseable version stamp. "
            "Pass --force to replace it, or choose another --path."
        )
    return _refuse(
        f"Refusing to overwrite {target}: it is skill v{existing_version}, "
        f"newer than the bundled v{bundled_version}. "
        "If this install predates the 0.1.2 skill-version reset, run "
        "`amussis skill install --force` to adopt the baseline; "
        "otherwise update amussis."
    )


def _classify_existing_target(
    target: Path, bundled_version: int, *, force: bool
) -> tuple[bool, int | None]:
    """Return ``(changed, upgraded_from)`` for an existing install target."""
    if not target.is_file():
        return True, None
    existing = _read_existing_skill(target, force=force)
    existing_version = _target_version(existing)
    if existing_version == bundled_version:
        return False, None
    if existing_version is not None and existing_version < bundled_version:
        return True, existing_version
    if force:
        return True, None
    raise _foreign_skill_refusal(target, existing, existing_version, bundled_version)


def _write_skill_document(target: Path, content: str) -> None:
    try:
        safe_write_text(target, content)
    except OSError as exc:
        raise _refuse(
            f"Could not write skill document to {target}: {exc}. "
            "Choose a writable --path."
        ) from exc


def _emit_install_result(
    args: argparse.Namespace,
    *,
    resolved: str,
    bundled_version: int,
    changed: bool,
    scoring_changed: bool,
    upgraded_from: int | None,
) -> None:
    if getattr(args, "json", False):
        emit_document(
            {
                "action": "install",
                "path": resolved,
                "version": bundled_version,
                "changed": changed,
                "scoring_changed": scoring_changed,
            }
        )
        return

    if not changed:
        suffix = " (scoring reference refreshed)" if scoring_changed else ""
        emit_line(
            f"amussis skill already installed (v{bundled_version}) at {resolved}{suffix}"
        )
    elif upgraded_from is not None:
        emit_line(
            f"amussis skill upgraded (v{upgraded_from} -> v{bundled_version}) at {resolved}"
        )
    else:
        emit_line(f"amussis skill installed (v{bundled_version}) at {resolved}")


def _skill_install(args: argparse.Namespace) -> None:
    bundled = bundled_skill_path()
    content = _read_bundled_skill(bundled)
    bundled_version = _target_version(content)
    if bundled_version is None:
        bundled_version = SKILL_VERSION

    skills_dir = _resolve_skills_dir(getattr(args, "path", None))
    target = skills_dir / "amussis" / "SKILL.md"
    force = bool(getattr(args, "force", False))
    changed, upgraded_from = _classify_existing_target(
        target, bundled_version, force=force
    )

    if changed:
        _write_skill_document(target, content)
    scoring_changed = _install_scoring_reference(target.with_name("scoring.md"))
    _emit_install_result(
        args,
        resolved=str(target.resolve()),
        bundled_version=bundled_version,
        changed=changed,
        scoring_changed=scoring_changed,
        upgraded_from=upgraded_from,
    )


def _skill_path(args: argparse.Namespace) -> None:
    bundled = bundled_skill_path()
    if getattr(args, "json", False):
        emit_document(
            {
                "action": "path",
                "path": str(bundled.resolve()),
                "version": SKILL_VERSION,
            }
        )
        return
    emit_line(f"{bundled.resolve()} (v{SKILL_VERSION})")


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
