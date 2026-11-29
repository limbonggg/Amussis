from __future__ import annotations

from amussis.languages.cxx.commands import get_detect_commands


def test_cxx_detect_commands_include_graph_and_tool_surfaces():
    commands = get_detect_commands()

    for name in (
        "deps",
        "cycles",
        "orphaned",
        "dupes",
        "large",
        "complexity",
        "cppcheck",
        "clang_tidy",
    ):
        assert name in commands
        # A stub would still be callable; the implementation must live in the
        # cxx plugin (base commands come from the shared command package).
        assert commands[name].__module__.startswith(
            ("amussis.languages.cxx", "amussis.languages._framework")
        ), name
