"""Rovo Dev (acli rovodev) batch runner for review batch execution.

Rovo Dev's CLI (``acli rovodev run``) enters non-interactive
single-instruction mode whenever a positional instruction is provided.
The runner invokes::

    acli rovodev run --yolo "<instruction>"

``--yolo`` disables permission prompts so the agent can write the
per-batch output file unattended; opt out by setting
``AMUSSIS_ROVODEV_NO_YOLO=1`` (only useful in interactive review work
since batch runs cannot answer prompts).

Unlike codex/opencode the CLI does not stream a structured NDJSON envelope
of the model's reply; instead, the agent operates inside the workspace and
follows the prompt's own instructions. Our review prompt explicitly tells
the agent to ``write ONLY valid JSON to <output_file>``, so the file
written by the agent is the canonical payload.

The runner mirrors :mod:`runner_opencode` for stdout-payload recovery so
that callers still get a usable file when the agent emits the JSON
inline (e.g. when permission checks block the file write but the JSON
is still in the agent's reply).
"""

from __future__ import annotations

import os
from pathlib import Path

from amussis.app.commands.runner.batch_runner import run_payload_batch
from amussis.app.commands.runner.codex_batch import (
    CodexBatchRunnerDeps,
    _resolve_executable,
    _wrap_cmd_c,
)

from .runner_process_impl.attempts import (
    handle_early_attempt_return as _handle_early_attempt_return,
    handle_failed_attempt as _handle_failed_attempt,
    handle_successful_attempt as _handle_successful_attempt,
    handle_timeout_or_stall as _handle_timeout_or_stall,
    resolve_retry_config as _resolve_retry_config,
    run_batch_attempt as _run_batch_attempt,
)
from .runner_process_impl.io import RovodevJsonObjectScanner, _output_file_has_json_payload


def rovodev_batch_command(*, prompt: str, repo_root: Path) -> list[str]:
    """Build one ``acli rovodev run`` command line for a batch prompt.

    ``acli rovodev run`` enters non-interactive mode automatically whenever a
    positional instruction is provided. Permission checks are disabled by default via ``--yolo``
    so the agent can write the per-batch output file without prompting; set
    ``AMUSSIS_ROVODEV_NO_YOLO=1`` to opt out.

    Honours optional environment overrides:

    - ``AMUSSIS_ROVODEV_EXECUTABLE`` overrides the ``acli`` executable
      name (useful when the binary is shipped under a different name in CI).
    - ``AMUSSIS_ROVODEV_NO_YOLO=1`` disables the default ``--yolo`` flag
      so the agent will request per-tool permission (only useful in
      interactive review work — batch runs cannot answer prompts).
    - ``AMUSSIS_ROVODEV_OUTPUT_SCHEMA`` may be either an inline JSON
      schema string or a path to a schema file; when set, it's passed via
      ``--output-schema`` so the agent's reply is constrained to the
      schema. Combine with the amussis review JSON contract for
      strictly-shaped batch results.
    - ``AMUSSIS_ROVODEV_EXTRA_ARGS`` is shell-split and appended verbatim
      before the prompt, allowing power users to pass ``--config-override``,
      ``--restore``, ``--worktree``, etc. without code changes.

    The repo root is set as the subprocess working directory by the
    surrounding ``run_batch_attempt`` infrastructure (Rovo Dev operates
    on the current working directory).
    """
    del repo_root
    executable = os.environ.get("AMUSSIS_ROVODEV_EXECUTABLE", "").strip() or "acli"
    prefix = _resolve_executable(executable)
    cmd: list[str] = [*prefix, "rovodev", "run"]
    if os.environ.get("AMUSSIS_ROVODEV_NO_YOLO", "").strip() not in {"1", "true", "yes"}:
        cmd.append("--yolo")
    schema = os.environ.get("AMUSSIS_ROVODEV_OUTPUT_SCHEMA", "").strip()
    if schema:
        cmd.extend(["--output-schema", schema])
    extra = os.environ.get("AMUSSIS_ROVODEV_EXTRA_ARGS", "").strip()
    if extra:
        import shlex

        cmd.extend(shlex.split(extra))
    cmd.append(prompt)
    return _wrap_cmd_c(cmd)


