"""Prepare flow for review command."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.query import write_query
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize, format_name_list

from amussis.intelligence.review.packet.build import (
    build_review_packet_payload,
    build_run_batches_next_command,
    resolve_review_packet_context,
)
from .packet.build import write_review_packet_snapshot
from .runner_packets import run_identity
from .runtime.setup import setup_lang_concrete
from amussis.intelligence.review.runtime.paths import (
    blind_packet_path,
    review_packet_dir,
    runtime_project_root,
    subagent_runs_dir,
)


def _run_artifacts_display_dir() -> str:
    """The subagent run root as the workflow hint should name it.

    ``--run-batches --dry-run`` writes under :func:`subagent_runs_dir`, so the
    hint is spelled from that resolver rather than a second literal.  The
    documented form is project-relative; a caller that pinned the run root
    elsewhere gets the resolved absolute path, which is where the artifacts
    actually land.
    """
    runs_dir = subagent_runs_dir()
    try:
        return runs_dir.relative_to(runtime_project_root()).as_posix()
    except ValueError:
        return runs_dir.as_posix()


def do_prepare(
    args,
    state,
    lang,
    _state_path,
    *,
    config: dict,
) -> None:
    """Prepare mode: holistic-only review packet in query.json."""
    context = resolve_review_packet_context(args)
    next_command = build_run_batches_next_command(context)

    # Keep prepare and external-start on one packet-construction contract.
    try:
        data = build_review_packet_payload(
            state=state,
            lang=lang,
            config=config,
            context=context,
            next_command=next_command,
            setup_lang_fn=setup_lang_concrete,
        )
    except ValueError as exc:
        msg = str(exc).strip()
        if not msg:
            msg = f"no files found at path '{context.path}'. Nothing to review."
        scan_path = state.get("scan_path") if isinstance(state, dict) else None
        if scan_path:
            msg += (
                f"\nHint: your last scan used --path {scan_path}. "
                f"Try: amussis review --prepare --path {scan_path}"
            )
        else:
            msg += "\nHint: pass --path <dir> matching the path used during scan."
        raise CommandError(msg, exit_code=1) from exc

    stamp = run_identity()
    blind_path = blind_packet_path(stamp=stamp)
    _write_blind_packet_snapshot(data, blind_path=blind_path, stamp=stamp)
    # Publish the path rather than let anything guess a filename: the name is
    # per-run, and a guess is exactly how two concurrent runs overwrite each
    # other.  Set it after the snapshot write so the blind copy stays a pure
    # packet — the location lives in ``query.json`` and on the printed line.
    data["blind_packet_path"] = str(blind_path)
    write_query(data)
    _print_prepare_summary(
        data,
        next_command=next_command,
        retrospective=context.retrospective,
        blind_path=blind_path,
    )


def _write_blind_packet_snapshot(
    data: dict[str, Any], *, stamp: str, blind_path: Path
) -> None:
    """Persist the packet snapshots and prove the blind copy matches the query.

    ``review --prepare`` is the documented first step for every blind-review
    workflow, and the guidance a reviewer is handed points at the path this
    command prints and stores as ``query.json["blind_packet_path"]``.  Leaving
    the write to the batch/external flows meant that file either did not exist
    after step 1 or was a leftover from an earlier run whose dimensions no
    longer matched the packet in ``query.json``.  The name carries ``stamp``
    so a second prepare cannot overwrite the packet a first run's reviewer was
    handed.
    """
    try:
        _packet_path, written_blind_path = write_review_packet_snapshot(
            data,
            stamp=stamp,
            review_packet_dir_override=review_packet_dir(),
            blind_path_override=blind_path,
            safe_write_text_fn=safe_write_text,
        )
    except OSError as exc:
        raise CommandError(
            f"Error: could not write the blind review packet to {blind_path}: {exc}",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        ) from exc
    _verify_blind_packet_matches_query(written_blind_path, data)

def _verify_blind_packet_matches_query(blind_path: Path, data: dict[str, Any]) -> None:
    """Refuse a blind packet that does not describe the packet just prepared."""
    try:
        blind_payload = json.loads(blind_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise CommandError(
            f"Error: could not read back the blind review packet {blind_path}: {exc}",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        ) from exc
    if not isinstance(blind_payload, dict):
        raise CommandError(
            f"Error: blind review packet {blind_path} is not a JSON object.",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        )
    expected = _dimension_key(data.get("dimensions"))
    written = _dimension_key(blind_payload.get("dimensions"))
    if expected != written:
        raise CommandError(
            "Error: the blind review packet does not match the prepared packet "
            f"(dimensions {written!r} on disk vs {expected!r} prepared). "
            "Rerun `amussis review --prepare` so reviewers read this run's packet.",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        )

def _dimension_key(raw: object) -> tuple[str, ...] | None:
    """Return a comparable, order-insensitive key for a packet dimension list."""
    if not isinstance(raw, list):
        return None
    return tuple(sorted({str(item).strip() for item in raw if str(item).strip()}))

def _invalid_dimension_notices(data: dict) -> list[str]:
    """Return one notice per source of dimensions the language does not define.

    The packet's ``invalid_dimensions`` carries names it was asked for that
    the language defines nowhere: no rubric, no scorecard entry. Two sources
    exist, and those are the two the producer writes
    (``prepare_holistic_orchestration``): ``requested`` (CLI/API request) and
    ``default`` (the language's default list). There is deliberately no
    ``config`` source — no writer emits it, and a reader that accepts one
    documents a wiring that does not exist.

    The CLI prepare door refuses unknown names before a packet can exist
    (``intelligence/review/dimensions/parse.py``), so on that path the field
    is empty; this warning is the belt-and-braces surface for a direct API
    caller handing ``prepare_holistic_review_payload`` names the language has
    no rubric for.
    Those names still get a synthesized batch with no files
    (``prepare_batches_builders``). What the coverage gate then does depends
    on the name: if the language scores it (a default dimension whose rubric
    is missing), the gate demands its assessment; if it does not, the gate
    excludes it and says so (``batch/execution_results.py``). The message
    therefore cannot claim one outcome for every name.
    """
    raw = data.get("invalid_dimensions")
    if not isinstance(raw, dict):
        return []
    notices: list[str] = []
    for source in ("requested", "default"):
        values = raw.get(source)
        if not isinstance(values, list):
            continue
        names = sorted({str(value).strip() for value in values if str(value).strip()})
        if names:
            notices.append(f"{source}: {format_name_list(names)}")
    return notices

def _print_prepare_summary(
    data: dict, *, next_command: str, retrospective: bool, blind_path: Path,
) -> None:
    """Print the prepare summary to the terminal."""
    total = data.get("total_files", 0)
    batches = data.get("investigation_batches", [])
    print(colorize(f"\n  Holistic review prepared: {total} files in codebase", "bold"))
    if retrospective:
        print(
            colorize(
                "  Retrospective context enabled: historical review issues injected into packet.",
                "dim",
            )
        )
    invalid_notices = _invalid_dimension_notices(data)
    if invalid_notices:
        print(
            colorize(
                "\n  WARNING: no review rubric is defined for these dimensions;"
                " their batches will be empty, and any name the language still"
                " scores is demanded by the coverage gate:",
                "yellow",
            )
        )
        for notice in invalid_notices:
            print(colorize(f"    {notice}", "yellow"))
    if batches:
        print(
            colorize(
                "\n  Investigation batches (independent — can run in parallel):", "bold"
            )
        )
        for i, batch in enumerate(batches, 1):
            print(
                colorize(
                    f"    {i}. {batch['name']} — {batch['why']}",
                    "dim",
                )
            )
    print(colorize(f"\n  Blind packet: {blind_path}", "bold"))
    print(
        colorize(
            "  Reviewers must read that file only (score-anchoring fields are stripped).",
            "dim",
        )
    )
    print(colorize("\n  Workflow:", "bold"))
    for step_i, step in enumerate(data.get("workflow", []), 1):
        print(colorize(f"    {step_i}. {step}", "dim"))
    n_batches = len(data.get("investigation_batches", []))
    runs_dir = _run_artifacts_display_dir()
    print(colorize("\n  AGENT PLAN — pick the path matching your runner:", "yellow"))
    print(
        colorize(
            "  1. Codex: `amussis review --run-batches --runner codex --parallel --scan-after-import`",
            "dim",
        )
    )
    print(
        colorize(
            "  1b. Rovo Dev: `amussis review --run-batches --runner rovodev --parallel --scan-after-import`",
            "dim",
        )
    )
    print(
        colorize(
            f"  2. Claude / other agent: `amussis review --run-batches --dry-run`"
            f" → generates {n_batches} prompt files in {runs_dir}/<run>/prompts/."
            f" Launch {n_batches} subagents in parallel (one per prompt),"
            " write output to the matching results/ file,"
            " then `amussis review --import-run <run-dir> --scan-after-import`",
            "dim",
        )
    )
    print(
        colorize(
            "  3. Cloud/external: `amussis review --external-start --external-runner claude` → follow template → `--external-submit`",
            "dim",
        )
    )
    print(
        colorize(
            "  4. Issues-only fallback: `amussis review --import issues.json`",
            "dim",
        )
    )
    print(
        colorize(
            "  5. Emergency only: `--manual-override --attest \"<why>\"` (provisional; expires on next scan)",
            "dim",
        )
    )
    print(
        colorize(
            "\n  → query.json updated. Batches are pre-defined — do NOT regroup dimensions yourself.",
            "cyan",
        )
    )


__all__ = ["do_prepare"]
