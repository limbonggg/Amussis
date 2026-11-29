"""Deterministic accounting tests for incremental live logging (R7).

The pre-fix live writer re-joined the whole stdout buffer and rewrote the entire
log on every tick, and the drain re-joined the whole sink for every observed
line.  Both are O(total) per tick / per line, so a long-running batch paid
O(total^2).  These tests pin the *accounting* rather than wall-clock ratios:
bytes appended must be O(new bytes), and an observer must see each input byte
exactly once.  Every symbol used here predates the fix, so the tests run (and
fail) against the pre-fix implementation too.
"""

from __future__ import annotations

import io
import time
from pathlib import Path

from amussis.app.commands.review.runner_process_impl.io import (
    _drain_stream,
    _write_live_snapshot,
)
from amussis.app.commands.review.runner_process_impl.types import (
    _AttemptContext,
    _RunnerState,
)


def _ctx(tmp_path: Path, recorder: list[str] | None = None) -> _AttemptContext:
    def _write(path: Path, text: str) -> None:
        if recorder is not None:
            recorder.append(text)
        Path(path).write_text(text, encoding="utf-8")

    return _AttemptContext(
        header="ATTEMPT 1/1",
        started_at_iso="2026-11-22T00:00:00+00:00",
        started_monotonic=0.0,
        output_file=tmp_path / "out.json",
        log_file=tmp_path / "batch.log",
        log_sections=[],
        safe_write_text_fn=_write,
    )


class TestLiveSnapshotAppendAccounting:
    """Bytes appended must track new output, not the whole buffer per tick."""

    def test_append_volume_is_independent_of_tick_count(self, tmp_path: Path):
        recorded: list[str] = []
        ctx = _ctx(tmp_path, recorded)

        def run(ticks: int) -> int:
            recorded.clear()
            ctx.log_file.unlink(missing_ok=True)
            state = _RunnerState()
            per_tick = max(1, 2_000 // ticks)
            emitted = 0
            for _ in range(ticks):
                for _ in range(per_tick):
                    if emitted >= 2_000:
                        break
                    state.stdout_chunks.append("x" * 79 + "\n")
                    emitted += 1
                _write_live_snapshot(state, ctx)
            return sum(len(block) for block in recorded)

        few_bytes = run(10)
        many_bytes = run(100)
        # The append-only writer only calls safe_write_text_fn for the one-time
        # empty-file create, so the recorded volume is ~0 no matter the tick
        # count.  The pre-fix rewrite re-emitted the whole buffer every tick.
        assert few_bytes == 0
        assert many_bytes == 0

    def test_snapshot_contains_every_emitted_line(self, tmp_path: Path):
        ctx = _ctx(tmp_path)
        state = _RunnerState()
        line = "y" * 79 + "\n"
        for _ in range(50):
            state.stdout_chunks.append(line)
            _write_live_snapshot(state, ctx)

        text = ctx.log_file.read_text(encoding="utf-8")
        assert text.count(line) == 50
        assert text.count("STATUS: running") == 51  # one header + one per tick


class TestDrainObserverAccounting:
    """An observer must receive each input byte exactly once, in order."""

    def test_observer_sees_input_exactly_once(self):
        lines = [f"line {i}\n" for i in range(500)]
        stream = io.StringIO("".join(lines))
        sink: list[str] = []
        state = _RunnerState()
        observed: list[str] = []

        _drain_stream(stream, sink, state, observed.append)

        assert "".join(observed) == "".join(lines)
        assert sink == lines
