"""Retro/checklist and git-safety helpers for autofix apply flow."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from amussis.base.coercions import coerce_mapping
from amussis.base.discovery.file_paths import rel
from amussis.base.enums import Status
from amussis.base.output.terminal import colorize
from amussis.state_io import work_items_of

if TYPE_CHECKING:
    from amussis.languages.framework import LangRun


def _split_symbol_suffix_match(work_items: dict, prefix: str, symbol: str) -> str:
    suffix = "::" + symbol
    for issue_id in work_items:
        if issue_id.startswith(prefix) and issue_id.endswith(suffix):
            return issue_id
    return ""


def _bare_symbol_match(work_items: dict, prefix: str, symbol: str) -> str:
    for issue_id in work_items:
        if not issue_id.startswith(prefix):
            continue
        last = issue_id.rsplit("::", 1)[-1].split("#", 1)[0]
        if last == symbol:
            return issue_id
    return ""


def _fixed_record_for(
    work_items: dict, detector: str, result_file: str, symbol: str
) -> str:
    """Find the open record a fixer result refers to (contract §3, last row).

    Fixer results carry bare symbols (``removed``/``resolved``) or legacy
    tool-fixer name segments (``wrap::3::1``); the minted id is
    ``detector::file::<semantic_key>[#N]``. Try the exact reconstruction
    first, then the boundary-suffix matches ``_ref_matches_fixed`` uses:
    a ``::``-joined ref matches at a boundary, a bare symbol matches the
    last name segment with any ``#N`` suffix stripped. Legacy line:col
    tool names resolve through the same suffix, so old records still fix.
    """
    exact = f"{detector}::{result_file}::{symbol}"
    if exact in work_items:
        return exact
    prefix = f"{detector}::{result_file}::"
    if "::" in symbol:
        return _split_symbol_suffix_match(work_items, prefix, symbol)
    return _bare_symbol_match(work_items, prefix, symbol)


def _result_item_count(result: dict) -> int:
    """Items one fixer result covers: its removed symbols, its count, or one."""
    if "removed" in result:
        return len(result["removed"])
    return int(result.get("fixed_count", 1))


def _resolve_fixer_results(
    state: dict, results: list[dict], detector: str, fixer_name: str
) -> tuple[list[str], int]:
    """Flip matched open records to fixed in ``state`` (in place, unsaved).

    Returns ``(resolved_ids, unmatched)``. This helper only mutates the
    in-memory document — callers run it inside a save transaction and
    must report ``unmatched`` themselves after that transaction saves,
    via :func:`_print_unmatched_fixed_symbols`.
    """
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    state["work_items"] = work_items
    state["issues"] = work_items
    resolved_ids = []
    unmatched = 0
    for result in results:
        result_file = rel(result["file"])
        for symbol in [*result.get("removed", []), *result.get("resolved", [])]:
            issue_id = _fixed_record_for(work_items, detector, result_file, symbol)
            if not issue_id:
                unmatched += 1
                continue
            if work_items[issue_id]["status"] == Status.OPEN:
                work_items[issue_id]["status"] = Status.FIXED
                work_items[issue_id]["note"] = (
                    f"auto-fixed by amussis autofix {fixer_name}"
                )
                resolved_ids.append(issue_id)
    return resolved_ids, unmatched


def _print_unmatched_fixed_symbols(unmatched: int) -> None:
    """Report fixer symbols that matched no record. Call after saving."""
    if unmatched:
        print(
            colorize(
                f"  {unmatched} fixed symbol(s) not matched to any record — "
                "fixed in tree, the next scan resolves it",
                "dim",
            )
        )


def _warn_uncommitted_changes(path: Path | None = None) -> None:
    """Recommend an operator-made pre-fix checkpoint; never probe dirt.

    Safety decision: Amussis no longer runs ``git status`` to decide
    whether this warning applies, because ``status`` can execute a
    repo-defined clean filter (named e.g. by
    ``$GIT_DIR/info/attributes``, which no override disables). The
    checkpoint recommendation is therefore shown unconditionally —
    it is appropriate whether or not the tree is dirty — and the
    operator reviews/commits themselves. *path* is retained for
    call compatibility and deliberately unused: no git probe runs.
    """
    print(
        colorize(
            "\n  ⚠ Amussis does not probe working-tree cleanliness "
            "(to avoid executing repository-defined clean/smudge filters "
            "via `git status`). Review your working tree before fixing.",
            "yellow",
        )
    )
    print(
        colorize(
            "    If you use version control, commit or stash a pre-fix "
            "checkpoint yourself before fixing.",
            "yellow",
        )
    )
    print(
        colorize(
            "    This ensures you can revert if the fixer produces unexpected results.\n",
            "dim",
        )
    )


def _cascade_unused_import_cleanup(
    path: Path,
    state: dict,
    _prev_score: float,
    dry_run: bool,
    *,
    lang: LangRun | None = None,
) -> int:
    """Cascade cleanup; returns the unmatched-symbol count for post-save
    reporting by the caller (see :func:`_resolve_fixer_results`)."""
    if not lang or "unused-imports" not in getattr(lang, "fixers", {}):
        print(colorize("  Cascade: no unused-imports fixer for this language", "dim"))
        return 0

    fixer = lang.fixers["unused-imports"]
    print(colorize("\n  Running cascading import cleanup...", "dim"), file=sys.stderr)
    entries = fixer.detect(path)
    if not entries:
        print(colorize("  Cascade: no orphaned imports found", "dim"))
        return 0

    raw_results = fixer.fix(entries, dry_run=dry_run)
    results = raw_results.entries

    if not results:
        print(colorize("  Cascade: no orphaned imports found", "dim"))
        return 0

    removed_count = sum(_result_item_count(result) for result in results)
    removed_lines = sum(result.get("lines_removed", 0) for result in results)
    print(
        colorize(
            f"  Cascade: removed {removed_count} now-orphaned imports "
            f"from {len({result['file'] for result in results})} files ({removed_lines} lines)",
            "green",
        )
    )
    resolved, unmatched = _resolve_fixer_results(
        state, results, fixer.detector, "cascade-unused-imports"
    )
    if resolved:
        print(f"  Cascade: auto-resolved {len(resolved)} import issues")
    return unmatched


_SKIP_REASON_LABELS = {
    "rest_element": "has ...rest (removing changes rest contents)",
    "array_destructuring": "array destructuring (positional — can't remove)",
    "function_param": "function/callback parameter (use `fix unused-params` to prefix with _)",
    "standalone_var_kept": "standalone variable kept (cannot be safely removed or rewritten)",
    "no_destr_context": "destructuring member without context",
    "out_of_range": "line out of range (stale data?)",
    "other": "other patterns (needs manual review)",
    "tool_unavailable": "fix tool not found or timed out",
    "tool_execution_refused": (
        "tool execution refused in --untrusted-project mode "
        "(add --allow-tool-execution <capability>)"
    ),
    "recheck_failed": "could not re-run the check after fixing (see `amussis scan`)",
    "manifest_missing": "referenced Cargo.toml does not exist",
    "manifest_unparseable": "Cargo.toml does not parse (refusing to edit it)",
    "manifest_not_package": "Cargo.toml has no [package] (virtual workspace root)",
    "manifest_not_owner": "Cargo.toml does not own the referencing file",
    "manifest_unmutable": "Cargo.toml features table could not be located safely",
}


def _print_fix_retro(
    fixer_name: str,
    detected: int,
    fixed: int,
    resolved: int,
    skip_reasons: dict[str, int] | None = None,
):
    skipped = detected - fixed
    print(colorize("\n  ── Post-fix check ──", "dim"))
    print(
        colorize(
            f"  Fixed {fixed}/{detected} ({skipped} skipped, {resolved} issues resolved)",
            "dim",
        )
    )
    if skip_reasons and skipped > 0:
        print(colorize(f"\n  Skip reasons ({skipped} total):", "dim"))
        for reason, count in sorted(skip_reasons.items(), key=lambda item: -item[1]):
            print(
                colorize(
                    f"    {count:4d}  {_SKIP_REASON_LABELS.get(reason, reason)}", "dim"
                )
            )
        print()

    checklist = [
        "Run your language typecheck/build command — does it still build?",
        "Spot-check a few changed files — do the edits look correct?",
    ]
    if skipped > 0 and not skip_reasons:
        checklist.append(
            f"{skipped} items were skipped. Should the fixer handle more patterns?"
        )
    checklist += [
        "Run `amussis scan` to update state and refresh issues.",
        "Are there cascading effects? (e.g., removing vars may orphan imports)",
        "`git diff --stat` — review before committing. Anything surprising?",
    ]
    print(colorize("  Checklist:", "dim"))
    for index, item in enumerate(checklist, 1):
        print(colorize(f"  {index}. {item}", "dim"))


__all__ = [
    "_cascade_unused_import_cleanup",
    "_result_item_count",
    "_print_fix_retro",
    "_print_unmatched_fixed_symbols",
    "_resolve_fixer_results",
    "_warn_uncommitted_changes",
]
