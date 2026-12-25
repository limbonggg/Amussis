"""Perl language plugin — perlcritic."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="perl",
    extensions=[".pl", ".pm"],
    tools=[
        {
            "label": "perlcritic",
            # The default format (`%m at line %l, column %c.`) has no file
            # prefix, so the gnu parser cannot attribute a violation.
            # Perl::Critic::Violation documents `%g`/`%L` as the physical
            # filename and line; `%f`/`%l` are logical and honor `#line`
            # directives, letting a scanned file spoof its path into an
            # excluded directory. perlcritic's numeric verbosity levels
            # 1-11 all use `%f`/`%l` (perlcritic docs), so a custom
            # physical-location format is required.
            "cmd": (
                "perlcritic --quiet --severity=1"
                " --verbose '%g:%L:%c: %m\\n' ."
            ),
            "fmt": "gnu",
            "id": "perlcritic_violation",
            "tier": 2,
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="minimal",
)
