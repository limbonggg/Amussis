"""OpenCode batch runner for review batch execution."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from amussis.app.commands.runner.batch_runner import run_payload_batch
from amussis.app.commands.runner.codex_batch import CodexBatchRunnerDeps

from .runner_process_impl.attempts import (
    handle_early_attempt_return as _handle_early_attempt_return,
    handle_failed_attempt as _handle_failed_attempt,
    handle_successful_attempt as _handle_successful_attempt,
    handle_timeout_or_stall as _handle_timeout_or_stall,
    resolve_retry_config as _resolve_retry_config,
    run_batch_attempt as _run_batch_attempt,
)
from .runner_process_impl.io import (
    OpencodeJsonStreamExtractor,
    extract_text_from_opencode_json_stream,
    _output_file_has_json_payload,
)


def _resolve_opencode_prefix() -> tuple[list[str], bool]:
    """Resolve the opencode executable, handling Windows .cmd/.bat shims.

    On Windows, npm-installed CLIs are ``.cmd`` batch scripts that cannot be
    executed directly by ``subprocess`` without ``shell=True``.  They must be
    run through ``cmd /c``.  Because cmd.exe re-parses its arguments with its
    own tokeniser (breaking prompts that contain quotes, ``<``, ``>``, or
    ``&``), prompts are sent through stdin whenever the ``cmd /c`` wrapper is
    used — the second return value is True in that case.

    ``.exe`` binaries are invoked directly so their argv survives intact.
    """
    resolved = shutil.which("opencode")
    if sys.platform == "win32":
        if resolved is not None:
            if resolved.lower().endswith((".cmd", ".bat")):
                return (["cmd", "/c", resolved], True)
            return ([resolved], False)
        return (["cmd", "/c", "opencode"], True)
    return ([resolved or "opencode"], False)


def opencode_batch_command(*, prompt: str, repo_root: Path) -> list[str]:
    """Build one ``opencode run`` command line for a batch prompt."""
    prefix, prompt_via_stdin = _resolve_opencode_prefix()
    cmd = [*prefix, "run", "--format", "json"]
    model = os.environ.get("AMUSSIS_OPENCODE_MODEL", "").strip()
    if model:
        cmd.extend(["--model", model])
    variant = os.environ.get("AMUSSIS_OPENCODE_VARIANT", "").strip()
    if variant:
        cmd.extend(["--variant", variant])
    attach_url = os.environ.get("AMUSSIS_OPENCODE_ATTACH", "").strip()
    if attach_url:
        cmd.extend(["--attach", attach_url])
    cmd.extend(["--dir", str(repo_root)])
    if not prompt_via_stdin:
        cmd.append(prompt)
    if len(cmd) >= 3 and cmd[0].lower() == "cmd" and cmd[1].lower() == "/c":
        cmd = ["cmd", "/c", subprocess.list2cmdline(cmd[2:])]
    return cmd


def opencode_prompt_via_stdin(cmd: list[str]) -> bool:
    """Return True when the built command expects the prompt on stdin.

    The prompt is only omitted from argv when the ``cmd /c`` wrapper is in
    use (see :func:`_resolve_opencode_prefix`), so wrapper presence is the
    reliable marker.
    """
    return len(cmd) >= 3 and cmd[0].lower() == "cmd" and cmd[1].lower() == "/c"


def _capture_opencode_stdout_payload(
    *, result, output_file: Path, deps: CodexBatchRunnerDeps
) -> str | None:
    """Extract and persist a recoverable OpenCode payload from NDJSON stdout."""
    extracted_text = extract_text_from_opencode_json_stream(result.stdout_text)
    return _persist_opencode_payload_text(
        extracted_text=extracted_text,
        output_file=output_file,
        deps=deps,
    )


def _extract_json_payload_text(raw_text: str) -> str | None:
    """Normalise model output into a bare JSON object string, or None.

    Models frequently wrap the requested JSON in markdown fences or prefix it
    with a sentence of prose.  Strip fences first, then fall back to the
    outermost ``{...}`` slice of the text.
    """
    normalized_text = raw_text.strip()
    if not normalized_text:
        return None
    if normalized_text.startswith("```") and normalized_text.endswith("```"):
        first_newline = normalized_text.find("\n")
        if first_newline != -1:
            normalized_text = normalized_text[first_newline + 1 : -3].strip()
    try:
        json.loads(normalized_text)
        return normalized_text
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    first_brace = normalized_text.find("{")
    last_brace = normalized_text.rfind("}")
    if first_brace == -1 or last_brace == -1 or last_brace <= first_brace:
        return None
    candidate = normalized_text[first_brace : last_brace + 1]
    try:
        json.loads(candidate)
        return candidate
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def _persist_opencode_payload_text(
    *, extracted_text: str, output_file: Path, deps: CodexBatchRunnerDeps
) -> str | None:
    """Persist OpenCode output only when it is a complete JSON object."""
    payload_text = _extract_json_payload_text(extracted_text)
    if payload_text is None:
        return None
    payload = json.loads(payload_text)
    if not isinstance(payload, dict):
        return None
    try:
        deps.safe_write_text_fn(output_file, payload_text)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return payload_text


def _build_live_opencode_stdout_observer(
    *, output_file: Path, deps: CodexBatchRunnerDeps
):
    """Persist recoverable OpenCode payloads while stdout is still streaming.

    The drain hands over one chunk at a time, so extraction state lives in an
    :class:`OpencodeJsonStreamExtractor` and a persist is attempted only when the
    accumulated text could be complete (its last non-space character is a JSON
    or fence close).  Re-extracting the whole buffer per line is what made a
    long runner quadratic in its own output.
    """
    extractor = OpencodeJsonStreamExtractor()
    last_persisted_text: str | None = None
    tail = ""

    def _observe(chunk: str) -> None:
        nonlocal last_persisted_text, tail
        if not chunk:
            extractor.flush()
            tail = ""
        else:
            extractor.feed(chunk)
            tail += chunk
            if len(tail) > 16:
                tail = tail[-16:]
        if chunk and not tail.rstrip().endswith(("}", "`")):
            return
        extracted_text = extractor.text().strip()
        if not extracted_text or extracted_text == last_persisted_text:
            return
        persisted_text = _persist_opencode_payload_text(
            extracted_text=extracted_text,
            output_file=output_file,
            deps=deps,
        )
        if persisted_text is not None:
            last_persisted_text = persisted_text

    return _observe


def _restore_opencode_recoverable_payload(
    *, recoverable_text: str | None, output_file: Path, deps: CodexBatchRunnerDeps
) -> None:
    """Restore the last known-good OpenCode payload for downstream recovery."""
    if not recoverable_text or _output_file_has_json_payload(output_file):
        return
    try:
        deps.safe_write_text_fn(output_file, recoverable_text)
    except (OSError, RuntimeError, TypeError, ValueError):
        return


def run_opencode_batch(
    *,
    prompt: str,
    repo_root: Path,
    output_file: Path,
    log_file: Path,
    deps: CodexBatchRunnerDeps,
    opencode_batch_command_fn=None,
) -> int:
    """Execute one OpenCode batch and return a stable CLI-style status code."""
    if opencode_batch_command_fn is None:
        opencode_batch_command_fn = opencode_batch_command
    cmd = opencode_batch_command_fn(
        prompt=prompt,
        repo_root=repo_root,
    )
    stdin_text = prompt if opencode_prompt_via_stdin(cmd) else None
    return run_payload_batch(
        cmd=cmd,
        output_file=output_file,
        log_file=log_file,
        deps=deps,
        stdin_text=stdin_text,
        build_stdout_observer=_build_live_opencode_stdout_observer,
        capture_stdout_payload=_capture_opencode_stdout_payload,
        restore_recoverable_payload=_restore_opencode_recoverable_payload,
        resolve_retry_config=_resolve_retry_config,
        run_batch_attempt=_run_batch_attempt,
        handle_early_attempt_return=_handle_early_attempt_return,
        handle_timeout_or_stall=_handle_timeout_or_stall,
        handle_successful_attempt=_handle_successful_attempt,
        handle_failed_attempt=_handle_failed_attempt,
    )


__all__ = [
    "opencode_batch_command",
    "opencode_prompt_via_stdin",
    "run_opencode_batch",
]
