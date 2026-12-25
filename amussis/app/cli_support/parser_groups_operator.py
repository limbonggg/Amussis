"""Operator-global CLI lever parsers: ``suppress`` and ``exclude``.

Both commands persist their pattern into the operator config, so the help
states that scope where the operator reads it. Re-exported by
``parser_groups`` as part of its public builder surface.
"""

from __future__ import annotations

import argparse

__all__ = ["_add_exclude_parser", "_add_suppress_parser"]


def _add_suppress_parser(sub) -> None:
    p_suppress = sub.add_parser(
        "suppress",
        help=(
            "Permanently silence issues matching a pattern in every project "
            "scanned by this user (false positives / accepted debt)"
        ),
        epilog="""\
The pattern is recorded in the operator config, not this project's state:
it applies to EVERY project scanned by this user.

examples:
  amussis suppress "src/vendor/*" --attest "Vendored code; findings are third-party noise."
  amussis suppress "detector::*::unused-import" --attest "Accepted debt until the import pass lands.\"""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_suppress.add_argument(
        "pattern",
        help=(
            "File path, glob, or detector::prefix. Use detector::*::rule to keep "
            "a suppression across file moves."
        ),
    )
    p_suppress.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required attestation: a substantive statement (at least 10 "
            "characters, not a placeholder) of what you did and why this "
            "is right, recorded on the audit log."
        ),
    )
    p_suppress.add_argument("--state", type=str, default=None, help="Path to state file")


def _add_exclude_parser(sub) -> None:
    p_exclude = sub.add_parser(
        "exclude",
        help=(
            "Exclude paths from scanning entirely in every project scanned "
            "by this user"
        ),
        epilog="""\
The pattern is recorded in the operator config, not this project's state:
it applies to EVERY project scanned by this user.

examples:
  amussis exclude vendor/generated --attest "Reviewed vendor/generated; excluding generated third-party output.\"""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_exclude.add_argument("pattern", help="Path pattern to exclude from scanning")
    p_exclude.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required attestation: a substantive statement (at least 10 "
            "characters, not a placeholder) of what you did and why this "
            "is right, recorded on the audit log."
        ),
    )
