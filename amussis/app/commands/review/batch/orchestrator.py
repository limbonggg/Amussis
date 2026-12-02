"""Review batch merge/import orchestration (facade over run_setup)."""

from __future__ import annotations

import json
import subprocess  # nosec B404
import sys
from pathlib import Path

from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import (
    EXIT_FAILURE,
    CommandError,
    PacketValidationError,
    UsageError,
)
from amussis.base.output.terminal import colorize, format_name_list, log
from amussis.intelligence.review.feedback_contract import (
    max_batch_issues_for_dimension_count,
)

from ..importing.cmd import do_import as _do_import
from ..importing.flags import ReviewImportConfig
from ..prompt_sections import explode_to_single_dimension
from ..runner_failures import print_failures_and_raise
from ..runner_packets import build_batch_import_provenance, selected_batch_indexes
from ..runner_parallel import collect_batch_results
from amussis.app.commands.runner.codex_batch import (
    FollowupScanDeps,
    run_followup_scan_or_raise,
)
from amussis.intelligence.review.runtime.paths import (
    runtime_project_root as _runtime_project_root,
)
from amussis.intelligence.review.runtime.paths import (
    subagent_runs_dir as _subagent_runs_dir,
)
from amussis.intelligence.review.batch.scope import (
    ensure_packet_dimensions_scored,
    normalize_dimension_list,
    partition_stale_batches,
    print_skipped_stale_batches_notice,
    require_batches,
    scored_dimensions_for_lang,
    selected_batch_dimensions,
)
from amussis.intelligence.review.batch.core_normalize import normalize_batch_result
from amussis.intelligence.review.batch.core_parse import extract_json_payload, parse_batch_selection
from . import execution_phases as review_batch_phases_mod
from . import execution as review_batches_mod
from .execution_results import (
    enforce_import_coverage as _enforce_import_coverage,
    merge_and_write_results as _merge_and_write_results,
)
from .run_setup import (
    ABSTRACTION_SUB_AXES,
    FOLLOWUP_SCAN_TIMEOUT_SECONDS,
    _build_batch_run_deps,
    _load_or_prepare_packet,
    _merge_batch_results,
    _select_batch_runner,
    _try_load_prepared_packet,
)

def do_run_batches(
    args,
    state,
    lang,
    state_file,
    config: dict | None = None,
    *,
    use_popen_runner: bool = True,
) -> None:
    """Run holistic investigation batches with a local subagent runner."""
    from amussis.intelligence.review.runtime.policy import resolve_batch_run_policy  # noqa: PLC0415

    project_root = _runtime_project_root()
    subagent_runs_dir = _subagent_runs_dir()
    policy = resolve_batch_run_policy(args)
    batch_deps = _build_batch_run_deps(
        args=args,
        policy=policy,
        project_root=project_root,
        use_popen_runner=use_popen_runner,
    )
    prepared = review_batch_phases_mod.prepare_batch_run(
        args=args,
        state=state,
        lang=lang,
        config=config or {},
        deps=batch_deps,
        project_root=project_root,
        subagent_runs_dir=subagent_runs_dir,
    )
    if prepared is None:
        return

    executed = review_batch_phases_mod.execute_batch_run(
        prepared=prepared,
        deps=batch_deps,
    )
    review_batch_phases_mod.merge_and_import_batch_run(
        prepared=prepared,
        executed=executed,
        state_file=state_file,
        deps=batch_deps,
    )

