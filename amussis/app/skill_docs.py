"""Skill-document versioning and install metadata helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.paths import get_project_root

SKILL_VERSION = 21

SKILL_VERSION_RE = re.compile(r"<!--\s*amussis-skill-version:\s*(\d+)\s*-->")
SKILL_OVERLAY_RE = re.compile(r"<!--\s*amussis-overlay:\s*(\w+)\s*-->")

SKILL_BEGIN = "<!-- amussis-begin -->"
SKILL_END = "<!-- amussis-end -->"

SKILL_SEARCH_PATHS = (
    ".factory/skills/amussis/SKILL.md",
    ".agents/skills/amussis/SKILL.md",
    ".claude/skills/amussis/SKILL.md",
    ".opencode/skills/amussis/SKILL.md",
    ".qwen/skills/amussis/SKILL.md",
    ".rovodev/skills/amussis/SKILL.md",
    "AGENTS.md",
    "CLAUDE.md",
    ".cursor/rules/amussis.md",
    ".github/copilot-instructions.md",
)

SKILL_TARGETS: dict[str, tuple[str, str, bool]] = {
    "amp": (".agents/skills/amussis/SKILL.md", "AMP", True),
    "claude": (".claude/skills/amussis/SKILL.md", "CLAUDE", True),
    "opencode": (".opencode/skills/amussis/SKILL.md", "OPENCODE", True),
    "qwen": (".qwen/skills/amussis/SKILL.md", "QWEN", True),
    "codex": (".agents/skills/amussis/SKILL.md", "CODEX", True),
    "cursor": (".cursor/rules/amussis.md", "CURSOR", True),
    "copilot": (".github/copilot-instructions.md", "COPILOT", False),
    "droid": (".factory/skills/amussis/SKILL.md", "DROID", True),
    "rovodev": (".rovodev/skills/amussis/SKILL.md", "ROVODEV", True),
    "windsurf": ("AGENTS.md", "WINDSURF", False),
    "gemini": ("AGENTS.md", "GEMINI", False),
    "hermes": ("AGENTS.md", "HERMES", False),
}

GLOBAL_TARGETS: dict[str, tuple[str, str, str, bool]] = {
    "claude": (".claude/skills/amussis/SKILL.md", "CLAUDE", ".claude", True),
    "codex": (".codex/AGENTS.md", "CODEX", ".codex", False),
    "copilot": (".copilot/skills/amussis/SKILL.md", "COPILOT", ".copilot", True),
    "gemini": (".gemini/skills/amussis/SKILL.md", "GEMINI", ".gemini", True),
    "amp": (".config/agents/skills/amussis/SKILL.md", "AMP", ".config/agents", True),
    "opencode": (
        ".config/opencode/skills/amussis/SKILL.md",
        "OPENCODE",
        ".config/opencode",
        True,
    ),
    "qwen": (".qwen/skills/amussis/SKILL.md", "QWEN", ".qwen", True),
    "rovodev": (
        ".rovodev/skills/amussis/SKILL.md",
        "ROVODEV",
        ".rovodev",
        True,
    ),
}


@dataclass
class SkillInstall:
    """Detected skill document installation."""

    rel_path: str
    version: int
    overlay: str | None
    stale: bool


def _parse_skill_content(rel_path: str, content: str) -> SkillInstall | None:
    """Extract version/overlay metadata from skill file content."""
    version_match = SKILL_VERSION_RE.search(content)
    if not version_match:
        return None
    installed_version = int(version_match.group(1))
    overlay_match = SKILL_OVERLAY_RE.search(content)
    overlay = overlay_match.group(1) if overlay_match else None
    return SkillInstall(
        rel_path=rel_path,
        version=installed_version,
        overlay=overlay,
        stale=installed_version < SKILL_VERSION,
    )


def find_installed_skill() -> SkillInstall | None:
    """Find installed skill document metadata, or None."""
    project_root = get_project_root()
    for rel_path in SKILL_SEARCH_PATHS:
        full = project_root / rel_path
        if not full.is_file():
            continue
        try:
            content = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        install = _parse_skill_content(rel_path, content)
        if install is not None:
            return install
    return None


def _scan_global_installs() -> list[SkillInstall]:
    """Find all globally-installed skill documents."""
    home = Path.home()
    results: list[SkillInstall] = []
    for rel_path, _overlay, _check_dir, _dedicated in GLOBAL_TARGETS.values():
        full = home / rel_path
        if not full.is_file():
            continue
        try:
            content = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        install = _parse_skill_content(f"~/{rel_path}", content)
        if install is not None:
            results.append(install)
    return results


def find_stale_global_installs() -> list[SkillInstall]:
    """Return all globally-installed skill documents that are stale."""
    return [i for i in _scan_global_installs() if i.stale]


def find_any_global_install() -> bool:
    """Return True if any global skill install exists (stale or current)."""
    return bool(_scan_global_installs())


def check_skill_version() -> str | None:
    """Return a warning if installed skill doc is outdated."""
    install = find_installed_skill()
    if install:
        if not install.stale:
            return None
        return (
            f"Your amussis skill document is outdated "
            f"(v{install.version}, current v{SKILL_VERSION}). "
            "Run: amussis update-skill"
        )
    stale_globals = find_stale_global_installs()
    if stale_globals:
        return (
            f"Your global amussis skill is outdated "
            f"(v{stale_globals[0].version}, current v{SKILL_VERSION}). "
            "Run: amussis setup"
        )
    return None


__all__ = [
    "SKILL_VERSION",
    "SKILL_VERSION_RE",
    "SKILL_OVERLAY_RE",
    "SKILL_BEGIN",
    "SKILL_END",
    "SKILL_SEARCH_PATHS",
    "SKILL_TARGETS",
    "GLOBAL_TARGETS",
    "SkillInstall",
    "find_installed_skill",
    "find_stale_global_installs",
    "find_any_global_install",
    "check_skill_version",
]
