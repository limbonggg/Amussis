"""update-skill command: install or update the amussis skill document."""

from __future__ import annotations

import argparse
import sys
from importlib.resources import files
from pathlib import Path

from amussis.app.skill_docs import (
    GLOBAL_TARGETS,
    SKILL_BEGIN,
    SKILL_END,
    SKILL_TARGETS,
    SKILL_VERSION,
    SKILL_VERSION_RE,
    SkillInstall,
    find_installed_skill,
)
from amussis.base.exception_sets import (
    CommandError,
    EXIT_BLOCKED,
    EXIT_FAILURE,
    EXIT_USAGE,
    UsageError,
)
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import colorize

#: The skill documents ship inside the wheel. ``make sync-docs`` copies the
#: hand-authored ``docs/*.md`` sources here verbatim, and
#: ``tests/commands/test_bundled_sync.py`` byte-pins the two, so this package is
#: the same content the repository publishes -- only version-matched to the
#: running tool and reachable offline.
#:
#: This command used to fetch it over HTTPS from ``raw.githubusercontent.com``
#: instead, which made it fail for *every* interface, every time: the URL named
#: a repository that is not anonymously readable (404 on the raw path, 401 on
#: ``git ls-remote``), so ``amussis update-skill windsurf`` exited 1 with
#: "Download failed: HTTP Error 404: Not Found" while the identical bytes sat in
#: the installed package. Downloading the current release's skill text from
#: ``main`` was also incoherent on its own terms: a pinned install would receive
#: overlays written for a different version of the tool.
RESOURCE_PACKAGE = "amussis.data.global"


def _bundled_skill_text(filename: str) -> str:
    """Read skill document *filename* out of the installed package."""
    try:
        return files(RESOURCE_PACKAGE).joinpath(filename).read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, OSError) as exc:
        raise CommandError(
            f"Bundled skill resource {filename!r} is unavailable in this install.\n"
            "  Reinstall amussis, or in a source checkout run `make sync-docs` "
            "to refresh amussis/data/global/ from docs/."
        ) from exc


def _emit_prose(colorize_fn, text: str, style: str) -> None:
    """One status line on stderr, coloured for the stream it actually lands on.

    ``update-skill`` has no machine-output channel, so stdout stays empty and a
    wrapper can redirect the prose without corrupting anything it parses. The
    progress and failure lines used to print to stdout while the final error
    went to stderr, so the same outcome was split across both streams.
    """
    print(colorize_fn(text, style, stream=sys.stderr), file=sys.stderr)


def _build_section(skill_content: str, overlay_content: str | None) -> str:
    """Assemble the complete skill section from the base document and overlay."""
    parts = [skill_content.rstrip()]
    if overlay_content:
        parts.append(overlay_content.rstrip())
    return "\n\n".join(parts) + "\n"


# Interfaces whose skill systems parse YAML frontmatter and require ``---``
# to appear on the very first line of the file.
_FRONTMATTER_FIRST_INTERFACES = frozenset({"amp", "codex", "qwen"})


def _ensure_frontmatter_first(content: str) -> str:
    """Move YAML frontmatter to the top if HTML comments precede it.

    Some skill systems (e.g. AMP) require ``---`` on line 1 for frontmatter
    parsing.  SKILL.md ships with ``<!-- amussis-begin -->`` and a version
    comment before the ``---`` block.  This function relocates those HTML
    comment lines to just after the closing ``---``.
    """
    lines = content.split("\n")

    # Find the opening ``---``.
    fm_start = None
    for i, line in enumerate(lines):
        if line.strip() == "---":
            fm_start = i
            break
    if fm_start is None or fm_start == 0:
        return content  # already fine or no frontmatter

    # Collect the HTML-comment lines that precede the frontmatter.
    prefix_lines = lines[:fm_start]

    # Find the closing ``---``.
    fm_end = None
    for i, line in enumerate(lines[fm_start + 1 :], fm_start + 1):
        if line.strip() == "---":
            fm_end = i
            break
    if fm_end is None:
        return content  # malformed frontmatter, leave untouched

    # Reassemble: frontmatter first, then the prefix lines, then the rest.
    reordered = (
        lines[fm_start : fm_end + 1]
        + prefix_lines
        + lines[fm_end + 1 :]
    )
    return "\n".join(reordered)


