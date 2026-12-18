"""Review parser builder extracted from parser_groups_admin."""

from __future__ import annotations

import argparse

from amussis.base.tool_execution_policy import KNOWN_TOOL_CAPABILITIES

from .parser_groups_admin_review_options_core import _add_core_options
from .parser_groups_admin_review_options_trust_post import (
    _add_postprocessing_options,
    _add_trust_options,
)


def _add_review_parser(sub) -> None:
    p_review = sub.add_parser(
        "review",
        help="Prepare or import holistic subjective review",
        description=(
            "Prepare holistic subjective review packets; import and merge "
            "reviewed issues."
        ),
        epilog="""\
examples:
  amussis review --init-key
  amussis review --trust-dimensions .amussis/dimensions.json
  amussis review --prepare
  amussis review --import issues.json --scan-after-import
  amussis review --validate-import issues.json
  amussis review --merge --similarity 0.8
  amussis review --coverage --format json""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    _add_core_options(p_review)
    _add_trust_options(p_review)
    p_review.add_argument(
        "--untrusted-project",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Treat the project as untrusted (global --untrusted-project copy)",
    )
    p_review.add_argument(
        "--allow-tool-execution",
        action="append",
        dest="allow_tool_execution_sub",
        default=argparse.SUPPRESS,
        choices=sorted(KNOWN_TOOL_CAPABILITIES),
        metavar="CAPABILITY",
        help="Allow one tool-execution capability (repeatable; global copy)",
    )
    _add_postprocessing_options(p_review)
    p_review.add_argument(
        "--format",
        choices=["terminal", "json"],
        default="terminal",
        help="Output format (default: terminal)",
    )
    p_review.add_argument(
        "--json",
        action="store_true",
        help="Alias for --format json",
    )


__all__ = ["_add_review_parser"]
