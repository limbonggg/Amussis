"""Bounded-execution pins for ``jscpd_process`` over the shared runner."""

from __future__ import annotations

import subprocess
import sys

import pytest

from amussis.engine.detectors.jscpd_process import _run_jscpd_command


def _python(code: str) -> list[str]:
    return [sys.executable, "-P", "-c", code]


def test_success_returns_completed_process() -> None:
    result = _run_jscpd_command(_python("print('hi')"), timeout=10)
    assert result.returncode == 0
    assert result.stdout == "hi\n"


def test_nonzero_exit_raises_called_process_error_with_stderr() -> None:
    with pytest.raises(subprocess.CalledProcessError) as excinfo:
        _run_jscpd_command(
            _python("import sys; sys.stderr.write('bad'); sys.exit(2)"),
            timeout=10,
        )
    assert excinfo.value.returncode == 2
    assert excinfo.value.stderr == "bad"


def test_output_cap_truncates_but_preserves_error_detection() -> None:
    with pytest.raises(subprocess.CalledProcessError) as excinfo:
        _run_jscpd_command(
            _python("import sys; sys.stderr.write('e' * 100000); sys.exit(2)"),
            timeout=10,
            max_output_bytes=512,
        )
    assert excinfo.value.returncode == 2
    assert excinfo.value.stderr == "e" * 512


def test_timeout_raises_timeout_expired() -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        _run_jscpd_command(_python("import time; time.sleep(30)"), timeout=1)


def test_missing_executable_raises_oserror() -> None:
    with pytest.raises(OSError):
        _run_jscpd_command(["/nonexistent/jscpd-xyz"], timeout=5)


def test_child_env_scrubs_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", "secret")
    code = "import os; print(os.environ.get('AMUSSIS_REVIEW_ANCHOR_KEY'))"

    result = _run_jscpd_command(_python(code), timeout=10)
    assert result.stdout.strip() == "None"

    result = _run_jscpd_command(
        _python(code),
        timeout=10,
        env={"AMUSSIS_REVIEW_ANCHOR_KEY": "evil"},
    )
    assert result.stdout.strip() == "None"
