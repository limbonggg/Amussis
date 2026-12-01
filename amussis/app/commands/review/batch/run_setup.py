"""Batch-run setup for review command: runner selection, deps bundle, packet prep."""

from __future__ import annotations

import json
import subprocess  # nosec B404
import sys
from functools import partial
from pathlib import Path
from typing import cast

from amussis.app.commands.helpers.query import write_query_best_effort
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import (
    CommandError,
    PacketValidationError,
    UsageError,
)
from amussis.base.output.terminal import colorize, format_name_list, log
from amussis.base.search.query_paths import query_file_path
from amussis.intelligence.review.feedback_contract import (
    max_batch_issues_for_dimension_count,
)
from amussis.intelligence.review.prepare import (
    prepare_holistic_review,
)

from amussis.intelligence.review.dimensions.parse import parse_dimensions
from ..importing.cmd import do_import as _do_import
from amussis.intelligence.review.packet.build import (
    build_holistic_packet,
    build_run_batches_next_command,
    prepared_packet_contract,
    resolve_review_packet_context,
)
from amussis.intelligence.review.packet.policy import redacted_review_config
from ..runner_failures import print_failures, print_failures_and_raise
from ..runner_packets import (
    build_batch_import_provenance,
    prepare_run_artifacts,
    run_identity,
    selected_batch_indexes,
    write_packet_snapshot,
)
from ..runner_parallel import BatchExecutionOptions, collect_batch_results, execute_batches
from amussis.app.commands.runner.codex_batch import (
    CodexBatchRunnerDeps,
    FollowupScanDeps,
    run_codex_batch,
    run_followup_scan,
)
from ..runner_opencode import run_opencode_batch
from ..runner_rovodev import run_rovodev_batch
from ..runtime.setup import setup_lang_concrete as _setup_lang
from amussis.intelligence.review.runtime.paths import (
    blind_packet_path as _blind_packet_path,
)
from amussis.intelligence.review.runtime.paths import (
    review_packet_dir as _review_packet_dir,
)
from amussis.intelligence.review.batch.core_models import BatchResultPayload
from amussis.intelligence.review.batch.scope import (
    scored_dimensions_for_lang,
)
from amussis.intelligence.review.batch.core_normalize import normalize_batch_result
from amussis.intelligence.review.batch.core_parse import extract_json_payload, parse_batch_selection
from amussis.intelligence.review.batch.merge import merge_batch_results
from .prompt_template import render_batch_prompt
from . import execution as review_batches_mod

FOLLOWUP_SCAN_TIMEOUT_SECONDS = 45 * 60


def _select_batch_runner(runner: str):
    """Return the per-batch run function matching the requested runner.

    Falls back to ``run_codex_batch`` for unknown runner strings; the
    caller has already validated the runner via ``validate_runner`` by
    the time the dispatch helper is reached during normal flows.

    ``claude`` is rejected explicitly: Claude is not a subprocess runner,
    so silently falling through to ``run_codex_batch`` would spawn a
    ``codex`` subprocess the user never asked for.
    """
    normalized = (runner or "").strip().lower()
    if normalized == "claude":
        raise CommandError(
            "The 'claude' runner does not spawn subprocesses. "
            "Use --run-batches --dry-run to generate prompt files, "
            "launch one subagent per prompt file, write JSON output to "
            "results/batch-N.raw.txt, then import with "
            "--import-run <run-dir> --scan-after-import.",
            exit_code=1,
        )
    if normalized == "opencode":
        return run_opencode_batch
    if normalized == "rovodev":
        return run_rovodev_batch
    return run_codex_batch

_PREPARED_PACKET_CONTRACT_KEY = "prepared_packet_contract"
ABSTRACTION_SUB_AXES = (
    "abstraction_leverage",
    "indirection_cost",
    "interface_honesty",
    "delegation_density",
    "definition_directness",
    "type_discipline",
)
ABSTRACTION_COMPONENT_NAMES = {
    "abstraction_leverage": "Abstraction Leverage",
    "indirection_cost": "Indirection Cost",
    "interface_honesty": "Interface Honesty",
    "delegation_density": "Delegation Density",
    "definition_directness": "Definition Directness",
    "type_discipline": "Type Discipline",
}


def _batch_live_log_interval_seconds(heartbeat_seconds: float) -> float:
    """Clamp the live log polling interval derived from the heartbeat."""
    if heartbeat_seconds <= 0:
        return 5.0
    return max(1.0, min(heartbeat_seconds, 10.0))


