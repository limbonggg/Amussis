"""Tests for C# detect command registry."""

from amussis.languages.csharp.commands import get_detect_commands


def test_csharp_detect_commands_registry_contains_mvp_commands():
    commands = get_detect_commands()
    for name in ("deps", "cycles", "orphaned", "dupes", "large", "complexity"):
        assert name in commands
        # A stub would still be callable; the implementation must live in the
        # csharp plugin or the shared framework command package.
        assert commands[name].__module__.startswith(
            ("amussis.languages.csharp", "amussis.languages._framework")
        ), name
