"""Update-skill transitive module tests."""

from __future__ import annotations

import argparse
from unittest.mock import patch

import pytest

from amussis.app.commands.update_skill import (
    _build_section,
    _replace_section,
    cmd_update_skill,
    resolve_interface,
    update_installed_skill,
)
from amussis.base.exception_sets import CommandError, EXIT_FAILURE, EXIT_USAGE


class TestBuildSection:
    def test_skill_only(self):
        result = _build_section("skill content", None)
        assert result == "skill content\n"

    def test_skill_with_overlay(self):
        result = _build_section("skill content", "overlay content")
        assert result == "skill content\n\noverlay content\n"

    def test_strips_trailing_whitespace(self):
        result = _build_section("skill  \n\n", "overlay  \n\n")
        assert result == "skill\n\noverlay\n"


class TestReplaceSection:
    def test_appends_when_no_markers(self):
        result = _replace_section("existing content", "new section")
        assert "existing content" in result
        assert "new section" in result

    def test_replaces_between_markers(self):
        from amussis.app.skill_docs import SKILL_BEGIN, SKILL_END
        content = f"before\n{SKILL_BEGIN}\nold content\n{SKILL_END}\nafter"
        result = _replace_section(content, "new section")
        assert "old content" not in result
        assert "new section" in result
        assert "before" in result
        assert "after" in result

    def test_handles_empty_before(self):
        from amussis.app.skill_docs import SKILL_BEGIN, SKILL_END
        content = f"{SKILL_BEGIN}\nold\n{SKILL_END}\nafter"
        result = _replace_section(content, "new")
        assert "new" in result
        assert "after" in result

    def test_handles_empty_after(self):
        from amussis.app.skill_docs import SKILL_BEGIN, SKILL_END
        content = f"before\n{SKILL_BEGIN}\nold\n{SKILL_END}"
        result = _replace_section(content, "new")
        assert "new" in result
        assert "before" in result

    def test_raises_when_version_marker_but_no_begin_end(self):
        """Content with a version marker but no begin/end markers should not silently append."""
        content = "# My Custom Setup\n<!-- amussis-skill-version: 3 -->\nOld skill content"
        with pytest.raises(CommandError, match="missing.*amussis-begin"):
            _replace_section(content, "new section")


class TestResolveInterface:
    def test_explicit_value(self):
        assert resolve_interface("Claude") == "claude"
        assert resolve_interface("CURSOR") == "cursor"

    def test_none_with_no_install(self):
        with patch(
            "amussis.app.commands.update_skill.find_installed_skill",
            return_value=None,
        ):
            assert resolve_interface(None) is None

    def test_from_install_overlay(self):
        from amussis.app.skill_docs import SkillInstall
        install = SkillInstall(
            rel_path=".claude/skills/amussis/SKILL.md",
            version=1,
            overlay="claude",
            stale=False,
        )
        result = resolve_interface(None, install=install)
        assert result == "claude"

    def test_from_install_path_match(self):
        from amussis.app.skill_docs import SkillInstall
        install = SkillInstall(
            rel_path=".claude/skills/amussis/SKILL.md",
            version=1,
            overlay=None,
            stale=False,
        )
        result = resolve_interface(None, install=install)
        assert result == "claude"

    def test_from_install_path_match_opencode(self):
        from amussis.app.skill_docs import SkillInstall

        install = SkillInstall(
            rel_path=".opencode/skills/amussis/SKILL.md",
            version=1,
            overlay=None,
            stale=False,
        )
        result = resolve_interface(None, install=install)
        assert result == "opencode"

    def test_from_install_path_match_qwen(self):
        from amussis.app.skill_docs import SkillInstall

        install = SkillInstall(
            rel_path=".qwen/skills/amussis/SKILL.md",
            version=1,
            overlay=None,
            stale=False,
        )
        result = resolve_interface(None, install=install)
        assert result == "qwen"

    def test_from_install_path_match_rovodev(self):
        from amussis.app.skill_docs import SkillInstall

        install = SkillInstall(
            rel_path=".rovodev/skills/amussis/SKILL.md",
            version=1,
            overlay=None,
            stale=False,
        )
        result = resolve_interface(None, install=install)
        assert result == "rovodev"

    def test_from_install_overlay_rovodev(self):
        from amussis.app.skill_docs import SkillInstall

        install = SkillInstall(
            rel_path=".rovodev/skills/amussis/SKILL.md",
            version=1,
            overlay="rovodev",
            stale=False,
        )
        result = resolve_interface(None, install=install)
        assert result == "rovodev"

    def test_from_install_no_match(self):
        from amussis.app.skill_docs import SkillInstall
        install = SkillInstall(
            rel_path="unknown/path.md",
            version=1,
            overlay=None,
            stale=False,
        )
        result = resolve_interface(None, install=install)
        assert result is None


