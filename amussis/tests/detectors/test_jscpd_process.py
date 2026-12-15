"""Bounded-execution pins for ``jscpd_process`` over the shared runner."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.base.process_runner import LARGE_MAX_OUTPUT_BYTES
from amussis.engine.detectors import jscpd_adapter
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


def test_report_cap_reuses_runner_large_cap() -> None:
    """The report bound IS the shared runner cap (single source)."""
    assert jscpd_adapter._JSCPD_REPORT_MAX_BYTES == LARGE_MAX_OUTPUT_BYTES


def _run_detect_with_fake_jscpd(tmp_path, monkeypatch, make_report) -> object:
    def _fake_run(argv, **_kwargs):
        output_dir = argv[argv.index("--output") + 1]
        make_report(output_dir)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(
        jscpd_adapter, "_resolve_jscpd_command", lambda _path=None: ["jscpd"]
    )
    monkeypatch.setattr(jscpd_adapter, "_run_jscpd_command", _fake_run)
    return jscpd_adapter.detect_with_jscpd_result(tmp_path)


def test_non_file_report_is_unmeasured_not_read(tmp_path, monkeypatch, capsys):
    """A directory at the report path refuses as no-report (pre-fix:
    ``exists()`` passed it to ``open()`` and it degraded only via the
    generic unreadable-OSError path)."""

    def _make_dir(output_dir: str) -> None:
        (Path(output_dir) / "jscpd-report.json").mkdir()

    result = _run_detect_with_fake_jscpd(tmp_path, monkeypatch, _make_dir)

    assert result.entries is None
    assert "produced no report" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privilege on Windows")
def test_symlink_to_directory_report_is_unmeasured(tmp_path, monkeypatch):
    """A symlink-to-directory report path is not a regular file."""

    def _make_symlink(output_dir: str) -> None:
        target = Path(output_dir) / "elsewhere"
        target.mkdir()
        (Path(output_dir) / "jscpd-report.json").symlink_to(
            target, target_is_directory=True
        )

    result = _run_detect_with_fake_jscpd(tmp_path, monkeypatch, _make_symlink)

    assert result.entries is None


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
