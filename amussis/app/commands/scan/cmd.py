"""scan command: run all detectors, update persistent state, show diff."""

from __future__ import annotations

import argparse
import copy
import logging
from pathlib import Path

from amussis.app.commands.helpers.by_language import detect_present_languages
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.query import query_file_path
from amussis.app.commands.helpers.runtime_options import LangRuntimeOptionsError, resolve_lang_runtime_options
from amussis.app.commands.scan.absent_language_reconcile import reconcile_absent_language_states
from amussis.app.commands.helpers.state import refuse_empty_target_args, refuse_target_outside_state_root
from amussis.base.coercions import coerce_mapping
from amussis.base.config import target_strict_score_from_config
from amussis.app.commands.scan.artifacts import build_scan_query_payload, emit_scorecard_badge, enforce_explicit_badge_request
from amussis.app.commands.scan.changed_since import (
    NoChangedFilesError, print_changed_since_disclosure,
    print_no_changed_files_message, validate_changed_since_arg,
)
from amussis.app.commands.scan.orchestrator import ScanOrchestrator
from amussis.app.commands.scan.plan_nudge import print_plan_workflow_nudge as _print_plan_workflow_nudge_impl
from amussis.app.commands.scan.reporting.agent_context import print_llm_summary
from amussis.app.output.dimensions import (
    show_dimension_deltas,
    show_score_model_breakdown,
    show_scorecard_subjective_measures,
)
from amussis.app.commands.scan.reporting.integrity_report import (
    count_new_assessment_requests,
    show_post_scan_analysis,
)
from amussis.app.commands.scan.reporting.summary import (  # noqa: F401
    show_diff_summary,
    show_score_delta,
)
from amussis.app.commands.scan.workflow import (ScanRuntime, ScanStateContractError,
    ScanTargetUnscannableError,
    merge_scan_results,
    persist_reminder_history,
    print_scope_narrowing_disclosure,
    prepare_scan_runtime,
    resolve_noise_snapshot,
    run_scan_generation,
)
from amussis.engine.contracts.review_dimensions.metadata import DISPLAY_NAMES
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_FAILURE,
    EXIT_USAGE,
    CommandError,
    UsageError,
)
from amussis.base.discovery.file_paths import rel
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize, format_name_list, safe_display
from amussis.base.search.query import write_query
from amussis.state_io import work_items_of
from amussis.engine.detectors.test_coverage.io import (
    CoverageReadLoss,
    track_coverage_read_loss,
)
from amussis.engine.scan import phase_failures
from amussis.languages.framework import (
    DetectorCoverageStatus,
    available_langs,
    get_lang,
    record_detector_coverage,
)

from . import preflight as scan_preflight_mod

logger = logging.getLogger(__name__)


class _DegradedScanError(CommandError):
    """A detector phase crashed, so the persisted scan is incomplete.

    Raised only after the merge and the full report: the state on disk is as
    complete as it can be and the user has already seen the results. It exists
    so a wrapper script cannot read a partial scan as a complete one -- exit 1
    is "ran and failed, for a reason you cannot fix by changing the
    invocation" (the exit-code table, docs/reference/cli.md#exit-codes), which is exactly a crashed detector.
    """

    default_exit_code = EXIT_FAILURE


def _degraded_scan_error(
    failures: list[dict], lang_name: str | None = None
) -> _DegradedScanError:
    scope = f" ({lang_name})" if lang_name else ""
    detail = "; ".join(
        str(entry.get("summary") or entry.get("detector") or "unknown phase")
        for entry in failures
    )
    return _DegradedScanError(
        f"Scan degraded{scope}: {len(failures)} detector phase(s) failed — {detail} "
        "The partial scan was persisted; rerun `amussis scan` to retry the "
        "failed phase(s)."
    )


def _raise_if_scan_degraded(runtime) -> None:
    """Fail the process when a detector phase crashed during generation."""
    lang = getattr(runtime, "lang", None)
    failures = phase_failures(lang)
    if failures:
        raise _degraded_scan_error(failures, getattr(lang, "name", None))


def _print_scan_header(lang_label: str) -> None:
    """Print the scan header line."""
    print(colorize(f"\nAmussis Scan{lang_label}\n", "bold"))


