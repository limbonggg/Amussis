"""Tests for amussis.languages.python.commands — command registry."""

from amussis.languages.python.commands import cmd_smells, cmd_unused, get_detect_commands


class TestGetDetectCommands:
    def test_returns_dict(self):
        commands = get_detect_commands()
        assert commands["unused"] is cmd_unused
        assert commands["smells"] is cmd_smells
        assert all(callable(command) for command in commands.values())

    def test_keys_are_strings(self):
        commands = get_detect_commands()
        assert all(isinstance(key, str) and key.isidentifier() for key in commands)

    def test_expected_commands_present(self):
        commands = get_detect_commands()
        expected = {
            "unused",
            "large",
            "complexity",
            "gods",
            "props",
            "smells",
            "dupes",
            "deps",
            "cycles",
            "orphaned",
            "single_use",
            "naming",
            "facade",
        }
        assert expected <= set(commands.keys())

    def test_no_empty_keys(self):
        commands = get_detect_commands()
        for key in commands:
            assert key.strip() != ""

    def test_stable_across_calls(self):
        """Calling get_detect_commands twice returns the same set of keys."""
        c1 = get_detect_commands()
        c2 = get_detect_commands()
        assert set(c1.keys()) == set(c2.keys())