def _build_batch_run_deps(
    *,
    args,
    policy,
    project_root: Path,
    use_popen_runner: bool = True,
) -> review_batches_mod.BatchRunDeps:
    """Build the dependency bundle used by prepare/execute/import phases.

    ``use_popen_runner`` is a caller decision carried on the bundle rather than
    a module-level constant: the previous form read ``subprocess.run``'s
    ``__module__`` at import time, so a test that had patched ``subprocess``
    before the first import latched the fallback path for the whole session.
    """
    from amussis.engine.plan_state import load_policy_result, render_policy_block

    policy_result = load_policy_result()
    policy_block = render_policy_block(policy_result.policy)
    if not policy_result.ok:
        print(
            colorize(
                f"  Warning: ignoring malformed project policy ({policy_result.message or 'unknown error'}).",
                "yellow",
            )
        )
    codex_batch_deps = CodexBatchRunnerDeps(
        timeout_seconds=policy.batch_timeout_seconds,
        subprocess_run=subprocess.run,
        timeout_error=subprocess.TimeoutExpired,
        safe_write_text_fn=safe_write_text,
        use_popen_runner=use_popen_runner,
        subprocess_popen=subprocess.Popen,
        live_log_interval_seconds=_batch_live_log_interval_seconds(
            policy.heartbeat_seconds
        ),
        stall_after_output_seconds=policy.stall_kill_seconds,
        max_retries=policy.batch_max_retries,
        retry_backoff_seconds=policy.batch_retry_backoff_seconds,
    )
    followup_scan_deps = FollowupScanDeps(
        project_root=project_root,
        timeout_seconds=FOLLOWUP_SCAN_TIMEOUT_SECONDS,
        python_executable=sys.executable,
        subprocess_run=subprocess.run,
        timeout_error=subprocess.TimeoutExpired,
        colorize_fn=colorize,
    )
    return review_batches_mod.BatchRunDeps(
        run_stamp_fn=run_identity,
        load_or_prepare_packet_fn=_load_or_prepare_packet,
        selected_batch_indexes_fn=lambda args, batch_count: selected_batch_indexes(
            raw_selection=getattr(args, "only_batches", None),
            batch_count=batch_count,
            parse_fn=parse_batch_selection,
            colorize_fn=colorize,
        ),
        prepare_run_artifacts_fn=lambda request: prepare_run_artifacts(
            stamp=request.stamp,
            selected_indexes=request.selected_indexes,
            batches=request.batches,
            packet_path=request.packet_path,
            run_root=request.run_root,
            repo_root=request.repo_root,
            build_prompt_fn=partial(render_batch_prompt, policy_block=policy_block),
            safe_write_text_fn=safe_write_text,
            colorize_fn=colorize,
        ),
        run_batch_fn=partial(
            _select_batch_runner(getattr(args, "runner", "codex")),
            deps=codex_batch_deps,
        ),
        execute_batches_fn=lambda **kwargs: execute_batches(
            tasks=kwargs["tasks"],
            options=BatchExecutionOptions(
                run_parallel=kwargs["options"].run_parallel,
                max_parallel_workers=kwargs["options"].max_parallel_workers,
                heartbeat_seconds=kwargs["options"].heartbeat_seconds,
            ),
            progress_fn=kwargs.get("progress_fn"),
            error_log_fn=kwargs.get("error_log_fn"),
        ),
        collect_batch_results_fn=lambda request: collect_batch_results(
            request=request,
            extract_payload_fn=lambda raw: extract_json_payload(raw, log_fn=log),
            normalize_result_fn=lambda payload, dims: normalize_batch_result(
                payload,
                dims,
                max_batch_issues=max_batch_issues_for_dimension_count(len(dims)),
                abstraction_sub_axes=ABSTRACTION_SUB_AXES,
            ),
        ),
        print_failures_fn=print_failures,
        print_failures_and_raise_fn=print_failures_and_raise,
        merge_batch_results_fn=_merge_batch_results,
        build_import_provenance_fn=build_batch_import_provenance,
        do_import_fn=_do_import,
        run_followup_scan_fn=partial(
            run_followup_scan,
            deps=followup_scan_deps,
        ),
        safe_write_text_fn=safe_write_text,
        colorize_fn=colorize,
        use_popen_runner=use_popen_runner,
    )


def _build_prepared_packet_contract(args, *, config: dict | None) -> dict[str, object]:
    """Build normalized invocation contract for prepared packet reuse."""
    return prepared_packet_contract(resolve_review_packet_context(args), config=config)


def _prepared_packet_contract_mismatch_reason(
    packet: dict[str, object],
    expected_contract: dict[str, object],
) -> str | None:
    """Return mismatch reason for prepared packet reuse, else ``None``."""
    raw_contract = packet.get(_PREPARED_PACKET_CONTRACT_KEY)
    if not isinstance(raw_contract, dict):
        return "missing prepared packet contract metadata"

    for key in (
        "path",
        "state_path",
        "dimensions",
        "retrospective",
        "retrospective_max_issues",
        "retrospective_max_batch_items",
        "config_hash",
    ):
        if raw_contract.get(key) != expected_contract.get(key):
            return f"contract field '{key}' differs"
    return None


def _try_load_prepared_packet(
    *,
    expected_contract: dict[str, object],
) -> tuple[dict | None, str | None]:
    """Load prepared packet from query.json when shape and contract match."""
    try:
        qf = query_file_path()
        if not qf.exists():
            return None, None
        data = json.loads(qf.read_text())
    except (OSError, json.JSONDecodeError, RuntimeError):
        return None, "query.json is missing or invalid JSON"
    if not isinstance(data, dict):
        return None, "prepared packet payload is not an object"
    if "investigation_batches" not in data:
        return None, "prepared packet is missing investigation batches"
    batches = data["investigation_batches"]
    if not isinstance(batches, list) or not batches:
        return None, "prepared packet has no investigation batches"

    mismatch_reason = _prepared_packet_contract_mismatch_reason(
        data,
        expected_contract,
    )
    if mismatch_reason is not None:
        return None, mismatch_reason
    return data, None


