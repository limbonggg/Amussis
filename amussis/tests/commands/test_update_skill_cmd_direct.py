"""Direct coverage tests for the update-skill command module."""

from __future__ import annotations

import argparse
import errno
from pathlib import Path

import pytest

import amussis.app.commands.update_skill.cmd as update_skill_cmd_mod
from amussis.base.exception_sets import CommandError, EXIT_BLOCKED, EXIT_USAGE


def test_update_skill_helper_functions_cover_frontmatter_resolution_and_replace() -> None:
    content = (
        "<!-- amussis-begin -->\n"
        "<!-- version -->\n"
        "---\n"
        "name: skill\n"
        "---\n"
        "body\n"
    )
    reordered = update_skill_cmd_mod._ensure_frontmatter_first(content)
    assert reordered.startswith("---\nname: skill\n---\n")
    assert "<!-- amussis-begin -->" in reordered

    section = update_skill_cmd_mod._build_section("skill body\n", "overlay body\n")
    assert section == "skill body\n\noverlay body\n"

    replaced = update_skill_cmd_mod._replace_section(
        f"prefix\n\n{update_skill_cmd_mod.SKILL_BEGIN}\nold\n{update_skill_cmd_mod.SKILL_END}\n",
        "new section\n",
    )
    assert "prefix" in replaced
    assert "new section" in replaced
    assert "old" not in replaced


def test_resolve_interface_prefers_explicit_then_install_metadata(monkeypatch) -> None:
    assert update_skill_cmd_mod.resolve_interface("CoDeX") == "codex"

    install = update_skill_cmd_mod.SkillInstall(
        rel_path=".claude/skills/amussis/SKILL.md",
        version=5,
        overlay="windsurf",
        stale=False,
    )
    assert update_skill_cmd_mod.resolve_interface(None, install=install) == "windsurf"

    inferred = update_skill_cmd_mod.SkillInstall(
        rel_path=".cursor/rules/amussis.md",
        version=5,
        overlay=None,
        stale=False,
    )
    monkeypatch.setattr(update_skill_cmd_mod, "find_installed_skill", lambda: inferred)
    assert update_skill_cmd_mod.resolve_interface() == "cursor"