def _print_scan_complete_banner() -> None:
    """Print scan completion hint banner."""
    lines = [
        colorize("  Scan complete", "bold"),
        colorize("  " + "─" * 50, "dim"),
    ]
    print("\n".join(lines))


def _show_scan_visibility(noise, effective_include_slow: bool) -> None:
    """Print fast-scan and noise budget visibility hints.

    Side-effect only: conditionally prints scan-mode warnings to stdout.
    All branches may be skipped (full scan, no noise budget hit, no hidden
    issues), so the function can legitimately produce no output.
    """
    if not effective_include_slow:
        print(colorize("  * Fast scan — slow phases (duplicates) skipped", "yellow"))
    if noise.budget_warning:
        print(colorize(f"  * {noise.budget_warning}", "yellow"))
    if noise.hidden_total:
        print(
            colorize(
                f"  * {noise.hidden_total} issues hidden (showing {noise.noise_budget}/detector). "
                "Use `amussis show <detector>` to see all.",
                "dim",
            )
        )


def _show_coverage_preflight(runtime) -> None:
    """Print preflight warnings when scan coverage confidence is reduced."""
    warnings = getattr(runtime, "coverage_warnings", []) or []
    if not isinstance(warnings, list) or not warnings:
        return

    for entry in warnings:
        if not isinstance(entry, dict):
            continue
        summary = str(entry.get("summary", "")).strip()
        impact = str(entry.get("impact", "")).strip()
        remediation = str(entry.get("remediation", "")).strip()
        detector = str(entry.get("detector", "")).strip() or "detector"

        headline = summary or f"Coverage reduced for `{detector}`."
        print(colorize(f"  * Coverage preflight: {headline}", "yellow"))
        if impact:
            print(colorize(f"    Repercussion: {impact}", "dim"))
        if remediation:
            print(colorize(f"    Fix: {remediation}", "dim"))


_COVERAGE_READ_LOSS_DETECTOR = "test_coverage"
_COVERAGE_READ_LOSS_REASON = "unreadable_files"


def _record_coverage_read_loss(
    lang: object, loss: CoverageReadLoss | None
) -> None:
    """Report the coverage files a scan could not read as reduced coverage.

    ``read_coverage_file`` lives inside the heuristics, which have no channel
    to the scan's coverage report; the ledger ``track_coverage_read_loss``
    opens is that channel and this is where it is drained.  Without the drain
    a scan that read only part of its population persisted the same
    ``status: full / confidence: 1.0`` as one that read all of it, and the
    files it could not open simply stopped being untested -- the score rose by
    the amount of the code it had never looked at.

    The framework's recorder owns both channels: it merges the record with a
    hook-degradation record already held under this detector, writes the
    canonical ``detector_coverage`` entry, and reconciles the runtime warning
    list in place.
    """
    if loss is None or not loss.failures:
        return

    paths = sorted(loss.failures)
    kinds = ", ".join(sorted({loss.failures[path] for path in paths}))
    count = len(paths)
    record = DetectorCoverageStatus(
        detector=_COVERAGE_READ_LOSS_DETECTOR,
        status="reduced",
        confidence=loss.confidence,
        summary=(
            f"{count} file{'s' if count != 1 else ''} could not be read for test "
            f"coverage ({kinds}); first: {paths[0]}."
        ),
        impact=(
            "Test health is measured over the files that could be read, so "
            "untested code in these files is not counted against the score."
        ),
        remediation="Fix the file permissions or remove the broken path, then rescan.",
        reason=_COVERAGE_READ_LOSS_REASON,
    )
    record_detector_coverage(lang, record)


def _unscanned_language_counts(
    path: Path, scanned: str | None
) -> list[tuple[str, int]]:
    """Return ``(language, file count)`` for every present language but *scanned*.

    The same predicate ``detect_present_languages`` uses -- the language's own
    file finder reports at least one file under the path -- so the two cannot
    disagree about which languages are present.
    """
    rows: list[tuple[str, int]] = []
    for lang_name in available_langs():
        if lang_name == scanned:
            continue
        try:
            lang = get_lang(lang_name)
            finder = getattr(lang, "file_finder", None)
            count = len(finder(path)) if finder else 0
        except (OSError, ValueError, RuntimeError, AttributeError) as exc:
            log_best_effort_failure(
                logger,
                f"probe file finder for language '{lang_name}'",
                exc,
            )
            continue
        if count > 0:
            rows.append((lang_name, count))
    return sorted(rows, key=lambda row: (-row[1], row[0]))


