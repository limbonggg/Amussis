"""Compiler-as-linter generics are structural-only, not fake linters.

Each fixture contains a compile error. Before the downgrade the plugin ran
a compiler command whose exit-0/no-output path read as clean; now the
plugin registers no tool phase, reports linting as missing, and a real
scan of the fixture never emits the old detector.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.engine._state.schema import empty_state
from amussis.languages import get_lang
from amussis.languages._framework.generic_support.capabilities import (
    capability_report,
    tool_phase_labels,
)
from amussis.state import MergeScanOptions, merge_scan
from amussis.tests._hermetic_state import child_sandbox_env
from amussis.tests.state.test_state import _make_raw_issue

COMPILER_GENERICS = [
    ("scala", ".scala", "object Broken { def x: Int = \"no\" }\n", "scalac_warning"),
    ("zig", ".zig", "pub fn broken() i32 { return \"no\"; }\n", "zig_error"),
    ("nim", ".nim", "proc broken(): int = \"no\"\n", "nim_error"),
    ("ocaml", ".ml", "let broken : int = \"no\"\n", "ocaml_error"),
    ("fsharp", ".fs", "let broken : int = \"no\"\n", "fsharp_error"),
]


@pytest.mark.parametrize(
    ("lang_name", "extension", "source", "old_detector"),
    COMPILER_GENERICS,
)
def test_compiler_as_linter_generic_does_not_report_clean_on_compile_error(
    tmp_path: Path,
    lang_name: str,
    extension: str,
    source: str,
    old_detector: str,
) -> None:
    (tmp_path / f"broken{extension}").write_text(source, encoding="utf-8")
    cfg = get_lang(lang_name)

    assert old_detector not in cfg.detect_commands
    assert cfg.detect_commands == {}
    assert tool_phase_labels(cfg) == ()
    report = capability_report(cfg)
    assert report is not None
    _present, missing = report
    assert "linting" in missing

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "amussis",
            "scan",
            "--path",
            str(tmp_path),
            "--lang",
            lang_name,
            "--profile",
            "ci",
            "--no-badge",
        ],
        cwd=tmp_path,
        env={**os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    state = json.loads(
        (tmp_path / ".amussis" / "state.json").read_text(encoding="utf-8")
    )
    assert not any(
        issue_id.startswith(f"{old_detector}::") for issue_id in state["work_items"]
    ), f"{old_detector} fired on a compile-error fixture"
    assert old_detector not in state["scan_metadata"][lang_name]["declared_detectors"]


@pytest.mark.parametrize(
    ("lang_name", "extension", "source", "old_detector"),
    COMPILER_GENERICS,
)
def test_deleted_compiler_detector_open_record_auto_resolves(
    lang_name: str,
    extension: str,
    source: str,
    old_detector: str,
) -> None:
    state = empty_state()
    issue = _make_raw_issue(
        f"{old_detector}::src/broken{extension}::x",
        detector=old_detector,
        file=f"src/broken{extension}",
        lang=lang_name,
    )
    state["work_items"][issue["id"]] = issue

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(lang=lang_name, potentials={}, include_slow=True),
    )

    record = state["work_items"][issue["id"]]
    assert diff["auto_resolved"] == 1
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "scan_absent"
    assert "no longer registered" in record["note"]
