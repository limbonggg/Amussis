"""Output text and stream-extraction helpers for review batch runners."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

def _output_file_status_text(output_file: Path) -> str:
    """Describe output file state for live log snapshots."""
    if not output_file.exists():
        return f"{output_file} (missing)"
    try:
        stat = output_file.stat()
    except OSError as exc:
        return f"{output_file} (exists; stat failed: {exc})"
    modified_at = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(
        timespec="seconds"
    )
    return f"{output_file} (exists; bytes={stat.st_size}; modified={modified_at})"


def output_file_has_json_payload(output_file: Path) -> bool:
    """Return True when the output file contains a valid JSON object."""
    if not output_file.exists():
        return False
    try:
        payload = json.loads(output_file.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict)


def _live_stdout_text(log_text: str) -> str:
    """Rebuild the stdout stream from a live log's interleaved chunks.

    The append-only live writer emits ``STDOUT (live):`` blocks separated by
    status blocks, so a payload split across ticks has status text injected
    mid-JSON.  Splitting on the marker and cutting each chunk at the next status
    line recovers the contiguous stream the payload extractor expects.
    """
    marker = "STDOUT (live):\n"
    if marker not in log_text:
        return ""
    chunks: list[str] = []
    cursor = 0
    while True:
        start = log_text.find(marker, cursor)
        if start == -1:
            break
        start += len(marker)
        next_status = log_text.find("\nSTATUS: running", start)
        next_stdout = log_text.find(marker, start)
        next_stderr = log_text.find("\n\nSTDERR (live):\n", start)
        next_note = log_text.find("\n\nRUNNER NOTE: ", start)
        ends = [
            value
            for value in (next_status, next_stdout, next_stderr, next_note)
            if value != -1
        ]
        end = min(ends) if ends else len(log_text)
        chunks.append(log_text[start:end])
        cursor = end
    return "".join(chunks)


def extract_payload_from_log(
    batch_index: int,
    raw_path: Path,
    extract_fn,
) -> dict[str, object] | None:
    """Try to recover a batch payload from the runner log file."""
    log_path = raw_path.parent.parent / "logs" / f"batch-{batch_index + 1}.log"
    if not log_path.exists():
        return None
    try:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    stdout_marker = "\nSTDOUT:\n"
    stderr_marker = "\n\nSTDERR:\n"
    stdout_start = log_text.rfind(stdout_marker)
    if stdout_start == -1 and log_text.startswith("STDOUT:\n"):
        stdout_start = 0
        stdout_offset = len("STDOUT:\n")
    elif stdout_start >= 0:
        stdout_offset = len(stdout_marker)
    else:
        stdout_offset = 0
    if stdout_start >= 0:
        start_idx = stdout_start + stdout_offset
        stdout_end = log_text.find(stderr_marker, start_idx)
        stdout_text = (
            log_text[start_idx:] if stdout_end == -1 else log_text[start_idx:stdout_end]
        )
        payload = extract_fn(stdout_text)
        if payload is not None:
            return payload
        return None

    live_stdout = _live_stdout_text(log_text)
    if live_stdout:
        live_payload = extract_fn(live_stdout)
        if live_payload is not None:
            return live_payload

    return extract_fn(log_text)




class OpencodeJsonStreamExtractor:

    """Incrementally extract assistant text from OpenCode NDJSON stdout.

    OpenCode emits newline-delimited JSON events.  Text content lives in events
    where ``event["type"] == "text"`` under ``event["part"]["text"]``.  Only
    completed assistant steps are returned; earlier planning, pre-tool text, or
    any other in-progress step content must not be mixed into the final payload,
    because downstream JSON extraction accepts the first matching review object.

    The live observer feeds one chunk at a time, so the parser state lives here
    rather than in a re-join of the whole buffer: each ``feed`` costs O(chunk).
    A line split across two chunks is buffered in ``_partial`` until its
    newline arrives.
    """

    def __init__(self) -> None:
        self._partial = ""
        self._saw_step_events = False
        self._saw_tool_calls_step = False
        self._step_in_progress = False
        self._current_step_parts: list[str] = []
        self._last_completed_step_text = ""
        self._final_step_text = ""
        self._fallback_text = ""

    def feed(self, chunk: str) -> None:
        """Consume one stdout chunk, parsing every complete line it completes."""
        if not chunk:
            return
        buffer = self._partial + chunk
        lines = buffer.split("\n")
        self._partial = lines.pop()
        for raw_line in lines:
            self._consume_line(raw_line)

    def flush(self) -> None:
        """Consume a trailing unterminated line (the stream's last chunk)."""
        if self._partial:
            self._consume_line(self._partial)
            self._partial = ""

    def _consume_line(self, raw_line: str) -> None:
        line = raw_line.strip()
        if not line:
            return
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(event, dict):
            return
        event_type = str(event.get("type", "")).strip()
        part = event.get("part")
        part_dict = part if isinstance(part, dict) else {}

        if event_type == "step_start":
            self._saw_step_events = True
            self._step_in_progress = True
            self._current_step_parts = []
            return
        if event_type == "text":
            text_value = str(part_dict.get("text", ""))
            self._fallback_text += text_value
            self._current_step_parts.append(text_value)
            return
        if event_type != "step_finish":
            return

        self._saw_step_events = True
        self._step_in_progress = False
        current_step_text = "".join(self._current_step_parts)
        reason = str(part_dict.get("reason", "")).strip()
        if reason == "tool-calls":
            self._saw_tool_calls_step = True
            self._current_step_parts = []
            return
        self._last_completed_step_text = current_step_text
        self._current_step_parts = []
        if reason == "stop":
            self._final_step_text = current_step_text

    def text(self) -> str:
        """Return the extracted assistant text for the events seen so far."""
        if self._final_step_text:
            return self._final_step_text
        if self._saw_tool_calls_step or self._step_in_progress:
            return ""
        if self._saw_step_events:
            return self._last_completed_step_text
        return self._fallback_text


def extract_text_from_opencode_json_stream(raw: str) -> str:
    """Extract assistant text from a complete OpenCode NDJSON stdout string."""
    extractor = OpencodeJsonStreamExtractor()
    extractor.feed(raw)
    extractor.feed("\n")
    return extractor.text()


class RovodevJsonObjectScanner:
    """Incrementally find the last balanced JSON object in a text stream.

    Rovo Dev narrates around its payload, so the observer feeds one chunk at a
    time.  A chunk boundary can land inside a string, an escape, or an object,
    so the scanner carries that state instead of re-scanning the accumulated
    text on every chunk: each character is consumed once per object, and only a
    completed object is parsed.
    """

    def __init__(self) -> None:
        self._pending = ""
        self._scan_from = 0
        self._object_start: int | None = None
        self._in_string = False
        self._escape = False
        self._last_object: str | None = None

    def feed(self, chunk: str) -> None:
        """Consume one stdout chunk."""
        if not chunk:
            return
        self._pending += chunk
        self._scan()

    def _scan(self) -> None:
        """Consume the buffer, emitting every object it completes.

        Object-to-object transitions loop here instead of recursing: one
        ``feed`` of N adjacent objects must cost O(text), and N is unbounded
        (a single chunk can hold thousands of objects).
        """
        text = self._pending
        while True:
            if self._object_start is not None:
                if not self._resume_object(text):
                    return
                continue
            if not self._find_object_start(text):
                return

    def _find_object_start(self, text: str) -> bool:
        """Advance to the next ``{`` outside a string; return whether one exists."""
        length = len(text)
        index = self._scan_from
        in_string = self._in_string
        escape = self._escape
        while index < length:
            char = text[index]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
                index += 1
                continue
            if char == '"':
                in_string = True
                index += 1
                continue
            if char == "{":
                self._in_string = False
                self._escape = False
                self._object_start = index
                return True
            index += 1
        self._in_string = in_string
        self._escape = escape
        self._scan_from = index
        return False

    def _resume_object(self, text: str) -> bool:
        """Match the open object at ``_object_start``.

        Returns True when the object closed (and was emitted), False when the
        text ended mid-object.
        """
        start = self._object_start
        assert start is not None
        depth = 0
        index = start
        length = len(text)
        in_string = False
        escape = False
        while index < length:
            char = text[index]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
                index += 1
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    candidate = text[start : index + 1]
                    try:
                        parsed = json.loads(candidate)
                    except (json.JSONDecodeError, ValueError):
                        parsed = None
                    if isinstance(parsed, dict):
                        self._last_object = candidate
                    self._object_start = None
                    self._scan_from = index + 1
                    self._in_string = False
                    self._escape = False
                    return True
            index += 1
        self._in_string = in_string
        self._escape = escape
        return False

    def last_object(self) -> str | None:
        """Return the last balanced object seen, if any."""
        return self._last_object
