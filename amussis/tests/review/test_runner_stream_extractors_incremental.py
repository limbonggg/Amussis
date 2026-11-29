"""Incremental stream-extraction tests for the live observers (R7).

These exercise the new stateful extractors and the EOF flush; they are kept out
of ``test_runner_internals.py`` so that module stays importable against the
pre-fix source, where ``OpencodeJsonStreamExtractor`` does not exist.
"""

from __future__ import annotations

import json
from pathlib import Path

from amussis.app.commands.review.runner_opencode import (
    _build_live_opencode_stdout_observer,
)
from amussis.app.commands.review.runner_process_impl.io import (
    OpencodeJsonStreamExtractor,
    RovodevJsonObjectScanner,
    extract_text_from_opencode_json_stream,
)
from amussis.app.commands.review.runner_process_impl.types import (
    CodexBatchRunnerDeps,
)

_STREAM = (
    '{"type":"step_start","part":{"type":"step-start"}}\n'
    + json.dumps({"type": "text", "part": {"type": "text", "text": '{"a": 1}'}})
    + "\n"
    + '{"type":"step_finish","part":{"type":"step-finish","reason":"stop"}}\n'
)


def _deps(tmp_path: Path) -> CodexBatchRunnerDeps:
    return CodexBatchRunnerDeps(
        timeout_seconds=10,
        subprocess_run=object(),
        timeout_error=TimeoutError,
        safe_write_text_fn=lambda path, text: Path(path).write_text(
            text, encoding="utf-8"
        ),
    )


class TestOpencodeExtractorIncremental:
    """OpencodeJsonStreamExtractor: chunked feeding matches the whole-stream API."""

    def test_chunked_feed_matches_whole_stream(self):
        extractor = OpencodeJsonStreamExtractor()
        for index in range(0, len(_STREAM), 7):
            extractor.feed(_STREAM[index : index + 7])
        extractor.feed("\n")
        assert extractor.text() == extract_text_from_opencode_json_stream(_STREAM)

    def test_partial_line_is_buffered(self):
        first, second = _STREAM.split("\n", 1)
        extractor = OpencodeJsonStreamExtractor()
        extractor.feed(first)
        assert extractor.text() == ""
        extractor.feed("\n" + second)
        assert extractor.text() == '{"a": 1}'

    def test_flush_consumes_trailing_unterminated_line(self):
        extractor = OpencodeJsonStreamExtractor()
        extractor.feed('{"type":"text","part":{"type":"text","text":"hi"}}')
        assert extractor.text() == ""
        extractor.flush()
        assert extractor.text() == "hi"

    def test_observer_persists_payload_from_chunks(self, tmp_path: Path):
        output_file = tmp_path / "out.json"
        observe = _build_live_opencode_stdout_observer(
            output_file=output_file, deps=_deps(tmp_path)
        )
        for index in range(0, len(_STREAM), 5):
            observe(_STREAM[index : index + 5])

        assert json.loads(output_file.read_text(encoding="utf-8")) == {"a": 1}

    def test_observer_flushes_payload_without_trailing_newline(self, tmp_path: Path):
        """A runner that dies after a final unterminated line still salvages."""
        output_file = tmp_path / "out.json"
        observe = _build_live_opencode_stdout_observer(
            output_file=output_file, deps=_deps(tmp_path)
        )
        # No trailing newline on the final step_finish line.
        stream = _STREAM.rstrip("\n")
        observe(stream)
        observe("")  # drain EOF flush

        assert json.loads(output_file.read_text(encoding="utf-8")) == {"a": 1}


class TestRovodevScannerIncremental:
    """RovodevJsonObjectScanner: chunked feeding matches the whole-text scan."""

    CASES = [
        'narration {"a": 1} more {"b": 2} tail',
        'prefix {"a": {"b": [1, 2]}} suffix',
        'no object here',
        'bad {"a": } then good {"c": 3}',
        'string with braces {"a": "}"} done',
        '{"first": 1}{"second": 2}',
    ]

    def test_chunked_feed_matches_whole_text(self):
        from amussis.app.commands.review.runner_rovodev import _extract_json_object

        for text in self.CASES:
            scanner = RovodevJsonObjectScanner()
            for index in range(0, len(text), 3):
                scanner.feed(text[index : index + 3])
            assert scanner.last_object() == _extract_json_object(text), text

    def test_open_object_is_not_emitted_early(self):
        scanner = RovodevJsonObjectScanner()
        scanner.feed('{"a": ')
        assert scanner.last_object() is None
        scanner.feed('{"b": 1}}')
        assert json.loads(scanner.last_object()) == {"a": {"b": 1}}

    def test_observer_persists_when_object_closes(self, tmp_path: Path):
        from amussis.app.commands.review.runner_rovodev import (
            _build_live_rovodev_stdout_observer,
        )

        output_file = tmp_path / "out.json"
        observe = _build_live_rovodev_stdout_observer(
            output_file=output_file, deps=_deps(tmp_path)
        )
        observe('working on it\n{"assessments": {"x": 1}, "issues": []}')
        assert output_file.exists()
        assert json.loads(output_file.read_text(encoding="utf-8")) == {
            "assessments": {"x": 1},
            "issues": [],
        }
