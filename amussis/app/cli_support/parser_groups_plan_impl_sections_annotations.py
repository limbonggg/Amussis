"""Annotation/skip/resolve parser section builders for plan command."""

from __future__ import annotations

import argparse

from .output_options import add_json_flag


def _add_annotation_subparsers(plan_sub) -> None:
    p_describe = plan_sub.add_parser("describe", help="Set augmented description")
    p_describe.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_describe.add_argument("text", type=str, help="Description text")

    p_note = plan_sub.add_parser("note", help="Set note on issues")
    p_note.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_note.add_argument("text", type=str, help="Note text")


def _add_skip_subparsers(plan_sub) -> None:
    p_skip = plan_sub.add_parser(
        "skip",
        help="Skip issues: temporary (default), --permanent (wontfix), or --false-positive",
        description="wontfix is recorded via `plan skip --permanent`.",
        epilog="""\
what each form requires:
  temporary (default)   nothing -- unless you pass --confirm, which turns the
                        deferral into a declared one: it then needs a
                        non-empty --reason AND a non-empty --attest.
  --permanent           a non-empty --note and a non-empty --attest.
  --false-positive      a non-empty --attest.
  more than 5 items     --confirm, whatever the form.

examples:
  amussis plan skip "app.py" --reason "deferred to the next sprint"
  amussis plan skip "app.py" --confirm --reason "deferred to the next sprint" \\
    --attest "Deferring until the auth refactor lands; this needs that context."
  amussis plan skip "util.py" --permanent --note "generated code, out of scope" \\
    --attest "Reviewed against the code: this file is generated."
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
        help=(
            "Re-surface when the lifecycle scan count reaches the "
            "threshold set by N (temporary only; N must be >= 1). "
            "Resurfacing is checked at scan reconciliation, and only "
            "boundary scans advance that count — deferred mid-queue "
            "scans do not."
        ),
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
            "Attestation: a substantive statement of what you did (at "
            "least 10 characters, not a placeholder). Required for "
            "--permanent and --false-positive, and for a temporary skip "
            "that passes --confirm."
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

    p_protect = plan_sub.add_parser(
        "protect",
        help="Hold review items out of automated triage (user-owned exclusion)",
    )
    p_protect.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Review issue ID(s), detector, file path, glob, or cluster name",
    )

    p_unprotect = plan_sub.add_parser(
        "unprotect",
        help="Release held review items back to automated triage",
    )
    p_unprotect.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Held review issue ID(s), or a glob matching them",
    )

    p_backlog = plan_sub.add_parser(
        "backlog",
        help=(
            "Move deferred items out of plan tracking into the backlog "
            "(mutating; not the read-only `amussis backlog` view)"
        ),
        description=(
            "Mutating plan verb: removes matching items from plan tracking and "
            "leaves them in the backlog. Distinct from the read-only top-level "
            "`amussis backlog` view; `amussis plan queue` is another read-only "
            "view (compact execution queue table)."
        ),
        epilog="""\
examples:
  amussis plan backlog "unused::src/foo.ts::*"

For the read-only views, run `amussis backlog` (broader backlog) or
`amussis plan queue` (execution queue table); neither changes the plan.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_backlog.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )


def _add_resolve_subparser(plan_sub) -> None:
    p_reopen = plan_sub.add_parser(
        "reopen", help="Reopen resolved issues and move back to queue"
    )
    p_reopen.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )

    p_resolve = plan_sub.add_parser(
        "resolve",
        help=(
            "Mark issues as fixed (shows score movement + next step). "
            "With --verdict fixed/false_positive the verdict is typed and "
            "requires --verdict-reason strict-is-corroborated; either way "
            "strict credit waits for a covering scan. "
            "All-or-nothing: if any pattern matches a protected review item, "
            "the whole batch is refused."
        ),
        epilog="""\
examples:
  amussis plan resolve "unused::src/foo.tsx::React" \\
    --note "removed the unused import" --attest "Removed the unused React import."
  amussis plan resolve security --note "patched XSS" \\
    --attest "Escaped the reflected input in the handler."
  amussis plan resolve "unused::src/foo.tsx::React" --verdict fixed \\
    --verdict-reason strict-is-corroborated \\
    --note "removed the unused import" --attest "Removed the unused React import."
  amussis plan resolve "unused::src/foo.tsx::React" --verdict false_positive \\
    --verdict-reason strict_is_corroborated \\
    --note "not a real finding" --attest "Read the call sites; nothing to fix."  """,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_resolve.add_argument(
        "patterns", nargs="+", metavar="PATTERN",
        help="Issue ID(s), detector, file path, glob, or cluster name",
    )
    p_resolve.add_argument(
        "--verdict",
        type=str,
        default=None,
        help=(
            "Typed operator verdict: fixed or false_positive "
            "(false-positive accepted). Requires --verdict-reason."
        ),
    )
    p_resolve.add_argument(
        "--verdict-reason",
        "--reason",
        dest="verdict_reason",
        type=str,
        default=None,
        help=(
            "Required with --verdict: the exact token "
            "strict-is-corroborated (strict_is_corroborated accepted). "
            "Records that strict credit waits for a covering scan."
        ),
    )
    p_resolve.add_argument(
        "--note", type=str, default=None, help="Explanation of the fix"
    )
    p_resolve.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required attestation: a substantive statement of what you did "
            "(at least 10 characters, not a placeholder), or --confirm with "
            "a substantive --note (the note is recorded)."
        ),
    )
    p_resolve.add_argument(
        "--confirm",
        action="store_true",
        default=False,
        help=(
            "Record the --note as the attestation (requires a substantive "
            "--note unless a substantive --attest is supplied)"
        ),
    )
    p_resolve.add_argument(
        "--force-resolve",
        action="store_true",
        default=False,
        dest="force_resolve",
        help="Bypass triage guardrail when new issues are pending triage",
    )
    add_json_flag(p_resolve)


__all__ = [
    "_add_annotation_subparsers",
    "_add_resolve_subparser",
    "_add_skip_subparsers",
]