def _disclose_unscanned_languages(args: argparse.Namespace, runtime) -> None:
    """Say what a single-language scan left out, and how to include it.

    One ``scan`` commits to one language -- the explicit ``--lang`` or the
    auto-detected winner -- and scores only that language's files.  On a
    polyglot tree the headline then reads ``100.0/100`` for a repository whose
    other languages were never opened: three files measured, fifteen implied.
    ``--by-language`` is the remedy, and it has to be said at the moment the
    number is printed rather than reconstructed later by whoever wonders why
    the score moved.
    """
    if getattr(args, "_by_language_child", False):
        return
    scanned = getattr(getattr(runtime, "lang", None), "name", None)
    if not scanned:
        return
    path = Path(getattr(args, "path", None) or get_project_root())
    unscanned = _unscanned_language_counts(path, scanned)
    if not unscanned:
        return
    total = sum(count for _name, count in unscanned)
    listed = ", ".join(f"{name} ({count})" for name, count in unscanned)
    plural = total != 1
    print(
        colorize(
            f"  * Scanned {scanned} only: {total} file{'s' if plural else ''} in "
            f"other language{'s' if plural else ''} "
            f"{'were' if plural else 'was'} not scanned -- {listed}.",
            "yellow",
        )
    )
    print(
        colorize(
            "    The score below covers those files alone, not the project. "
            "Run `amussis scan --by-language` to score every language.",
            "yellow",
        )
    )


def _print_plan_workflow_nudge(state: dict) -> None:
    _print_plan_workflow_nudge_impl(state)


def _print_expired_provisional_overrides(runtime: ScanRuntime) -> None:
    """Report the manual-override reset the importer promised, where the score moves.

    ``review --import --manual-override`` tells the operator those scores "will
    reset on the next scan". The expiry ran inside the merge and its result was
    discarded, so the headline fell back to the placeholder with nothing saying
    so — indistinguishable from a regression, leaving the operator to diff two
    scan outputs to learn that the tool did exactly what it promised.
    """
    keys = getattr(runtime, "expired_provisional_keys", None) or []
    if not keys:
        return
    labels = format_name_list(
        [
            DISPLAY_NAMES.get(key, safe_display(key).replace("_", " "))
            for key in keys
        ],
        limit=0,
    )
    print(
        colorize(
            f"  * Provisional override expired: {labels} reset to unmeasured "
            "(a manual-override score lasts one scan)",
            "yellow",
        )
    )

def _refuse_invalid_lang_runtime_options(args: argparse.Namespace) -> None:
    """Refuse a malformed or unsupported ``--lang-opt`` before anything writes.

    ``prepare_scan_runtime`` raises the same error, but only after
    ``scan_queue_preflight`` has run.  Argument validation belongs above the
    preflight, with the other target checks, so a refused invocation leaves
    no artifact.
    """
    if getattr(args, "by_language", False):
        return
    if not getattr(args, "lang_opt", None):
        return
    lang_cfg = resolve_lang(args)
    if lang_cfg is None:
        return
    try:
        resolve_lang_runtime_options(args, lang_cfg)
    except LangRuntimeOptionsError as exc:
        lang_name = getattr(lang_cfg, "name", None) or "selected"
        raise CommandError(exc.render(lang_name=lang_name), exit_code=EXIT_USAGE) from exc


