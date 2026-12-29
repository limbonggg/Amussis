"""Direct tests for core helper modules with prior transitive-only coverage."""

from __future__ import annotations

import json
import logging

import amussis.base.output.fallbacks as fallbacks_mod
import amussis.base.search.query as query_mod


def test_write_query_injects_config_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(query_mod, "load_config", lambda: {"target_strict_score": 97})
    monkeypatch.setattr(
        query_mod,
        "config_for_query",
        lambda cfg: {"target_strict_score": cfg["target_strict_score"]},
    )
    query_path = tmp_path / "query.json"
    payload = {"command": "status"}

    result = query_mod.write_query(payload, query_file=query_path)

    saved = json.loads(query_path.read_text())
    assert saved["command"] == "status"
    assert saved["config"]["target_strict_score"] == 97
    assert result.ok is True
    assert result.status == "written"


def test_write_query_records_config_error(tmp_path, monkeypatch):
    def _raise_config_error():
        raise ValueError("invalid config")

    monkeypatch.setattr(query_mod, "load_config", _raise_config_error)
    query_path = tmp_path / "query.json"
    payload = {"command": "scan"}

    result = query_mod.write_query(payload, query_file=query_path)

    saved = json.loads(query_path.read_text())
    assert saved["command"] == "scan"
    assert "config_error" in saved
    assert "invalid config" in saved["config_error"]
    assert result.ok is True


def test_write_query_truncates_oversized_payload(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(query_mod, "QUERY_PAYLOAD_MAX_BYTES", 1200)
    monkeypatch.setattr(query_mod, "QUERY_ITEMS_SOFT_LIMIT", 5)
    monkeypatch.setattr(query_mod, "load_config", lambda: {})
    monkeypatch.setattr(query_mod, "config_for_query", lambda _cfg: {"source": "test"})

    query_path = tmp_path / "query.json"
    payload = {
        "command": "next",
        "queue": {"total": 500},
        "items": [
            {
                "id": f"security::src/f{i}.py::b101",
                "kind": "issue",
                "summary": "x" * 1200,
                "detail": {"blob": "y" * 1200},
            }
            for i in range(50)
        ],
        "narrative": {"hint": "z" * 5000},
    }

    result = query_mod.write_query(payload, query_file=query_path)

    saved = json.loads(query_path.read_text())
    stderr = capsys.readouterr().err

    assert result.ok is True
    assert "query_truncated" in saved
    assert saved["query_truncated"]["max_bytes"] == 1200
    assert saved["query_truncated"]["actual_bytes"] <= 1200
    assert "minimal" in saved["query_truncated"]["applied"]
    assert saved["config"]["source"] == "test"
    assert "payload exceeded budget" in stderr


def test_restore_files_best_effort_collects_failures():
    snapshots = {"a.txt": "A", "b.txt": "B"}
    restored: list[tuple[str, str]] = []

    def _write(path: str, content: str) -> None:
        if path == "b.txt":
            raise OSError("disk full")
        restored.append((path, content))

    failed = fallbacks_mod.restore_files_best_effort(snapshots, _write)
    assert restored == [("a.txt", "A")]
    assert failed == ["b.txt"]


def test_log_best_effort_failure_debugs(caplog):
    logger = logging.getLogger("amussis.tests.core_direct")

    with caplog.at_level(logging.DEBUG, logger=logger.name):
        fallbacks_mod.log_best_effort_failure(
            logger, "read cache", OSError("no access")
        )

    assert "Best-effort fallback failed while trying to read cache" in caplog.text


def test_log_best_effort_failure_omits_exception_message(caplog):
    """The formatted debug record names action + type, never the message.

    Exceptions raised while loading scanned files can embed scanned content
    (bytes, paths, credential-bearing strings). Neither the formatted
    record (message + traceback via exc_info) nor exc_text may reproduce
    that text: ``getMessage()`` alone excludes traceback formatting, so
    this pin formats the record and checks every rendered surface.
    """
    logger = logging.getLogger("amussis.tests.core_direct")
    marker = "postgres://u:hunter2-marker@db"

    with caplog.at_level(logging.DEBUG, logger=logger.name):
        fallbacks_mod.log_best_effort_failure(
            logger, "load state", ValueError(f"db {marker} failed")
        )

    record = next(
        rec
        for rec in caplog.records
        if rec.getMessage().startswith("Best-effort fallback failed")
    )
    assert record.getMessage() == (
        "Best-effort fallback failed while trying to load state (ValueError)"
    )
    assert record.exc_info is None
    formatted = logging.Formatter().format(record)
    assert marker not in formatted
    assert marker not in caplog.text


def test_log_best_effort_survives_handler_programming_errors(monkeypatch):
    """A logging handler raising RuntimeError must not escape best-effort paths."""
    logger = logging.getLogger("amussis.tests.core_direct")
    attempts: list[str] = []

    class _BrokenHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            attempts.append(record.getMessage())
            raise RuntimeError("handler bug")

    handler = _BrokenHandler()
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        fallbacks_mod.log_best_effort(logger, logging.DEBUG, "diagnostic")
        fallbacks_mod.log_best_effort_failure(
            logger, "load state", ValueError("bad")
        )
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
    assert any("diagnostic" in message for message in attempts)
    assert any("load state" in message for message in attempts)


def test_stderr_best_effort_swallows_stream_programming_errors(monkeypatch):
    """A stderr stream raising AttributeError must not fail diagnostics."""
    writes: list[str] = []

    class _BrokenStderr:
        def write(self, text: str) -> None:
            writes.append(text)
            raise AttributeError("no writable attribute")

        def flush(self) -> None:
            raise AttributeError("no flush")

    monkeypatch.setattr(fallbacks_mod.sys, "stderr", _BrokenStderr())
    fallbacks_mod.stderr_best_effort("diagnostic")

    import amussis.base.output.emit as emit_mod

    monkeypatch.setattr(emit_mod.sys, "stderr", _BrokenStderr())
    emit_mod._stderr_best_effort("diagnostic")
    assert "diagnostic" in "".join(writes)


def test_operator_config_in_project_survives_root_resolution_type_error(
    monkeypatch, tmp_path
):
    from amussis.base.config import operator as operator_mod

    monkeypatch.setattr(operator_mod, "_repository_root", lambda: None)

    def _bad_root():
        raise TypeError("unexpected root resolution error")

    import amussis.base.discovery.paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_project_root", _bad_root)
    assert operator_mod.operator_config_in_project(tmp_path / "config.json") is False


def test_warn_best_effort_uses_warning_style(monkeypatch, capsys):
    styles: list[str] = []
    monkeypatch.setattr(
        fallbacks_mod,
        "colorize",
        lambda text, style, **_kwargs: styles.append(style) or text,
    )

    fallbacks_mod.warn_best_effort("partial fallback path in use")

    assert styles == ["yellow"]
    assert "WARNING: partial fallback path in use" in capsys.readouterr().err