class TestCmdUpdateSkill:
    @patch("amussis.app.commands.update_skill.update_installed_skill")
    @patch("amussis.app.commands.update_skill.resolve_interface", return_value="claude")
    def test_valid_interface(self, _mock_resolve, mock_update):
        args = argparse.Namespace(interface="claude")
        cmd_update_skill(args)
        mock_update.assert_called_once_with("claude")

    @patch("amussis.app.commands.update_skill.colorize", side_effect=lambda t, _c, **_kw: t)
    @patch("amussis.app.commands.update_skill.resolve_interface", return_value=None)
    def test_no_interface_found(self, _mock_resolve, _mock_colorize, capsys):
        args = argparse.Namespace(interface=None)
        # Nothing was installed, so exiting 0 would tell an agent the install
        # succeeded. The message still prints; the code must not claim success.
        with pytest.raises(CommandError) as excinfo:
            cmd_update_skill(args)
        assert excinfo.value.exit_code == EXIT_USAGE
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "No installed skill document found" in captured.err

    @patch("amussis.app.commands.update_skill.colorize", side_effect=lambda t, _c, **_kw: t)
    @patch("amussis.app.commands.update_skill.resolve_interface", return_value="unknown_thing")
    def test_unknown_interface(self, _mock_resolve, _mock_colorize, capsys):
        args = argparse.Namespace(interface="unknown_thing")
        with pytest.raises(CommandError) as excinfo:
            cmd_update_skill(args)
        assert "Unknown interface" in str(excinfo.value)
        assert excinfo.value.exit_code == EXIT_USAGE


class TestUpdateInstalledSkill:
    @patch("amussis.app.commands.update_skill.colorize", side_effect=lambda t, _c, **_kw: t)
    @patch("amussis.app.commands.update_skill._bundled_skill_text")
    def test_bundled_read_failure(self, mock_content, _mock_colorize, capsys):
        """A missing bundled resource is a broken install, and it says so.

        The command used to download this text from a repository that is not
        anonymously readable, so every interface failed with an HTTP 404 while
        the identical bytes sat unused in the installed package. The content
        now comes from the package, and a package that cannot serve it is
        reported as the broken install it is -- not as a silent no-op.
        """
        mock_content.side_effect = CommandError(
            "Bundled skill resource 'SKILL.md' is unavailable in this install."
        )
        with pytest.raises(CommandError) as excinfo:
            update_installed_skill("claude")
        assert excinfo.value.exit_code == EXIT_FAILURE
        assert "unavailable in this install" in excinfo.value.message

    @patch("amussis.app.commands.update_skill.colorize", side_effect=lambda t, _c, **_kw: t)
    @patch("amussis.app.commands.update_skill._bundled_skill_text")
    def test_bad_content(self, mock_content, _mock_colorize, capsys):
        mock_content.return_value = "random html garbage"
        result = update_installed_skill("claude")
        assert result is False
        err = capsys.readouterr().err
        assert "doesn't look like a skill document" in err

    @patch("amussis.app.commands.update_skill.colorize", side_effect=lambda t, _c, **_kw: t)
    @patch("amussis.app.commands.update_skill._bundled_skill_text")
    def test_successful_dedicated_install(self, mock_content, _mock_colorize, capsys, tmp_path):
        skill_content = "# Skill\n<!-- amussis-skill-version: 1 -->\nContent"
        mock_content.side_effect = lambda f: {
            "SKILL.md": skill_content,
            "CLAUDE.md": "overlay",
        }[f]

        with patch(
            "amussis.app.commands.update_skill.get_project_root",
            return_value=tmp_path,
        ):
            result = update_installed_skill("claude")

        assert result is True
        written = (tmp_path / ".claude" / "skills" / "amussis" / "SKILL.md").read_text()
        assert "amussis-skill-version" in written
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Updated" in captured.err

    @patch("amussis.app.commands.update_skill.colorize", side_effect=lambda t, _c, **_kw: t)
    @patch("amussis.app.commands.update_skill._bundled_skill_text")
    def test_successful_dedicated_install_rovodev(
        self, mock_content, _mock_colorize, capsys, tmp_path
    ):
        """Per-project `update-skill rovodev` writes the dedicated `.rovodev/...` file."""
        skill_content = "# Skill\n<!-- amussis-skill-version: 1 -->\nContent"
        mock_content.side_effect = lambda f: {
            "SKILL.md": skill_content,
            "ROVODEV.md": "rovodev overlay",
        }[f]

        with patch(
            "amussis.app.commands.update_skill.get_project_root",
            return_value=tmp_path,
        ):
            result = update_installed_skill("rovodev")

        assert result is True
        target = tmp_path / ".rovodev" / "skills" / "amussis" / "SKILL.md"
        assert target.is_file()
        written = target.read_text()
        assert "amussis-skill-version" in written
        assert "rovodev overlay" in written
        assert "Updated" in capsys.readouterr().err

    @patch("amussis.app.commands.update_skill.colorize", side_effect=lambda t, _c, **_kw: t)
    @patch("amussis.app.commands.update_skill._bundled_skill_text")
    def test_successful_shared_install(self, mock_content, _mock_colorize, capsys, tmp_path):
        """Non-dedicated install (e.g. windsurf) replaces section in existing file."""
        skill_content = "# Skill\n<!-- amussis-skill-version: 1 -->\nContent"
        mock_content.side_effect = lambda f: {
            "SKILL.md": skill_content,
            "WINDSURF.md": "windsurf overlay",
        }[f]

        # Pre-create the target file with some existing content
        agents_file = tmp_path / "AGENTS.md"
        agents_file.write_text("# My Project\nExisting content.\n")

        with patch(
            "amussis.app.commands.update_skill.get_project_root",
            return_value=tmp_path,
        ):
            result = update_installed_skill("windsurf")

        assert result is True
        written = agents_file.read_text()
        assert "Existing content" in written
        assert "amussis-skill-version" in written
