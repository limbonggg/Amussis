"""Compiler-as-linter generics are structural-only, not fake linters.

Each fixture contains a compile error. Before the downgrade the plugin ran
a compiler command whose exit-0/no-output path read as clean; now the
plugin registers no tool phase and reports linting as missing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.languages import get_lang
from amussis.languages._framework.generic_support.capabilities import (
    capability_report,
    tool_phase_labels,
)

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
def test_compiler_as_linter_generic_is_structural_only(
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