def _capture_rovodev_stdout_payload(
    *, result, output_file: Path, deps: CodexBatchRunnerDeps
) -> str | None:
    """Persist a recoverable JSON payload found in Rovo Dev stdout text."""
    return _persist_rovodev_payload_text(
        extracted_text=result.stdout_text,
        output_file=output_file,
        deps=deps,
    )


def _extract_json_object(text: str) -> str | None:
    """Return the last brace-balanced JSON object substring in ``text``.

    Rovo Dev does not emit NDJSON like OpenCode; the model's reply is
    plain text that may contain narration around the JSON payload. We
    walk the text and return the *last* fully balanced object so the
    final answer wins over any earlier draft inside the same response.
    """
    if not text:
        return None
    scanner = RovodevJsonObjectScanner()
    scanner.feed(text)
    return scanner.last_object()


def _persist_rovodev_payload_text(
    *, extracted_text: str, output_file: Path, deps: CodexBatchRunnerDeps
) -> str | None:
    """Persist a Rovo Dev JSON payload to ``output_file`` if recoverable."""
    if not extracted_text:
        return None
    candidate = _extract_json_object(extracted_text)
    if candidate is None:
        return None
    try:
        deps.safe_write_text_fn(output_file, candidate)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return candidate

def _build_live_rovodev_stdout_observer(
    *, output_file: Path, deps: CodexBatchRunnerDeps
):
    """Persist recoverable Rovo Dev payloads while stdout is still streaming.

    Rovo Dev narrates around its JSON and a payload can span many chunks, so
    the observer feeds a stateful :class:`RovodevJsonObjectScanner` and
    persists only when a new completed object appears.  Re-scanning the whole
    accumulated text per chunk is what made this path quadratic.
    """
    scanner = RovodevJsonObjectScanner()
    last_persisted_text: str | None = None

    def _observe(chunk: str) -> None:
        nonlocal last_persisted_text
        if chunk:
            scanner.feed(chunk)
        candidate = scanner.last_object()
        if candidate is None or candidate == last_persisted_text:
            return
        try:
            deps.safe_write_text_fn(output_file, candidate)
        except (OSError, RuntimeError, TypeError, ValueError):
            return
        last_persisted_text = candidate

    return _observe


def _restore_rovodev_recoverable_payload(
    *, recoverable_text: str | None, output_file: Path, deps: CodexBatchRunnerDeps
) -> None:
    """Restore the last known-good Rovo Dev payload for downstream recovery."""
    if not recoverable_text or _output_file_has_json_payload(output_file):
        return
    try:
        deps.safe_write_text_fn(output_file, recoverable_text)
    except (OSError, RuntimeError, TypeError, ValueError):
        return


def run_rovodev_batch(
    *,
    prompt: str,
    repo_root: Path,
    output_file: Path,
    log_file: Path,
    deps: CodexBatchRunnerDeps,
    rovodev_batch_command_fn=None,
) -> int:
    """Execute one Rovo Dev batch and return a stable CLI-style status code.

    Mirrors :func:`run_opencode_batch` to reuse the shared retry/stall/
    timeout infrastructure. The Rovo Dev agent is expected to follow the
    prompt's instruction to write JSON to ``output_file``; if it instead
    emits JSON inline, the runner recovers the payload from stdout.
    """
    if rovodev_batch_command_fn is None:
        rovodev_batch_command_fn = rovodev_batch_command
    cmd = rovodev_batch_command_fn(
        prompt=prompt,
        repo_root=repo_root,
    )
    return run_payload_batch(
        cmd=cmd,
        output_file=output_file,
        log_file=log_file,
        deps=deps,
        stdin_text=None,
        build_stdout_observer=_build_live_rovodev_stdout_observer,
        capture_stdout_payload=_capture_rovodev_stdout_payload,
        restore_recoverable_payload=_restore_rovodev_recoverable_payload,
        resolve_retry_config=_resolve_retry_config,
        run_batch_attempt=_run_batch_attempt,
        handle_early_attempt_return=_handle_early_attempt_return,
        handle_timeout_or_stall=_handle_timeout_or_stall,
        handle_successful_attempt=_handle_successful_attempt,
        handle_failed_attempt=_handle_failed_attempt,
    )


__all__ = [
    "rovodev_batch_command",
    "run_rovodev_batch",
]