def _validate_run_dir(run_dir: Path) -> tuple[dict, Path, str]:
    """Validate run directory, load summary, and return (summary, blind_packet_path, immutable_packet_path).

    Raises CommandError on any validation failure.
    """
    if not run_dir.is_dir():
        raise UsageError(f"run directory not found: {run_dir}")

    summary_path = run_dir / "run_summary.json"
    if not summary_path.exists():
        raise UsageError(f"no run_summary.json in {run_dir}")
    try:
        summary = json.loads(summary_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise UsageError(f"Error reading run summary: {exc}") from exc

    selected = summary.get("selected_batches", [])
    blind_packet_path = Path(str(summary.get("blind_packet", "")))
    immutable_packet_path = str(summary.get("immutable_packet", ""))

    if not selected:
        raise UsageError("no selected batches in run summary.")
    if not blind_packet_path.exists():
        raise PacketValidationError(f"blind packet not found: {blind_packet_path}")

    try:
        packet = json.loads(Path(immutable_packet_path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise PacketValidationError(f"Error reading immutable packet: {exc}") from exc

    summary["_packet"] = packet
    return summary, blind_packet_path, immutable_packet_path


def do_import_run(
    run_dir_path: str,
    state: dict,
    lang,
    state_file: str,
    *,
    config: dict | None = None,
    allow_partial: bool = False,
    scan_after_import: bool = False,
    scan_path: str = ".",
    dry_run: bool = False,
    only_batches: str | None = None,
) -> None:
    """Re-import results from a completed run directory.

    Replays the merge+provenance+import step that normally runs at the end of
    ``--run-batches``.  Useful when the original pipeline was interrupted (e.g.
    broken pipe from background execution) but all batch results completed.
    ``only_batches`` selects absolute packet indexes from the original recorded run.
    """
    run_dir = Path(run_dir_path)
    summary, blind_packet_path, _immutable_path = _validate_run_dir(run_dir)

    runner = str(summary.get("runner", "codex"))
    stamp = str(summary.get("run_stamp", ""))
    recorded = summary.get("selected_batches", [])
    packet = summary.pop("_packet", {})
    allowed_dims = {str(d) for d in packet.get("dimensions", []) if isinstance(d, str)}
    lang_name = getattr(lang, "name", None) or str(getattr(lang, "lang", ""))
    scored_dimensions = scored_dimensions_for_lang(lang_name) if lang_name else []
    if not isinstance(recorded, list) or any(type(index) is not int for index in recorded):
        raise PacketValidationError(
            "Error: invalid selected_batches in run summary."
        )
    raw_dim_prompts = packet.get("dimension_prompts")
    batches = explode_to_single_dimension(
        require_batches(packet, colorize_fn=colorize),
        dimension_prompts=raw_dim_prompts if isinstance(raw_dim_prompts, dict) else None,
    )
    selected_indexes = [index - 1 for index in recorded]
    declared_dimensions = normalize_dimension_list(packet.get("dimensions", []))
    packet_dimensions = selected_batch_dimensions(
        batches=batches,
        selected_indexes=selected_indexes,
        packet_dimensions=declared_dimensions,
    )
    if only_batches is not None:
        requested_indexes = selected_batch_indexes(
            raw_selection=only_batches,
            batch_count=len(batches),
            parse_fn=parse_batch_selection,
            colorize_fn=colorize,
        )
        unrecorded = sorted(set(requested_indexes) - set(selected_indexes))
        if unrecorded:
            raise PacketValidationError(
                "Error: requested batches were not selected in the original run: "
                f"{[index + 1 for index in unrecorded]}",
                exit_code=2,
            )
        selected_indexes = requested_indexes
    if allow_partial:
        scoreable_indexes, stale_dims = partition_stale_batches(
            batches=batches,
            selected_indexes=selected_indexes,
            scored_dims=scored_dimensions,
        )
        if stale_dims:
            print_skipped_stale_batches_notice(
                stale_dims=stale_dims,
                skipped_count=len(selected_indexes) - len(scoreable_indexes),
                colorize_fn=colorize,
            )
        if not scoreable_indexes:
            raise PacketValidationError(
                "Error: --allow-partial cannot save this replay: every selected "
                "batch targets dimension(s) language "
                f"'{lang_name}' does not score: {format_name_list(stale_dims)}. "
                "Its assessments cannot be imported; re-run the review with a "
                "freshly prepared packet."
            )
        selected_indexes = scoreable_indexes
    packet_dimensions = selected_batch_dimensions(
        batches=batches,
        selected_indexes=selected_indexes,
        packet_dimensions=declared_dimensions,
    )
    ensure_packet_dimensions_scored(
        packet_dims=packet_dimensions,
        scored_dims=scored_dimensions,
        lang_name=lang_name,
        source=f"recorded run '{run_dir_path}' selected batches",
        allow_partial=allow_partial,
    )

    results_dir = run_dir / "results"
    output_files = {
        idx: results_dir / f"batch-{idx + 1}.raw.txt"
        for idx in selected_indexes
    }

    missing = [idx + 1 for idx in selected_indexes if not output_files[idx].exists()]
    if missing:
        if not results_dir.exists():
            hint = (
                f"Results directory does not exist: {results_dir}\n"
                "  Did you run --run-batches or launch subagents to produce results first?"
            )
            raise UsageError(hint)
        elif len(missing) == len(selected_indexes):
            hint = (
                f"No result files found in {results_dir}\n"
                "  Each subagent must write its output to results/batch-N.raw.txt.\n"
                "  Run --run-batches first, or launch subagents on the prompts/ files manually."
            )
            raise UsageError(hint)
        elif allow_partial:
            missing_set = {idx - 1 for idx in missing}
            selected_indexes = [idx for idx in selected_indexes if idx not in missing_set]
            output_files = {idx: output_files[idx] for idx in selected_indexes}
        else:
            hint = (
                f"Missing result files in {results_dir}: batches {missing}\n"
                "  Re-run the failed batches or use --allow-partial to import what succeeded."
            )
            raise UsageError(hint)

    batch_results, failures = collect_batch_results(
        request=review_batches_mod.CollectBatchResultsRequest(
            selected_indexes=selected_indexes,
            failures=[],
            output_files=output_files,
            allowed_dims=allowed_dims,
        ),
        extract_payload_fn=lambda raw: extract_json_payload(raw, log_fn=log),
        normalize_result_fn=lambda payload, dims: normalize_batch_result(
            payload,
            dims,
            max_batch_issues=max_batch_issues_for_dimension_count(len(dims)),
            abstraction_sub_axes=ABSTRACTION_SUB_AXES,
        ),
    )

    if not batch_results:
        raise UsageError("no valid batch results could be parsed.")
    if failures and not allow_partial:
        print_failures_and_raise(
            failures=failures,
            packet_path=Path(_immutable_path),
            logs_dir=run_dir / "logs",
            colorize_fn=colorize,
        )

    print(colorize(f"  Parsed {len(batch_results)} batch results from {run_dir}", "bold"))
    if failures:
        print(colorize(f"  Warning: {len(failures)} batches failed to parse: {[f + 1 for f in failures]}", "yellow"))

    successful_indexes = [idx for idx in selected_indexes if idx not in set(failures)]

    merged_path, missing_after_import = _merge_and_write_results(
        merge_batch_results_fn=_merge_batch_results,
        build_import_provenance_fn=build_batch_import_provenance,
        batch_results=batch_results,
        batches=batches,
        successful_indexes=successful_indexes,
        packet=packet,
        packet_dimensions=packet_dimensions,
        scored_dimensions=scored_dimensions,
        scan_path=scan_path,
        runner=runner,
        prompt_packet_path=blind_packet_path,
        stamp=stamp,
        run_dir=run_dir,
        safe_write_text_fn=safe_write_text,
        colorize_fn=colorize,
    )
    _enforce_import_coverage(
        missing_after_import=missing_after_import,
        packet_dimensions=packet_dimensions,
        allow_partial=allow_partial,
        scan_path=scan_path,
        colorize_fn=colorize,
    )

    pending_error = _do_import(
        str(merged_path),
        state,
        lang,
        state_file,
        import_config=ReviewImportConfig(
            config=config,
            allow_partial=allow_partial,
            trusted_assessment_source=True,
            trusted_assessment_label=f"trusted import-run replay from {run_dir.name}",
        ),
        dry_run=dry_run,
    )

    if scan_after_import and not dry_run:
        lang_name = getattr(lang, "name", None) or str(getattr(lang, "lang", ""))
        if lang_name:
            run_followup_scan_or_raise(
                lang_name=lang_name,
                scan_path=scan_path,
                state_file=state_file,
                deps=FollowupScanDeps(
                    project_root=_runtime_project_root(),
                    timeout_seconds=FOLLOWUP_SCAN_TIMEOUT_SECONDS,
                    python_executable=sys.executable,
                    subprocess_run=subprocess.run,
                    timeout_error=subprocess.TimeoutExpired,
                    colorize_fn=colorize,
                ),
                error_message="Error: follow-up scan failed with exit code {code}.",
            )

    if isinstance(pending_error, CommandError):
        raise pending_error
