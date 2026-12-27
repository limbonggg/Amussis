"""Pre-spawn validation and guard steps for the bounded runner.

Kept separate from :mod:`amussis.base.process_runner` for module-size
headroom; spawn and process-tree termination stay in the runner.
"""

from __future__ import annotations

from amussis.base.process_cancel import (
    ProcessCancelToken,
    current_process_cancel_token,
)
from amussis.base.process_runner_steps import (
    _normalize_input,
    _validate_run_limits,
)

__all__ = ["_prepare_run_bounded"]


def _prepare_run_bounded(
    cmd: list[str] | tuple[str, ...] | str,
    shell: bool,
    timeout: float | None,
    max_output_bytes: int,
    max_input_bytes: int,
    input: str | bytes | None,
    encoding: str,
    errors: str,
) -> tuple[bytes | None, ProcessCancelToken | None, list[str] | str]:
    """Validate limits/input, reject shell, honor cancellation, snapshot argv."""
    _validate_run_limits(max_output_bytes, max_input_bytes, timeout)
    input_bytes = _normalize_input(input, max_input_bytes, encoding, errors)
    if shell:
        raise ValueError("run_bounded does not support shell=True")
    cancel_token = current_process_cancel_token()
    if cancel_token is not None:
        cancel_token.raise_if_cancelled()
    result_args: list[str] | str = cmd if isinstance(cmd, str) else list(cmd)
    return input_bytes, cancel_token, result_args