def _merge_batch_results(batch_results: list[object]) -> dict[str, object]:
    """Deterministically merge assessments/issues across batch outputs."""
    normalized_results: list[BatchResultPayload] = []
    for result in batch_results:
        if hasattr(result, "to_dict") and callable(result.to_dict):
            payload = result.to_dict()
            if isinstance(payload, dict):
                normalized_results.append(cast(BatchResultPayload, payload))
                continue
        if isinstance(result, dict):
            normalized_results.append(cast(BatchResultPayload, result))
    return merge_batch_results(
        normalized_results,
        abstraction_sub_axes=ABSTRACTION_SUB_AXES,
        abstraction_component_names=ABSTRACTION_COMPONENT_NAMES,
    )


def _load_or_prepare_packet(
    request: review_batches_mod.LoadOrPreparePacketRequest,
) -> tuple[dict, Path, Path]:
    """Load packet override or prepare a fresh packet snapshot."""
    args = request.args
    state = request.state
    lang = request.lang
    config = request.config
    stamp = request.stamp
    packet_override = getattr(args, "packet", None)
    if packet_override:
        override_path = Path(packet_override)
        if not override_path.exists():
            raise PacketValidationError(f"packet not found: {packet_override}")
        try:
            packet = json.loads(override_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise PacketValidationError(f"reading packet: {exc}") from exc
        packet.pop("blind_packet_path", None)
        packet_path, blind_path = write_packet_snapshot(
            packet,
            stamp=stamp,
            review_packet_dir=_review_packet_dir(),
            blind_path=_blind_packet_path(stamp=stamp),
            safe_write_text_fn=safe_write_text,
        )
        print(colorize(f"  Immutable packet: {packet_path}", "dim"))
        print(colorize(f"  Blind packet: {blind_path}", "dim"))
        return packet, packet_path, blind_path

    dims = parse_dimensions(args)

    if dims:
        lang_obj = lang
        lang_name = getattr(lang_obj, "name", None) or str(getattr(lang_obj, "lang", ""))
        if lang_name:
            valid_dims = set(scored_dimensions_for_lang(lang_name))
            if valid_dims:
                invalid = sorted(dims - valid_dims)
                if invalid:
                    valid_list = ", ".join(sorted(valid_dims))
                    raise UsageError(
                        f"Invalid dimensions for language '{lang_name}': "
                        f"{format_name_list(invalid)}. "
                        f"Valid dimensions: {valid_list}",
                    )

    expected_contract = _build_prepared_packet_contract(args, config=config)
    if not dims:
        prepared, mismatch_reason = _try_load_prepared_packet(
            expected_contract=expected_contract,
        )
        if prepared is not None:
            print(colorize("  Reusing prepared packet from query.json", "dim"))
            prepared.pop("blind_packet_path", None)
            blind_target = _blind_packet_path(stamp=stamp)
            packet_path, blind_saved = write_packet_snapshot(
                prepared,
                stamp=stamp,
                review_packet_dir=_review_packet_dir(),
                blind_path=blind_target,
                safe_write_text_fn=safe_write_text,
            )
            prepared["blind_packet_path"] = str(blind_saved)
            write_query_best_effort(
                prepared,
                context="review packet query update",
            )
            print(colorize(f"  Immutable packet: {packet_path}", "dim"))
            print(colorize(f"  Blind packet: {blind_saved}", "dim"))
            return prepared, packet_path, blind_saved
        if mismatch_reason:
            print(
                colorize(
                    f"  Prepared packet reuse rejected: {mismatch_reason}; rebuilding.",
                    "dim",
                )
            )

    context = resolve_review_packet_context(args)
    packet, _lang_name = build_holistic_packet(
        state=state,
        lang=lang,
        config=config,
        context=context,
        setup_lang_fn=_setup_lang,
        prepare_holistic_review_fn=prepare_holistic_review,
    )
    packet["config"] = redacted_review_config(config)
    packet[_PREPARED_PACKET_CONTRACT_KEY] = expected_contract
    packet["next_command"] = build_run_batches_next_command(context)
    packet_path, blind_saved = write_packet_snapshot(
        packet,
        stamp=stamp,
        review_packet_dir=_review_packet_dir(),
        blind_path=_blind_packet_path(stamp=stamp),
        safe_write_text_fn=safe_write_text,
    )
    packet["blind_packet_path"] = str(blind_saved)
    write_query_best_effort(
        packet,
        context="review packet query update",
    )
    print(colorize(f"  Immutable packet: {packet_path}", "dim"))
    print(colorize(f"  Blind packet: {blind_saved}", "dim"))
    return packet, packet_path, blind_saved
