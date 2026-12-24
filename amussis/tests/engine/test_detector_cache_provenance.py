"""Detector-cache loads beside persisted state carry a trust caveat.

The cache fingerprint is self-describing: it detects corruption, not
tampering. These tests pin the caveat's one-per-process info surface and
prove the logging path never changes what the loader returns.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

import amussis.engine._state.detector_cache as detector_cache_mod
from amussis.engine._state.detector_cache import (
    load_detector_cache,
    save_detector_cache,
)
from amussis.engine._state.schema import empty_state
from amussis.engine._state.sqlite_store import save_state_sqlite, state_db_path

_DETECTORS = {"dupes": {"python": {"version": 4, "fingerprint": "abc"}}}


@pytest.fixture(autouse=True)
def _reset_caveat() -> None:
    detector_cache_mod._CACHE_CAVEAT_LOGGED.clear()


def _state_document(tmp_path: Path) -> Path:
    state_path = tmp_path / "state.json"
    state_path.write_text("{}", encoding="utf-8")
    return state_path


def test_cache_beside_state_logs_the_caveat_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    state_path = _state_document(tmp_path)
    save_detector_cache(state_path, _DETECTORS)

    with caplog.at_level(logging.INFO, logger=detector_cache_mod.__name__):
        first = load_detector_cache(state_path)
        second = load_detector_cache(state_path)

    assert first == second
    assert first[0] == _DETECTORS
    messages = [r.message for r in caplog.records]
    assert len(messages) == 1
    assert caplog.records[0].levelno == logging.INFO
    assert "input, not authority" in messages[0]
    assert "corruption, not tampering" in messages[0]


def test_cache_without_a_state_document_is_silent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    state_path = tmp_path / "state.json"
    save_detector_cache(state_path, _DETECTORS)

    with caplog.at_level(logging.INFO, logger=detector_cache_mod.__name__):
        detectors, fingerprint = load_detector_cache(state_path)

    assert detectors == _DETECTORS
    assert fingerprint
    assert caplog.records == []


def test_cache_beside_db_only_state_logs_the_caveat(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    save_state_sqlite(state_db_path(state_path), empty_state())
    assert not state_path.exists()
    save_detector_cache(state_path, _DETECTORS)

    with caplog.at_level(logging.INFO, logger=detector_cache_mod.__name__):
        detectors, fingerprint = load_detector_cache(state_path)

    assert detectors == _DETECTORS
    assert fingerprint
    messages = [record.message for record in caplog.records]
    assert len(messages) == 1
    assert caplog.records[0].levelno == logging.INFO
    assert "input, not authority" in messages[0]
    assert "corruption, not tampering" in messages[0]


def test_cache_beside_stale_db_under_forced_json_backend_is_silent(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    save_state_sqlite(state_db_path(state_path), empty_state())
    assert not state_path.exists()
    save_detector_cache(state_path, _DETECTORS)
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "json")

    with caplog.at_level(logging.INFO, logger=detector_cache_mod.__name__):
        detectors, fingerprint = load_detector_cache(state_path)

    assert detectors == _DETECTORS
    assert fingerprint
    assert caplog.records == []


def test_targeted_load_beside_state_logs_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    state_path = _state_document(tmp_path)
    save_detector_cache(state_path, _DETECTORS, lang="python")

    with caplog.at_level(logging.INFO, logger=detector_cache_mod.__name__):
        loaded = load_detector_cache(state_path, lang="python")
        load_detector_cache(state_path, lang="python")

    assert loaded[0] == _DETECTORS
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.INFO


def test_caveat_does_not_change_the_fingerprint(tmp_path: Path) -> None:
    state_path = _state_document(tmp_path)
    fingerprint = save_detector_cache(state_path, _DETECTORS)

    assert load_detector_cache(state_path) == (_DETECTORS, fingerprint)
