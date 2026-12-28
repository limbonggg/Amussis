"""Shared fake-jscpd subprocess plumbing for tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from amussis.engine.detectors import jscpd_adapter


def write_jscpd_report(
    cmd: list[str],
    report: object,
) -> subprocess.CompletedProcess[str]:
    """Write *report* into the command's ``--output`` directory."""
    output = Path(cmd[cmd.index("--output") + 1])
    (output / "jscpd-report.json").write_text(json.dumps(report), encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, "", "")


def install_fake_jscpd(monkeypatch: Any, run: Any) -> None:
    """Route the jscpd adapter's subprocess seam through *run*."""
    monkeypatch.setattr(
        jscpd_adapter, "_resolve_jscpd_command", lambda *_a, **_k: ["jscpd"]
    )
    monkeypatch.setattr(jscpd_adapter, "_run_jscpd_command", run)


__all__ = ["install_fake_jscpd", "write_jscpd_report"]
