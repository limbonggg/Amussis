"""Worker-count resolution for parallel-safe detector waves.

Under the GIL, CPU-bound detector phases in threads measured slower and used
more memory than running them sequentially, so the default is one worker
unless the interpreter is free-threaded; ``AMUSSIS_SCAN_WORKERS`` always wins.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.engine.scan as scan_mod
from amussis.languages._framework.base.types import DetectorPhase

_ENV = "AMUSSIS_SCAN_WORKERS"


def test_gil_enabled_defaults_to_one_worker(monkeypatch) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    monkeypatch.setattr(scan_mod, "_gil_enabled", lambda: True)

    assert scan_mod._resolve_scan_workers() == 1


@pytest.mark.parametrize(("cpu_count", "expected"), [(32, 4), (2, 2), (None, 1)])
def test_free_threaded_defaults_to_bounded_cpu_count(
    monkeypatch, cpu_count: int | None, expected: int
) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    monkeypatch.setattr(scan_mod, "_gil_enabled", lambda: False)
    monkeypatch.setattr(os, "cpu_count", lambda: cpu_count)

    assert scan_mod._resolve_scan_workers() == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1", 1), ("3", 3), ("0", 1), ("-2", 1), (" 4 ", 4)],
)
def test_env_override_wins_over_the_gil_default(
    monkeypatch, raw: str, expected: int
) -> None:
    monkeypatch.setenv(_ENV, raw)
    monkeypatch.setattr(scan_mod, "_gil_enabled", lambda: True)

    assert scan_mod._resolve_scan_workers() == expected


@pytest.mark.parametrize("raw", ["", "many", "2.5"])
def test_invalid_env_value_falls_back_to_the_gil_default(
    monkeypatch, raw: str
) -> None:
    monkeypatch.setenv(_ENV, raw)
    monkeypatch.setattr(scan_mod, "_gil_enabled", lambda: True)

    assert scan_mod._resolve_scan_workers() == 1


def test_gil_probe_defaults_to_enabled_without_the_interpreter_hook(
    monkeypatch,
) -> None:
    """Python < 3.13 has no ``sys._is_gil_enabled``; those builds hold the GIL."""
    monkeypatch.delattr(sys, "_is_gil_enabled", raising=False)

    assert scan_mod._gil_enabled() is True


def test_gil_probe_reads_the_interpreter_hook(monkeypatch) -> None:
    monkeypatch.setattr(sys, "_is_gil_enabled", lambda: False, raising=False)

    assert scan_mod._gil_enabled() is False


def test_run_phases_stays_sequential_by_default_under_the_gil(
    monkeypatch,
) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    monkeypatch.setattr(scan_mod, "_gil_enabled", lambda: True)
    calls: list[tuple[str, int]] = []

    def fake_execute(path, lang, phase):
        calls.append((phase.label, threading.get_ident()))
        return [], {}, None

    monkeypatch.setattr(scan_mod, "_execute_phase_isolated", fake_execute)
    phases = [
        DetectorPhase("first", lambda _path, _lang: ([], {}), parallel_safe=True),
        DetectorPhase("second", lambda _path, _lang: ([], {}), parallel_safe=True),
    ]

    issues, potentials = scan_mod._run_phases(Path("."), SimpleNamespace(), phases)

    assert issues == []
    assert potentials == {}
    assert [label for label, _ in calls] == ["first", "second"]
    assert {thread_id for _, thread_id in calls} == {threading.get_ident()}