def _validate_scan_target(args: argparse.Namespace) -> None:
    """Refuse invalid scan arguments before anything writes under the project.

    ``Path("")`` is ``Path(".")``, so an empty value would silently mean "the
    whole project"; a non-directory would be caught only inside
    ``prepare_scan_runtime``, after ``scan_queue_preflight`` had already
    run.  An explicit ``--lang`` is argument validation too, and an unknown
    name must refuse (exit 2) before side effects -- otherwise the exit code
    would depend on whether ``--path`` was also given.  ``--lang-opt`` is
    the same class of check: a malformed or unsupported key must refuse
    before the preflight runs.  ``prepare_scan_runtime`` repeats the checks
    for library callers.
    """
    refuse_empty_target_args(args)
    if getattr(args, "lang", None) is not None:
        resolve_lang(args)
    path = Path(getattr(args, "path", None) or get_project_root())
    if not path.is_dir():
        raise CommandError(
            f"scan --path must point to an existing directory: {path}",
            exit_code=EXIT_USAGE,
        )
    refuse_target_outside_state_root(args, path, command="scan")
    _refuse_invalid_lang_runtime_options(args)
    validate_changed_since_arg(args)


def cmd_scan(args: argparse.Namespace) -> None:
    """Run all detectors, update persistent state, show diff."""
    _validate_scan_target(args)
    if getattr(args, "by_language", False):
        if getattr(args, "lang", None):
            raise UsageError(
                "--lang cannot be combined with --by-language: the sweep "
                "scans every language detected under the path and would "
                "discard the explicit selection. Drop --lang, or run "
                "`scan --lang <name>` for a single language.",
            )
        if getattr(args, "state", None):
            raise UsageError(
                "--state cannot be combined with --by-language: the sweep merges "
                "every detected language into the one project state file "
                "(.amussis/state.json), so the pinned file would be ignored. "
                "Drop --state, or run `scan --lang <name> --state <file>` for one language.",
            )
        scan_preflight_mod.warn_cargo_build_execution(
            Path(getattr(args, "path", None) or get_project_root())
        )
        args._cargo_build_warned = True
        _cmd_scan_by_language(args)
        return
    if not getattr(args, "_cargo_build_warned", False):
        scan_preflight_mod.warn_cargo_build_execution(
            Path(getattr(args, "path", None) or get_project_root())
        )
    scan_preflight_mod.scan_queue_preflight(args)
    try:
        runtime = prepare_scan_runtime(args)
    except LangRuntimeOptionsError as exc:
        lang_cfg = resolve_lang(args)
        lang_name = lang_cfg.name if lang_cfg else "selected"
        raise CommandError(exc.render(lang_name=lang_name), exit_code=2) from exc
    except ScanTargetUnscannableError as exc:
        refusal_path = Path(getattr(args, "path", None) or get_project_root())
        _reconcile_absent_languages(args, refusal_path, rel(str(refusal_path)))
        raise CommandError(str(exc), exit_code=exc.exit_code) from exc
    except NoChangedFilesError as exc:
        print_no_changed_files_message(exc.ref)
        return
    except ScanStateContractError as exc:
        raise CommandError(str(exc), exit_code=2) from exc
    orchestrator = ScanOrchestrator(
        runtime,
        run_scan_generation_fn=run_scan_generation,
        merge_scan_results_fn=merge_scan_results,
        resolve_noise_snapshot_fn=resolve_noise_snapshot,
        persist_reminder_history_fn=persist_reminder_history,
    )
    _print_scan_header(runtime.lang_label)
    if runtime.changed_since_ref and runtime.scoped_files:
        print_changed_since_disclosure(runtime.changed_since_ref, runtime.scoped_files)
    _disclose_unscanned_languages(args, runtime)
    if runtime.reset_subjective_count > 0:
        print(
            colorize(
                "  * Subjective reset "
                f"{runtime.reset_subjective_count} subjective dimensions to 0",
                "yellow",
            )
        )
    _show_coverage_preflight(runtime)

    with track_coverage_read_loss() as coverage_read_loss:
        issues, potentials, codebase_metrics = orchestrator.generate()
    _record_coverage_read_loss(runtime.lang, coverage_read_loss)
    pre_scan_work_ids = set(
        work_items_of(runtime.state) or coerce_mapping(runtime.state.get("issues"))
    )
    merge = orchestrator.merge(issues, potentials, codebase_metrics)
    # A narrowed re-scan repoints the persisted scope; say so in the scan
    # output itself, with the carried count still in the headline -- not
    # only later in `status`.
    print_scope_narrowing_disclosure(merge.scope_disclosure)
    new_assessment_requests = count_new_assessment_requests(
        issues, pre_scan_work_ids
    )
    _print_scan_complete_banner()
    runtime_path = getattr(runtime, "path", None) or get_project_root()
    if runtime.scoped_files is None:
        _reconcile_absent_languages(args, Path(runtime_path), rel(str(runtime_path)))

    noise = orchestrator.noise_snapshot()

    target_value = target_strict_score_from_config(runtime.config)

    show_diff_summary(merge.diff)
    _print_expired_provisional_overrides(runtime)
    show_score_delta(
        runtime.state,
        merge.prev_overall,
        merge.prev_objective,
        merge.prev_strict,
        merge.prev_verified,
        target_strict=target_value,
    )
    _print_plan_workflow_nudge(runtime.state)
    _show_scan_visibility(noise, runtime.effective_include_slow)
    show_scorecard_subjective_measures(runtime.state)
    show_score_model_breakdown(runtime.state)

    new_dim_scores = coerce_mapping(runtime.state.get("dimension_scores"))
    if new_dim_scores and merge.prev_dim_scores:
        show_dimension_deltas(merge.prev_dim_scores, new_dim_scores)

    warnings, narrative = show_post_scan_analysis(
        merge.diff,
        runtime.state,
        runtime.lang,
        target_strict_score=target_value,
        config=runtime.settings,
        new_assessment_requests=new_assessment_requests,
    )
    orchestrator.persist_reminders(narrative)

    write_query(
        build_scan_query_payload(
            runtime.state,
            runtime.config,
            runtime.profile,
            merge.diff,
            warnings,
            narrative,
            merge,
            noise,
        ),
        query_file=query_file_path(),
    )

    badge_path, badge_result = emit_scorecard_badge(
        args, runtime.settings, runtime.state
    )
    print_llm_summary(runtime.state, badge_path, narrative, merge.diff)
    _raise_if_scan_degraded(runtime)
    enforce_explicit_badge_request(args, runtime.settings, badge_result)


