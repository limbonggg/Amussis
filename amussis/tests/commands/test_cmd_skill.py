"""Tests for ``amussis skill install`` / ``amussis skill path``.

Hermetic: every install lands under ``tmp_path`` and the working directory
is monkeypatched there, so the real repository is never touched.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from amussis.app.commands.registry import get_command_handlers
from amussis.app.skill_docs import SKILL_VERSION, SKILL_VERSION_RE
from amussis.base.exception_sets import UsageError


def _bundled_bytes() -> bytes:
    from amussis.app.commands.skill import bundled_skill_path

    return bundled_skill_path().read_bytes()


def _install_args(tmp_path: Path, **overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "command": "skill",
        "skill_action": "install",
        "path": None,
        "force": False,
        "json": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _target(skill_root: Path) -> Path:
    return skill_root / "amussis" / "SKILL.md"


def _stamped(version: int) -> str:
    return f"<!-- amussis-skill-version: {version} -->\nold skill body\n"


class TestSkillInstall:
    def test_install_into_empty_dir_creates_agents_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        cmd_skill(_install_args(tmp_path))

        target = _target(tmp_path / ".agents" / "skills")
        assert target.is_file()
        assert target.read_bytes() == _bundled_bytes()
        out = capsys.readouterr().out
        assert str(target.resolve()) in out
        assert f"v{SKILL_VERSION}" in out

    def test_second_install_is_idempotent_noop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        cmd_skill(_install_args(tmp_path))
        target = _target(tmp_path / ".agents" / "skills")
        first_bytes = target.read_bytes()
        first_mtime = target.stat().st_mtime_ns
        capsys.readouterr()

        cmd_skill(_install_args(tmp_path))

        out = capsys.readouterr().out
        assert "already installed" in out
        assert f"v{SKILL_VERSION}" in out
        assert target.read_bytes() == first_bytes
        assert target.stat().st_mtime_ns == first_mtime

    def test_install_upgrades_older_stamped_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        target = _target(tmp_path / ".agents" / "skills")
        target.parent.mkdir(parents=True)
        target.write_text(_stamped(SKILL_VERSION - 1), encoding="utf-8")

        cmd_skill(_install_args(tmp_path))

        out = capsys.readouterr().out
        assert target.read_bytes() == _bundled_bytes()
        assert "upgrad" in out.lower()
        assert f"v{SKILL_VERSION - 1}" in out
        assert f"v{SKILL_VERSION}" in out

    def test_same_version_different_bytes_refreshes_target(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        target = _target(tmp_path / ".agents" / "skills")
        target.parent.mkdir(parents=True)
        target.write_text(_stamped(SKILL_VERSION), encoding="utf-8")
        assert target.read_bytes() != _bundled_bytes()

        cmd_skill(_install_args(tmp_path))

        out = capsys.readouterr().out
        assert target.read_bytes() == _bundled_bytes()
        assert "refreshed" in out.lower()
        assert "already installed" not in out.lower()
        assert f"v{SKILL_VERSION}" in out

    def test_same_version_different_bytes_refresh_reports_changed_json(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        target = _target(tmp_path / ".agents" / "skills")
        target.parent.mkdir(parents=True)
        target.write_text(_stamped(SKILL_VERSION), encoding="utf-8")

        cmd_skill(_install_args(tmp_path, json=True))

        doc = json.loads(capsys.readouterr().out)
        assert doc["action"] == "install"
        assert doc["version"] == SKILL_VERSION
        assert doc["changed"] is True
        assert target.read_bytes() == _bundled_bytes()

    def test_unstamped_foreign_file_refused_until_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        target = _target(tmp_path / ".agents" / "skills")
        target.parent.mkdir(parents=True)
        foreign = "# somebody else's skill\n"
        target.write_text(foreign, encoding="utf-8")

        with pytest.raises(UsageError) as excinfo:
            cmd_skill(_install_args(tmp_path))
        assert excinfo.value.exit_code == 2
        assert target.read_text(encoding="utf-8") == foreign

        cmd_skill(_install_args(tmp_path, force=True))
        assert target.read_bytes() == _bundled_bytes()

    def test_newer_version_stamp_refused_until_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        target = _target(tmp_path / ".agents" / "skills")
        target.parent.mkdir(parents=True)
        newer = _stamped(SKILL_VERSION + 1)
        target.write_text(newer, encoding="utf-8")

        with pytest.raises(UsageError) as excinfo:
            cmd_skill(_install_args(tmp_path))
        assert excinfo.value.exit_code == 2
        assert target.read_text(encoding="utf-8") == newer

        cmd_skill(_install_args(tmp_path, force=True))
        assert target.read_bytes() == _bundled_bytes()

    def test_unreadable_target_refused_without_force_and_replaced_with_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        target = _target(tmp_path / ".agents" / "skills")
        target.parent.mkdir(parents=True)
        target.write_text("existing", encoding="utf-8")
        original_read_bytes = Path.read_bytes

        def flaky_read_bytes(self: Path) -> bytes:
            if self == target:
                raise OSError("permission denied")
            return original_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", flaky_read_bytes)

        with pytest.raises(UsageError) as excinfo:
            cmd_skill(_install_args(tmp_path))
        assert "unreadable" in str(excinfo.value)

        cmd_skill(_install_args(tmp_path, force=True))
        assert original_read_bytes(target) == _bundled_bytes()

    def test_path_option_honored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        custom = tmp_path / "elsewhere" / "skills"
        cmd_skill(_install_args(tmp_path, path=str(custom)))

        assert _target(custom).read_bytes() == _bundled_bytes()
        assert not (tmp_path / ".agents").exists()

    @pytest.mark.parametrize(
        ("present", "expected"),
        [
            (".agents/skills", ".agents/skills"),
            (".claude/skills", ".claude/skills"),
            (".omp/skills", ".omp/skills"),
            (".codex/skills", ".codex/skills"),
        ],
    )
    def test_detection_picks_existing_harness_dir(
        self,
        present: str,
        expected: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        (tmp_path / present).mkdir(parents=True)
        cmd_skill(_install_args(tmp_path))

        assert _target(tmp_path / expected).read_bytes() == _bundled_bytes()

    def test_detection_order_first_existing_wins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        (tmp_path / ".codex" / "skills").mkdir(parents=True)
        (tmp_path / ".omp" / "skills").mkdir(parents=True)
        (tmp_path / ".claude" / "skills").mkdir(parents=True)
        cmd_skill(_install_args(tmp_path))

        assert _target(tmp_path / ".claude" / "skills").is_file()
        assert not _target(tmp_path / ".omp" / "skills").exists()
        assert not _target(tmp_path / ".codex" / "skills").exists()

    def test_install_json_document(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        cmd_skill(_install_args(tmp_path, json=True))

        doc = json.loads(capsys.readouterr().out)
        target = _target(tmp_path / ".agents" / "skills")
        assert doc["action"] == "install"
        assert doc["path"] == str(target.resolve())
        assert doc["version"] == SKILL_VERSION
        assert doc["changed"] is True

        cmd_skill(_install_args(tmp_path, json=True))
        doc = json.loads(capsys.readouterr().out)
        assert doc["changed"] is False


class TestSkillPath:
    def test_skill_path_prints_real_package_path_and_version(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from amussis.app.commands.skill import bundled_skill_path, cmd_skill

        args = argparse.Namespace(
            command="skill", skill_action="path", path=None, force=False, json=False
        )
        cmd_skill(args)

        out = capsys.readouterr().out
        bundled = bundled_skill_path()
        assert bundled.is_file()
        assert str(bundled.resolve()) in out
        assert f"v{SKILL_VERSION}" in out

        text = bundled.read_text(encoding="utf-8")
        match = SKILL_VERSION_RE.search(text)
        assert match is not None
        assert int(match.group(1)) == SKILL_VERSION

    def test_skill_path_json_document(self, capsys: pytest.CaptureFixture[str]) -> None:
        from amussis.app.commands.skill import bundled_skill_path, cmd_skill

        args = argparse.Namespace(
            command="skill", skill_action="path", path=None, force=False, json=True
        )
        cmd_skill(args)

        doc = json.loads(capsys.readouterr().out)
        assert doc["action"] == "path"
        assert doc["path"] == str(bundled_skill_path().resolve())
        assert doc["version"] == SKILL_VERSION

    def test_skill_path_reports_stamped_bundled_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import amussis.app.commands.skill as skill_mod
        from amussis.app.commands.skill import cmd_skill

        bundled = tmp_path / "SKILL.md"
        bundled.write_text(
            "<!-- amussis-skill-version: 999 -->\nstamped body\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(skill_mod, "bundled_skill_path", lambda: bundled)

        cmd_skill(
            argparse.Namespace(
                command="skill", skill_action="path", path=None, force=False, json=False
            )
        )
        out = capsys.readouterr().out
        assert "v999" in out

        cmd_skill(
            argparse.Namespace(
                command="skill", skill_action="path", path=None, force=False, json=True
            )
        )
        assert json.loads(capsys.readouterr().out)["version"] == 999


class TestSkillWiring:
    def test_skill_registered_in_command_registry(self) -> None:
        assert "skill" in get_command_handlers()

    def test_skill_parser_round_trip(self) -> None:
        from amussis.cli import create_parser

        parser = create_parser()
        args = parser.parse_args(["skill", "install", "--path", "/tmp/x", "--force", "--json"])
        assert args.command == "skill"
        assert args.skill_action == "install"
        assert args.path == "/tmp/x"
        assert args.force is True
        assert args.json is True

        args = parser.parse_args(["skill", "path", "--json"])
        assert args.command == "skill"
        assert args.skill_action == "path"
        assert args.json is True


class TestSkillInstallByteFidelity:
    """CRLF/non-UTF-8 byte handling: install must be byte-identical, foreign binary refused."""

    def test_crlf_bundled_installs_byte_identical(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        import amussis.app.commands.skill as skill_mod
        from amussis.app.commands.skill import cmd_skill

        crlf = tmp_path / "SKILL-crlf.md"
        crlf.write_bytes(b"# skill\r\n<!-- amussis-skill-version: 41 -->\r\nbody\r\n")
        monkeypatch.setattr(skill_mod, "bundled_skill_path", lambda: crlf)

        cmd_skill(_install_args(tmp_path))

        target = _target(tmp_path / ".agents" / "skills")
        assert target.read_bytes() == crlf.read_bytes()

    def test_non_utf8_foreign_refused_until_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        from amussis.app.commands.skill import cmd_skill

        target = _target(tmp_path / ".agents" / "skills")
        target.parent.mkdir(parents=True)
        binary = b"\xff\xfe\x00not text\x80\x81"
        target.write_bytes(binary)

        with pytest.raises(UsageError) as excinfo:
            cmd_skill(_install_args(tmp_path))
        assert excinfo.value.exit_code == 2
        assert target.read_bytes() == binary

        cmd_skill(_install_args(tmp_path, force=True))
        assert target.read_bytes() == _bundled_bytes()
