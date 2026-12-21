"""Tests for C# project-file discovery and XML parsing helpers.

The defusedxml fallback only exists on hosts without the optional
``csharp-xml`` extra, so it is exercised in a clean subprocess where the
import is blocked at ``builtins.__import__`` -- an in-process reload would
mutate the already-imported module every other test shares.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]

_PROBE = r'''
import builtins
import json
import logging

_real_import = builtins.__import__


class _GuardedImport:
    def __call__(self, name, globals=None, locals=None, fromlist=(), level=0):
        if name == "defusedxml" or name.startswith("defusedxml."):
            raise ModuleNotFoundError(f"No module named {name!r}", name="defusedxml")
        return _real_import(name, globals, locals, fromlist, level)


builtins.__import__ = _GuardedImport()

records = []


class _Capture(logging.Handler):
    def emit(self, record):
        records.append([record.levelname, record.getMessage()])


logger = logging.getLogger(
    "amussis.languages.csharp.detectors.deps_support_projects"
)
logger.addHandler(_Capture())
logger.setLevel(logging.WARNING)

import amussis.languages.csharp.detectors.deps_support_projects  # noqa: E402,F401

print("RECORDS:", json.dumps(records))
'''


def test_stdlib_xml_fallback_logs_warning(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=tmp_path,
        # The child is rooted in tmp_path; PYTHONPATH only makes the
        # checkout importable without rooting the process there.
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert "RECORDS:" in result.stdout
    records = json.loads(result.stdout.split("RECORDS:", 1)[1].strip())
    warnings = [message for level, message in records if level == "WARNING"]
    assert any("defusedxml" in message for message in warnings)
