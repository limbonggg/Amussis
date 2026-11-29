"""EOF signalling for ``_drain_stream`` and scanner scaling for Rovo Dev.

Two defects fixed here:

1. ``_drain_stream`` never delivered its empty-chunk EOF signal, because the
   post-loop guard compared a cursor with a copy of itself.  That empty chunk
   is the *only* thing that flushes a trailing unterminated NDJSON line in the
   OpenCode live observer, so a final event without a newline was lost.
2. ``RovodevJsonObjectScanner`` recursed once per completed object, so a single
   chunk holding a few thousand adjacent objects hit ``RecursionError``.

These tests drive the real drain (fake stream, real observer) and the real
scanner; none of them re-implement the logic they pin.
"""

from __future__ import annotations

import io
import json
import threading
from pathlib import Path

from amussis.app.commands.review.runner_opencode import (
    _build_live_opencode_stdout_observer,
)
from amussis.app.commands.review.runner_process_impl.io import (
    RovodevJsonObjectScanner,
    _drain_stream,
)
from amussis.app.commands.review.runner_process_impl.types import (
    _RunnerState,
    CodexBatchRunnerDeps,
)


def _deps() -> CodexBatchRunnerDeps:
    return CodexBatchRunnerDeps(
        timeout_seconds=10,
        subprocess_run=object(),
        timeout_error=TimeoutError,
        safe_write_text_fn=lambda path, text: Path(path).write_text(
            text, encoding="utf-8"
        ),
    )


class _FailingStream(io.StringIO):
    """A pipe that yields one line and then raises, like a closed fd."""

    def __init__(self, first_line: str) -> None:
        super().__init__(first_line)
        self._served = False

    def readline(self, *args, **kwargs) -> str:  # type: ignore[override]
        if self._served:
            raise OSError("pipe closed")
        self._served = True
        return super().readline(*args, **kwargs)


class TestDrainEofSignal:
    """The drain must hand its observer exactly one empty chunk, at the end."""

    def test_eof_chunk_arrives_after_all_bytes(self):
        lines = [f"line {i}\n" for i in range(25)]
        stream = io.StringIO("".join(lines))
        sink: list[str] = []
        state = _RunnerState()
        observed: list[str] = []

        _drain_stream(stream, sink, state, observed.append)

        assert sink == lines
        assert observed[-1] == ""
        assert observed.count("") == 1
        assert "".join(observed) == "".join(lines)

    def test_eof_chunk_arrives_without_any_bytes(self):
        stream = io.StringIO("")
        sink: list[str] = []
        state = _RunnerState()
        observed: list[str] = []

        _drain_stream(stream, sink, state, observed.append)

        assert sink == []
        assert observed == [""]

    def test_eof_chunk_arrives_after_a_read_error(self):
        stream = _FailingStream("only line\n")
        sink: list[str] = []
        state = _RunnerState()
        observed: list[str] = []

        _drain_stream(stream, sink, state, observed.append)

        assert observed == ["only line\n", ""]
        assert any("stream read error" in chunk for chunk in sink)

    def test_no_observer_means_no_calls(self):
        stream = io.StringIO("data\n")
        sink: list[str] = []
        state = _RunnerState()

        _drain_stream(stream, sink, state)

        assert sink == ["data\n"]

    def test_eof_chunk_is_delivered_before_the_drain_thread_returns(self):
        """``join`` on the drain thread therefore orders the flush before capture.

        The batch runner joins the drain threads (with a timeout) and only then
        reads ``output_file``; the EOF notify lives inside ``_drain_stream``, so
        once the join succeeds every observer call — flush included — has
        already happened.
        """
        output_file_marker: list[str] = []
        stream = io.StringIO("line\n")
        sink: list[str] = []
        state = _RunnerState()

        drain = threading.Thread(
            target=_drain_stream, args=(stream, sink, state, output_file_marker.append)
        )
        drain.start()
        drain.join(timeout=5)

        assert not drain.is_alive()
        assert output_file_marker[-1] == ""
        assert output_file_marker.count("") == 1


class TestOpencodeLivePathTrailingLine:
    """A final NDJSON line without a newline is recovered on the live path."""

    def test_unterminated_final_event_is_persisted_by_drain(self, tmp_path: Path):
        output_file = tmp_path / "out.json"
        observe = _build_live_opencode_stdout_observer(
            output_file=output_file, deps=_deps()
        )
        # One text event, no trailing newline: ``feed`` alone only buffers it
        # in ``_partial``; the payload exists only if the drain flushes at EOF.
        stream = io.StringIO(
            json.dumps({"type": "text", "part": {"type": "text", "text": '{"a": 1}'}})
        )
        sink: list[str] = []
        state = _RunnerState()

        _drain_stream(stream, sink, state, observe)

        assert json.loads(output_file.read_text(encoding="utf-8")) == {"a": 1}

    def test_terminated_stream_still_persists(self, tmp_path: Path):
        """The newline-terminated path (one line per chunk) is unchanged."""
        output_file = tmp_path / "out.json"
        observe = _build_live_opencode_stdout_observer(
            output_file=output_file, deps=_deps()
        )
        stream = io.StringIO(
            json.dumps({"type": "text", "part": {"type": "text", "text": '{"a": 2}'}})
            + "\n"
        )
        sink: list[str] = []
        state = _RunnerState()

        _drain_stream(stream, sink, state, observe)

        assert json.loads(output_file.read_text(encoding="utf-8")) == {"a": 2}


class TestRovodevScannerScale:
    """Adjacent objects are consumed iteratively, not by recursion."""

    def test_2000_adjacent_objects_in_one_feed(self):
        text = "".join(f'{{"a":{index}}}' for index in range(2000))
        scanner = RovodevJsonObjectScanner()

        scanner.feed(text)

        assert scanner.last_object() == '{"a":1999}'

    def test_2000_objects_split_at_arbitrary_boundaries(self):
        objects = [f'{{"a":{index}}}' for index in range(2000)]
        text = "".join(objects)
        scanner = RovodevJsonObjectScanner()

        for index in range(0, len(text), 3):
            scanner.feed(text[index : index + 3])

        assert scanner.last_object() == objects[-1]

    def test_one_object_per_chunk_with_narration(self):
        scanner = RovodevJsonObjectScanner()
        for index in range(1000):
            scanner.feed(f'narrating step {index} ')
            scanner.feed(f'{{"step": {index}}}')

        assert scanner.last_object() == '{"step": 999}'

    def test_nested_and_string_braces_still_balanced(self):
        scanner = RovodevJsonObjectScanner()
        scanner.feed('{"a": {"b": "}"}, "c": [1, {"d": 2}]} trailing {"e": 3}')

        assert json.loads(scanner.last_object()) == {"e": 3}