def _replace_section(file_content: str, new_section: str) -> str:
    """Replace the amussis section in a shared file, preserving surrounding content.

    Uses first ``<!-- amussis-begin -->`` and last ``<!-- amussis-end -->``
    so the overlay (which also has an end marker) is captured correctly.

    Raises ``CommandError`` if the file already contains amussis content
    (detected by the version marker) but is missing the begin/end markers —
    this prevents silently appending duplicate content.
    """
    begin = file_content.find(SKILL_BEGIN)
    end = file_content.rfind(SKILL_END)
    if begin == -1 or end == -1:
        # Check if the file already has amussis content without markers.
        if SKILL_VERSION_RE.search(file_content):
            raise UsageError(
                "This file already contains amussis skill content but is "
                "missing <!-- amussis-begin --> / <!-- amussis-end --> "
                "markers. Please add these markers around the existing "
                "amussis section, or remove the old content first."
            )
        # No section markers and no existing content — append (first install).
        return file_content.rstrip() + "\n\n" + new_section

    before = file_content[:begin]
    after = file_content[end + len(SKILL_END):]
    before = before.rstrip() + "\n\n" if before.strip() else ""
    after = "\n" + after.lstrip("\n") if after.strip() else "\n"
    return before + new_section + after


def resolve_interface(
    explicit: str | None = None,
    install: SkillInstall | None = None,
) -> str | None:
    """Resolve which interface to update.

    Uses the explicit argument if given, otherwise infers from an existing
    install's overlay marker or file path.
    """
    if explicit:
        return explicit.lower()

    if install is None:
        install = find_installed_skill()
    if not install:
        return None

    if install.overlay:
        return install.overlay.lower()

    for name, (target, _overlay, _ded) in SKILL_TARGETS.items():
        if target == install.rel_path:
            return name
    return None


def _refuse_overlay_outside_root(target_path: Path, root: Path) -> None:
    """Refuse a project overlay whose real location leaves the project.

    ``update-skill`` writes ``<root>/.claude/skills/...`` and the other
    interfaces' overlay roots, and both ``mkdir(parents=True)`` and
    ``safe_write_text`` follow a symlinked directory. A repository can ship
    ``.claude -> /elsewhere``; measured before this check: the command exited 0,
    wrote ``skills/amussis/SKILL.md`` outside, and printed the in-project
    path. The content is our own skill text, not arbitrary bytes, but a
    repo-chosen write outside the project is still the class the ``.amussis``
    guard exists for. A personal copy shared across projects is spelled
    ``amussis setup --interface <name>``, which writes outside by design.
    """
    try:
        resolved = target_path.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        raise CommandError(
            f"Refusing to install the skill outside the project: {target_path} "
            f"resolves to {resolved}, outside {root}.\n"
            "  A repository can ship that symlink. Remove it and rerun, or\n"
            "  install a personal copy with: amussis setup --interface <name>",
            exit_code=EXIT_BLOCKED,
        ) from None


