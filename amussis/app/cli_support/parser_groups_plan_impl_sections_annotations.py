"""Annotation/skip/resolve parser section builders for plan command."""

from __future__ import annotations

import argparse


def _add_annotation_subparsers(plan_sub) -> None:
    # plan describe <patterns> "<text>"
    p_describe = plan_sub.add_parser("describe", help="Set augmented description")
    p_describe.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_describe.add_argument("text", type=str, help="Description text")

    # plan note <patterns> "<text>"
    p_note = plan_sub.add_parser("note", help="Set note on issues")
    p_note.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_note.add_argument("text", type=str, help="Note text")


def _add_skip_subparsers(plan_sub) -> None:
    # plan skip <patterns> [--reason] [--review-after N] [--permanent] [--false-positive] [--note] [--attest]
    p_skip = plan_sub.add_parser(
        "skip",
        help="Skip issues: temporary (default), --permanent (wontfix), or --false-positive",
        description="wontfix is recorded via `plan skip --permanent`.",
        epilog="""\
what each form requires:
  temporary (default)   nothing -- unless you pass --confirm, which turns the
                        deferral into a declared one: it then needs --reason
                        AND --attest containing both "I have actually
                        reflected" and "not deferring".
  --permanent           --note, and --attest containing "not gaming" plus
                        either "I have reviewed" or "I have actually".
  --false-positive      --attest, same phrases as --permanent.
  more than 5 items     --confirm, whatever the form.

examples:
  amussis plan skip "app.py" --reason "deferred to the next sprint"
  amussis plan skip "app.py" --confirm --reason "deferred to the next sprint" \\
    --attest "I have actually reflected and I am not deferring this for lazy reasons."
  amussis plan skip "util.py" --permanent --note "generated code, out of scope" \\
    --attest "I have reviewed this triage skip against the code and I am not gaming the score."
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_skip.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_skip.add_argument(
        "--reason", type=str, default=None,
        help="Why this is being skipped (required with --confirm on a temporary skip)",
    )
    p_skip.add_argument(
        "--review-after", type=int, default=None, metavar="N",
        help="Re-surface after N scans (temporary only; N must be >= 1)",
    )
    p_skip.add_argument(
        "--permanent", action="store_true",
        help="Mark as wontfix (score-affecting, requires --note and --attest)",
    )
    p_skip.add_argument(
        "--false-positive", action="store_true",
        help="Mark as false positive (requires --attest)",
    )
    p_skip.add_argument("--note", type=str, default=None, help="Explanation (required for --permanent)")
    p_skip.add_argument(
        "--attest", type=str, default=None,
        help=(
            "Attestation. Required for --permanent and --false-positive "
            '("not gaming" + "I have reviewed"/"I have actually"), and for a '
            "temporary skip that passes --confirm "
            '("I have actually reflected" + "not deferring").'
        ),
    )
    p_skip.add_argument(
        "--confirm", action="store_true", default=False,
        help=(
            "Declare the deferral deliberate. Required when skipping more than "
            "5 items at once; on a temporary skip it additionally requires "
            "--reason and --attest (see the requirements list above)."
        ),
    )

    # plan unskip <patterns>
    p_unskip = plan_sub.add_parser(
        "unskip", help="Bring skipped issues back to queue (reopens permanent/fp in state)"
    )
    p_unskip.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_unskip.add_argument(
        "--force", action="store_true", default=False,
        help="Also unskip protected items (permanent/false_positive with notes)",
    )

    # plan protect <patterns>
    p_protect = plan_sub.add_parser(
        "protect",
        help="Hold review items out of automated triage (user-owned exclusion)",
    )
    p_protect.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Review issue ID(s), detector, file path, glob, or cluster name",
    )

    # plan unprotect <patterns>
    p_unprotect = plan_sub.add_parser(
        "unprotect",
        help="Release held review items back to automated triage",
    )
    p_unprotect.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Held review issue ID(s), or a glob matching them",
    )

    # plan backlog <patterns>
    p_backlog = plan_sub.add_parser(
        "backlog",
        help="Move deferred items to backlog (remove from plan tracking entirely)",
    )
    p_backlog.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )


def _add_resolve_subparser(plan_sub) -> None:
    # plan reopen <patterns>
    p_reopen = plan_sub.add_parser(
        "reopen", help="Reopen resolved issues and move back to queue"
    )
    p_reopen.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )

    # plan resolve <patterns> --attest [--note]
    p_resolve = plan_sub.add_parser(
        "resolve",
        help=(
            "Mark issues as fixed (shows score movement + next step). "
            "All-or-nothing: if any pattern matches a protected review item, "
            "the whole batch is refused."
        ),
        epilog="""\
examples:
  amussis plan resolve "unused::src/foo.tsx::React" \\
    --attest "I have actually removed the import and I am not gaming the score."
  amussis plan resolve security --note "patched XSS" \\
    --attest "I have actually ..."  """,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_resolve.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_resolve.add_argument(
        "--note", type=str, default=None, help="Explanation of the fix"
    )
    p_resolve.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required anti-gaming attestation. Must include BOTH keywords "
            "'I have actually' and 'not gaming'."
        ),
    )
    p_resolve.add_argument(
        "--confirm",
        action="store_true",
        default=False,
        help="Auto-generate attestation from --note (requires --note)",
    )
    p_resolve.add_argument(
        "--force-resolve",
        action="store_true",
        default=False,
        dest="force_resolve",
        help="Bypass triage guardrail when new issues are pending triage",
    )


__all__ = [
    "_add_annotation_subparsers",
    "_add_resolve_subparser",
    "_add_skip_subparsers",
]