def test_update_installed_skill_handles_bundled_content_and_shared_file_write(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    skill_content = (
        "<!-- amussis-begin -->\n"
        "<!-- amussis-skill-version: 5 -->\n"
        "---\n"
        "name: amussis\n"
        "---\n"
        "body\n"
        "<!-- amussis-end -->\n"
    )
    overlay_content = "overlay text\n"
    writes: list[tuple[Path, str]] = []
    target = tmp_path / ".agents" / "skills" / "amussis" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("prefix only", encoding="utf-8")

    monkeypatch.setattr(
        update_skill_cmd_mod,
        "_bundled_skill_text",
        lambda filename: skill_content if filename == "SKILL.md" else overlay_content,
    )
    monkeypatch.setattr(update_skill_cmd_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(
        update_skill_cmd_mod,
        "safe_write_text",
        lambda path, text: writes.append((path, text)) or path.write_text(text, encoding="utf-8"),
    )
    monkeypatch.setattr(update_skill_cmd_mod, "colorize", lambda text, _style, **_kw: text)

    assert update_skill_cmd_mod.update_installed_skill("codex") is True
    assert writes and writes[-1][0] == target
    written = target.read_text(encoding="utf-8")
    assert written.startswith("---\nname: amussis\n---\n")
    assert "overlay text" in written
    # The prose is stderr: `update-skill` has no machine-output channel, so a
    # wrapper can capture stdout without the status lines landing in it.
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Updated .agents/skills/amussis/SKILL.md" in captured.err


def _skill_document() -> str:
    return (
        "<!-- amussis-begin -->\n"
        "<!-- amussis-skill-version: 5 -->\n"
        "---\n"
        "name: amussis\n"
        "---\n"
        "body\n"
        "<!-- amussis-end -->\n"
    )


def test_update_skill_refuses_an_overlay_link_outside_the_project(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """A repo-shipped ``.claude -> /elsewhere`` must not receive the write.

    Measured before this check: the command exited 0, wrote
    ``skills/amussis/SKILL.md`` outside, and printed the in-project path.
    """
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (project / ".claude").symlink_to(outside, target_is_directory=True)
    reads: list[str] = []

    monkeypatch.setattr(
        update_skill_cmd_mod,
        "_bundled_skill_text",
        lambda filename: reads.append(filename) or _skill_document(),
    )
    monkeypatch.setattr(update_skill_cmd_mod, "get_project_root", lambda: project)
    monkeypatch.setattr(update_skill_cmd_mod, "colorize", lambda text, _style, **_kw: text)

    with pytest.raises(CommandError) as excinfo:
        update_skill_cmd_mod.update_installed_skill("claude")

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "outside the project" in str(excinfo.value)
    assert "amussis setup --interface" in str(excinfo.value)
    assert list(outside.iterdir()) == []
    assert reads == [], "the layout should be refused before any content is read"


def test_update_skill_allows_an_overlay_link_inside_the_project(
    monkeypatch, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    shared = project / "shared-claude"
    project.mkdir()
    shared.mkdir()
    (project / ".claude").symlink_to(shared, target_is_directory=True)
    writes: list[Path] = []

    monkeypatch.setattr(
        update_skill_cmd_mod, "_bundled_skill_text", lambda _filename: _skill_document()
    )
    monkeypatch.setattr(update_skill_cmd_mod, "get_project_root", lambda: project)
    monkeypatch.setattr(
        update_skill_cmd_mod,
        "safe_write_text",
        lambda path, text: writes.append(path) or path.write_text(text, encoding="utf-8"),
    )
    monkeypatch.setattr(update_skill_cmd_mod, "colorize", lambda text, _style, **_kw: text)

    assert update_skill_cmd_mod.update_installed_skill("claude") is True
    written = shared / "skills" / "amussis" / "SKILL.md"
    assert written.is_file()
    assert writes == [project / ".claude" / "skills" / "amussis" / "SKILL.md"]


def test_cmd_update_skill_handles_missing_and_unknown_interfaces(monkeypatch, capsys) -> None:
    monkeypatch.setattr(update_skill_cmd_mod, "resolve_interface", lambda _explicit=None: None)
    monkeypatch.setattr(update_skill_cmd_mod, "colorize", lambda text, _style, **_kw: text)
    # Nothing installed and nothing written: exit 0 would report a successful
    # install to an agent that ran the first command the README tells it to run.
    with pytest.raises(CommandError) as excinfo:
        update_skill_cmd_mod.cmd_update_skill(argparse.Namespace(interface=None))
    assert excinfo.value.exit_code == EXIT_USAGE
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "No installed skill document found." in captured.err

    monkeypatch.setattr(
        update_skill_cmd_mod,
        "resolve_interface",
        lambda _explicit=None: "unknown_thing",
    )
    with pytest.raises(CommandError) as excinfo:
        update_skill_cmd_mod.cmd_update_skill(argparse.Namespace(interface=None))
    assert "Unknown interface 'unknown_thing'." in str(excinfo.value)
    assert excinfo.value.exit_code == EXIT_USAGE


@pytest.mark.parametrize("operation", ["mkdir", "read_text", "write"])
@pytest.mark.parametrize("interface", ["copilot", "windsurf"])
def test_update_skill_reports_filesystem_errors(
    monkeypatch, tmp_path: Path, capsys, operation: str, interface: str,
) -> None:
    target = tmp_path / update_skill_cmd_mod.SKILL_TARGETS[interface][0]
    target.parent.mkdir(parents=True, exist_ok=True)
    original = "# Existing instructions\n"
    target.write_text(original, encoding="utf-8")
    error = PermissionError(errno.EACCES, "Permission denied", str(target))

    def fail(*args, **kwargs):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(update_skill_cmd_mod, "get_project_root", lambda: tmp_path)
        patch.setattr(
            update_skill_cmd_mod, "_bundled_skill_text",
            lambda _: "<!-- amussis-skill-version: 7 -->\n",
        )
        if operation == "write":
            patch.setattr(update_skill_cmd_mod, "safe_write_text", fail)
        else:
            patch.setattr(Path, operation, fail)

        with pytest.raises(CommandError) as caught:
            update_skill_cmd_mod.update_installed_skill(interface)

    assert caught.value.__cause__ is error
    message = caught.value.message
    assert str(target) in message
    assert "AMUSSIS_ROOT" in message
    assert ("amussis setup --interface copilot" in message) == (interface == "copilot")
    output = capsys.readouterr().err
    assert f"Project skill target: {target}" in output
    assert "Updated" not in output
    assert target.read_text(encoding="utf-8") == original


def test_update_skill_cli_exits_cleanly_on_permission_error(
    monkeypatch, tmp_path: Path, capsys,
) -> None:
    import amussis.app.commands.update_skill as update_skill_mod
    import amussis.cli as cli_mod

    def fail(_path, _content):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr("sys.argv", ["amussis", "update-skill", "copilot"])
    monkeypatch.setattr(update_skill_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(
        update_skill_mod, "_bundled_skill_text",
        lambda _: "<!-- amussis-skill-version: 7 -->\n",
    )
    monkeypatch.setattr(update_skill_mod, "safe_write_text", fail)
    with pytest.raises(SystemExit) as caught:
        cli_mod.main()
    assert caught.value.code != 0
    stderr = capsys.readouterr().err
    assert "Permission denied" in stderr
    assert str(tmp_path / ".github" / "copilot-instructions.md") in stderr
    assert "amussis setup --interface copilot" in stderr
    assert "Traceback" not in stderr


def test_copilot_project_install_preserves_existing_instructions(
    monkeypatch, tmp_path: Path,
) -> None:
    target = tmp_path / ".github" / "copilot-instructions.md"
    target.parent.mkdir()
    target.write_text("# Project instructions\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
    monkeypatch.setattr(
        update_skill_cmd_mod, "_bundled_skill_text",
        lambda _: "<!-- amussis-skill-version: 7 -->\n",
    )

    assert update_skill_cmd_mod.update_installed_skill("copilot")
    content = target.read_text(encoding="utf-8")
    assert content.startswith("# Project instructions\n")
    assert "amussis-skill-version" in content