def _update_installed_skill_with_deps(
    interface: str,
    *,
    content_fn,
    get_project_root_fn,
    safe_write_text_fn,
    colorize_fn,
) -> bool:
    """Install the skill document for *interface* from bundled content."""
    target_rel, overlay_name, dedicated = SKILL_TARGETS[interface]
    target_path = get_project_root_fn() / target_rel

    # Before reading anything: a refused layout should cost nothing.
    _refuse_overlay_outside_root(target_path, get_project_root_fn())

    _emit_prose(colorize_fn, f"Installing bundled skill document ({interface})...", "dim")
    _emit_prose(colorize_fn, f"Project skill target: {target_path}", "dim")
    skill_content = content_fn("SKILL.md")
    overlay_content = content_fn(f"{overlay_name}.md") if overlay_name else None

    if "amussis-skill-version" not in skill_content:
        _emit_prose(
            colorize_fn,
            "Bundled SKILL.md doesn't look like a skill document.",
            "red",
        )
        return False

    new_section = _build_section(skill_content, overlay_content)
    if interface in _FRONTMATTER_FIRST_INTERFACES:
        new_section = _ensure_frontmatter_first(new_section)

    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if dedicated:
            result = new_section
        elif target_path.is_file():
            existing = target_path.read_text(encoding="utf-8", errors="replace")
            result = _replace_section(existing, new_section)
        else:
            result = new_section

        safe_write_text_fn(target_path, result)
    except OSError as exc:
        hint = (
            "update-skill installs into the current directory (or AMUSSIS_ROOT). "
            "Run it from your project directory, or set AMUSSIS_ROOT to that directory."
        )
        if interface in GLOBAL_TARGETS:
            hint += (
                " For a personal skill shared across projects, run: "
                f"amussis setup --interface {interface}"
            )
        raise UsageError(f"Cannot install skill at {target_path}: {exc}\n{hint}") from exc

    version_match = SKILL_VERSION_RE.search(new_section)
    version = version_match.group(1) if version_match else "?"
    _emit_prose(
        colorize_fn,
        f"Updated {target_rel} (v{version}, tool expects v{SKILL_VERSION})",
        "green",
    )
    return True


def update_installed_skill(interface: str) -> bool:
    """Install the skill document for the given interface from bundled content.

    Returns True on success, False on failure. Prints status messages.
    """
    return _update_installed_skill_with_deps(
        interface,
        content_fn=_bundled_skill_text,
        get_project_root_fn=get_project_root,
        safe_write_text_fn=safe_write_text,
        colorize_fn=colorize,
    )


def _run_cmd_update_skill(
    args: argparse.Namespace,
    *,
    resolve_interface_fn,
    update_installed_skill_fn,
    colorize_fn,
) -> None:
    """Run the update-skill command with injectable package seams."""
    interface = resolve_interface_fn(getattr(args, "interface", None))

    if not interface:
        _emit_prose(colorize_fn, "No installed skill document found.", "yellow")
        names = ", ".join(sorted(SKILL_TARGETS))
        _emit_prose(colorize_fn, f"Install with: amussis update-skill <{names}>", "dim")
        _emit_prose(
            colorize_fn,
            "Run from your project directory, or set AMUSSIS_ROOT to it.",
            "dim",
        )
        _emit_prose(
            colorize_fn,
            "For personal skills, use: amussis setup --interface <interface>",
            "dim",
        )
        # An agent that ran this and got exit 0 would report the install as done;
        # nothing was written. This is the first command the README tells it to run.
        raise CommandError(
            "No installed skill document was found or updated.",
            exit_code=EXIT_USAGE,
        )

    if interface not in SKILL_TARGETS:
        names = ", ".join(sorted(SKILL_TARGETS))
        raise CommandError(
            f"Unknown interface '{interface}'. Available: {names}",
            exit_code=EXIT_USAGE,
        )

    updated = update_installed_skill_fn(interface)
    if not updated:
        # The content seam reports failure by return value; swallow it and the
        # command exits 0 having written nothing. Checked truthily because the
        # seam is duck-typed and may return None.
        raise CommandError(
            f"Failed to update the {interface} skill document.",
            exit_code=EXIT_FAILURE,
        )


def cmd_update_skill(args: argparse.Namespace) -> None:
    """Install or update the amussis skill document."""
    _run_cmd_update_skill(
        args,
        resolve_interface_fn=resolve_interface,
        update_installed_skill_fn=update_installed_skill,
        colorize_fn=colorize,
    )
