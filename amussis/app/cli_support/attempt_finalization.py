"""Finalize command-attempt recording around the pipe guard's exit decision."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from amussis.base.exception_sets import EXIT_FAILURE
from amussis.base.output.pipe_guard import run_with_pipe_guard


def run_with_attempt_finalization(
    command: Callable[[], tuple[argparse.Namespace, Path | None] | None],
    record_attempt: Callable[..., None],
) -> None:
    """Run *command* under the pipe guard and record its final outcome.

    The guard can turn an otherwise successful command into exit 141 while
    flushing stderr or stdout after the command returns, so the success
    attempt is appended only once the guard's final exit decision is known.
    """
    pending: tuple[argparse.Namespace, Path | None] | None = None

    def _run() -> None:
        nonlocal pending
        pending = command()

    exit_code = 0
    try:
        run_with_pipe_guard(_run)
    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else EXIT_FAILURE
        raise
    except BaseException:
        exit_code = EXIT_FAILURE
        raise
    finally:
        if pending is not None:
            args, state_dir = pending
            record_attempt(args, exit_code=exit_code, state_dir=state_dir)
