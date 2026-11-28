"""Tests for the commit-message internal-reference gate.

The gate keeps internal process terms (wave numbers, harness-internal URIs)
out of the published history. Regression source: `dfa5ad3` ("docs: note
wave 77 CLI machine-output fixes") and `b9a0cf1` ("docs: record wave 78
trust-boundary fixes"), whose CHANGELOG content was user-facing but whose
messages leaked internal development terms.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / ".github" / "scripts"
SCRIPT = SCRIPTS / "check_commit_msg.py"


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("ci_check_commit_msg", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_check_commit_msg"] = module
    spec.loader.exec_module(module)
    return module


def test_rejects_wave_numbers(gate) -> None:
    findings = gate.check_message("docs: note wave 77 CLI machine-output fixes\n")
    assert [(f.line, f.matched, f.rule) for f in findings] == [
        (1, "wave 77", "wave-reference")
    ]


def test_rejects_wave_shorthand_and_internal_uri(gate) -> None:
    findings = gate.check_message(
        "docs: record wave 78 trust-boundary fixes\n"
        "\n"
        "Refs: local://mission-wave-78.md\n"
    )
    assert [(f.line, f.matched, f.rule) for f in findings] == [
        (1, "wave 78", "wave-reference"),
        (3, "wave-78", "wave-reference"),
        (3, "local://mission-wave-78.md", "internal-uri"),
    ]


@pytest.mark.parametrize(
    "message",
    [
        "fix: make CLI JSON refusals and unused paths portable\n",
        "fix: emit pre-dispatch JSON refusals for next and status\n",
        # Ordinary prose must not trip the gate.
        "fix: ride the wave of refactors across the CLI\n",
        "docs: microwave the stale changelog entries\n",
        "fix: handle W3C datetime output\n",
        # Git strips comment lines before storing; the gate must ignore them.
        "# On branch: wave-78-cleanup\nfix: contain persisted issue code previews\n",
    ],
)
def test_accepts_user_facing_messages(gate, message: str) -> None:
    assert gate.check_message(message) == []


def test_cli_exit_codes(tmp_path: Path) -> None:
    clean = tmp_path / "clean-msg"
    clean.write_text("fix: parse pyflakes diagnostic locations correctly\n")
    assert (
        subprocess.run(
            [sys.executable, str(SCRIPT), str(clean)],
            capture_output=True,
            check=False,
            text=True,
        ).returncode
        == 0
    )
    dirty = tmp_path / "dirty-msg"
    dirty.write_text("docs: note wave 77 CLI machine-output fixes\n")
    dirty_run = subprocess.run(
        [sys.executable, str(SCRIPT), str(dirty)],
        capture_output=True,
        check=False,
        text=True,
    )
    assert dirty_run.returncode == 1
    assert "wave 77" in dirty_run.stderr
    assert (
        subprocess.run(
            [sys.executable, str(SCRIPT), str(tmp_path / "missing")],
            capture_output=True,
            check=False,
            text=True,
        ).returncode
        == 2
    )
