"""A failed flag clear must be reported and must leave the flag set.

``_clear_needs_rescan_flag`` restores ``needs_rescan`` in memory when the
config write fails, but the ``OSError`` was swallowed with ``_ = exc``: the
user saw a successful scan and no disclosure that the stale-scores warning
would keep firing. The warning is diagnostic output; the flag stays set.
"""

from __future__ import annotations

import errno

import pytest

import amussis.app.commands.scan.workflow_reporting as workflow_reporting
from amussis.app.commands.scan.workflow_reporting import _clear_needs_rescan_flag


def test_config_write_failure_warns_and_keeps_the_flag(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _fail(_config: dict[str, object]) -> None:
        raise OSError(errno.EIO, "synthetic config write failure")

    monkeypatch.setattr(workflow_reporting, "_save_config", _fail)
    config: dict[str, object] = {"needs_rescan": True}

    _clear_needs_rescan_flag(config)

    assert config["needs_rescan"] is True
    captured = capsys.readouterr()
    assert "needs_rescan" in captured.err
    assert "synthetic config write failure" in captured.err


def test_successful_clear_writes_the_flag_and_stays_quiet(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    saved: list[dict[str, object]] = []

    def _save(config: dict[str, object]) -> None:
        saved.append(dict(config))

    monkeypatch.setattr(workflow_reporting, "_save_config", _save)
    config: dict[str, object] = {"needs_rescan": True}

    _clear_needs_rescan_flag(config)

    assert config["needs_rescan"] is False
    assert saved == [{"needs_rescan": False}]
    assert capsys.readouterr().err == ""