def _reconcile_absent_languages(
    args: argparse.Namespace, path: Path, scan_path_rel: str
) -> None:
    """Resolve deleted-file findings in languages with no sources under *path*.

    A language whose files are all gone is never detected again, so its
    records in the one project state stop being merged and would persist
    unmarked forever. The sweep resolves only tree-evidence deletions among
    absent languages' records; an explicit ``--state`` (one named file is
    this invocation's scope) and ``--by-language`` children skip it.
    """
    if getattr(args, "state", None):
        return
    if getattr(args, "_by_language_child", False):
        return
    try:
        summaries = reconcile_absent_language_states(path, scan_path_rel)
    except Exception as exc:  # noqa: BLE001 - reconcile never fails the scan
        log_best_effort_failure(
            logging.getLogger(__name__),
            "reconcile absent-language state files",
            exc,
        )
        return
    for line in summaries:
        print(colorize(f"  * {line}", "yellow"))

def _cmd_scan_by_language(args: argparse.Namespace) -> None:
    path = Path(getattr(args, "path", None) or get_project_root())
    languages = detect_present_languages(path)
    if not languages:
        _reconcile_absent_languages(args, path, rel(str(path)))
        raise CommandError("No languages detected under scan path.", exit_code=EXIT_BLOCKED)
    print(colorize("\nAmussis Scan by Language\n", "bold"))
    print(
        colorize(
            "  Aggregate policy: every language merges into the one project state file (.amussis/state.json); project scores cover the whole document.",
            "dim",
        )
    )
    failures: list[tuple[str, CommandError]] = []
    for lang_name in languages:
        print(colorize(f"\nLanguage: {lang_name}", "bold"))
        lang_args = copy.copy(args)
        lang_args.by_language = False
        lang_args.lang = lang_name
        lang_args.state = None
        lang_args._by_language_child = True
        lang_args._badge_language = lang_name
        lang_args.runtime = None
        try:
            cmd_scan(lang_args)
        except CommandError as exc:
            if exc.exit_code != EXIT_FAILURE:
                raise
            failures.append((lang_name, exc))
    _reconcile_absent_languages(args, path, rel(str(path)))
    if failures:
        raise CommandError(
            "\n".join(f"[{lang}] {exc}" for lang, exc in failures)
        )


__all__ = [
    "cmd_scan",
]
