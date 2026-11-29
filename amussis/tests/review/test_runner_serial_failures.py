"""Serial/parallel parity for review batch failure accounting.

Regression cover for R4: the serial runner used to add a genuinely failed batch
to ``failures`` and then erase it when the progress callback for the same batch
raised. A progress-callback fault is a reporting fault, not a task outcome, so it
must never remove a failure the task itself produced -- and both runners must
report the same failure set for the same task outcomes.
"""

from __future__ import annotations

import pytest

from amussis.app.commands.review.runner_parallel import (
    BatchExecutionOptions,
    execute_batches,
)
from amussis.app.commands.review.runner_parallel.execution import _execute_serial

class _CallbackFault(RuntimeError):
    """Raised by a deliberately broken progress callback."""

def _raising_callback(*, on_events: set[str]):
    """Progress callback that raises for the named event kinds."""

    def progress(event) -> None:
        if event.event in on_events:
            raise _CallbackFault(f"{event.event} reporting broke for batch {event.batch_index}")

    return progress

def _tasks(outcomes: dict[int, object]) -> dict[int, object]:
    """Build zero-arg task callables: an int is an exit code, an exception raises."""

    def _task(outcome):
        def run() -> int:
            if isinstance(outcome, BaseException):
                raise outcome
            return int(outcome)  # type: ignore[arg-type]

        return run

    return {idx: _task(outcome) for idx, outcome in outcomes.items()}

def _run_serial(*, tasks, progress_fn, logged: list[tuple[int, str]]) -> list[int]:
    return _execute_serial(
        tasks=tasks,
        indexes=sorted(tasks),
        progress_fn=progress_fn,
        error_log_fn=lambda idx, exc: logged.append((idx, str(exc))),
        clock_fn=lambda: 0.0,
        contract_cache={},
    )

def _run_parallel(*, tasks, progress_fn, logged: list[tuple[int, str]]) -> list[int]:
    return execute_batches(
        tasks=tasks,
        options=BatchExecutionOptions(
            run_parallel=True,
            max_parallel_workers=2,
            heartbeat_seconds=None,
        ),
        progress_fn=progress_fn,
        error_log_fn=lambda idx, exc: logged.append((idx, str(exc))),
    )

class TestSerialKeepsGenuineFailures:
    """A progress-callback fault must not erase a real task failure."""

    def test_done_callback_raise_keeps_task_failure(self):
        logged: list[tuple[int, str]] = []

        failures = _run_serial(
            tasks=_tasks({0: 1}),
            progress_fn=_raising_callback(on_events={"done"}),
            logged=logged,
        )

        assert failures == [0]
        # The callback fault is still reported, it just is not the only signal.
        assert [idx for idx, _msg in logged] == [0]
        assert "reporting broke" in logged[0][1]

    def test_start_callback_raise_keeps_task_failure(self):
        logged: list[tuple[int, str]] = []

        failures = _run_serial(
            tasks=_tasks({0: 2, 1: 0}),
            progress_fn=_raising_callback(on_events={"start"}),
            logged=logged,
        )

        assert failures == [0]

    def test_done_callback_raise_keeps_task_exception_failure(self):
        logged: list[tuple[int, str]] = []

        failures = _run_serial(
            tasks=_tasks({0: RuntimeError("task blew up")}),
            progress_fn=_raising_callback(on_events={"done"}),
            logged=logged,
        )

        assert failures == [0]
        assert any("task blew up" in msg for _idx, msg in logged)

    def test_callback_fault_alone_is_not_a_task_failure(self):
        """Guard against over-correction: reporting faults stay diagnostics."""
        logged: list[tuple[int, str]] = []

        failures = _run_serial(
            tasks=_tasks({0: 0, 1: 0}),
            progress_fn=_raising_callback(on_events={"start", "done"}),
            logged=logged,
        )

        assert failures == []
        assert logged

SCENARIOS = [
    pytest.param({0: 0, 1: 0}, set(), [], id="all-success"),
    pytest.param({0: 0, 1: 3}, set(), [1], id="nonzero-exit"),
    pytest.param({0: RuntimeError("task blew up")}, set(), [0], id="task-exception"),
    pytest.param({0: 0, 1: 0}, {"start"}, [], id="start-fault-only"),
    pytest.param({0: 0, 1: 0}, {"done"}, [], id="done-fault-only"),
    pytest.param({0: 0, 1: 0}, {"start", "done"}, [], id="start-and-done-fault-only"),
    pytest.param({0: 0, 1: 3}, {"done"}, [1], id="nonzero-exit-plus-done-fault"),
    pytest.param({0: 2, 1: 0}, {"start"}, [0], id="nonzero-exit-plus-start-fault"),
    pytest.param(
        {0: RuntimeError("task blew up"), 1: 0},
        {"done"},
        [0],
        id="task-exception-plus-done-fault",
    ),
    pytest.param({0: 0, 1: 1, 2: 0}, {"start", "done"}, [1], id="mixed-batch"),
]

@pytest.mark.parametrize(("outcomes", "fault_events", "expected"), SCENARIOS)
def test_serial_and_parallel_report_identical_failures(outcomes, fault_events, expected):
    tasks = _tasks(outcomes)
    serial_log: list[tuple[int, str]] = []
    parallel_log: list[tuple[int, str]] = []

    serial_failures = _run_serial(
        tasks=tasks,
        progress_fn=_raising_callback(on_events=fault_events),
        logged=serial_log,
    )
    parallel_failures = _run_parallel(
        tasks=tasks,
        progress_fn=_raising_callback(on_events=fault_events),
        logged=parallel_log,
    )

    assert serial_failures == expected
    assert parallel_failures == expected
    assert serial_failures == parallel_failures
