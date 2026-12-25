"""Tests for amussis.languages.typescript.commands — command registry."""

from amussis.languages.typescript.commands import (
    cmd_smells,
    cmd_unused,
    get_detect_commands,
)


def test_returns_dict():
    """get_detect_commands() wires each name to the language's command."""
    cmds = get_detect_commands()
    assert cmds["unused"] is cmd_unused
    assert cmds["smells"] is cmd_smells
    assert all(callable(command) for command in cmds.values())


def test_keys_are_strings():
    """Registry keys are dispatchable identifiers, not display labels."""
    cmds = get_detect_commands()
    assert all(isinstance(key, str) and key.isidentifier() for key in cmds)


def test_expected_commands_present():
    """Core detect commands are present in the registry."""
    cmds = get_detect_commands()
    expected = [
        "logs",
        "unused",
        "exports",
        "deprecated",
        "large",
        "complexity",
        "gods",
        "single_use",
        "props",
        "passthrough",
        "concerns",
        "dupes",
        "smells",
        "coupling",
        "patterns",
        "naming",
        "cycles",
        "orphaned",
        "react",
        "facade",
    ]
    for name in expected:
        assert name in cmds, f"Expected command '{name}' not found"


def test_non_empty():
    """Command registry has at least 10 entries."""
    cmds = get_detect_commands()
    assert len(cmds) >= 10
