"""Review parser builder extracted from parser_groups_admin."""

from __future__ import annotations

import argparse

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
  amussis review --prepare
  amussis review --import issues.json --scan-after-import
  amussis review --validate-import issues.json
  amussis review --merge --similarity 0.8""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    _add_core_options(p_review)
    _add_trust_options(p_review)
    _add_postprocessing_options(p_review)


__all__ = ["_add_review_parser"]
