"""Tests for Rust cargo diagnostic parsing helpers."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    cmd_exe_path,
    shim_command_line,
)
from amussis.languages.rust.tests._runner_argv import argv_text
from amussis.languages.rust.tools import (
    CLIPPY_WARNING_CMD,
    build_rustdoc_warning_cmd,
    parse_cargo_errors,
    parse_clippy_messages,
    parse_rustdoc_messages,
    run_rustdoc_result,
)


def test_parse_clippy_messages_ignores_non_json_noise():
    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "unused variable: `name`",
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 7,
                }
            ],
        },
    }
    output = "\n".join(
        [
            "Compiling demo v0.1.0",
            "[]",
            json.dumps(message),
        ]
    )

    # §2 strict partition: a codeless rustc warning has no clippy
    # namespace, so the clippy parser drops it (rustc parser keeps it).
    assert parse_clippy_messages(output, Path(".")) == []


def test_parse_clippy_messages_skips_inline_cfg_test_module_diagnostics(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
pub fn runtime_value() -> usize {
    1
}

#[cfg(test)]
mod tests {
    #[test]
    fn inline_test_uses_unwrap() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 9,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_keeps_non_test_diagnostics_in_same_file(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
pub fn runtime_value() -> usize {
    Some(1usize).unwrap()
}

#[cfg(test)]
mod tests {
    #[test]
    fn inline_test_uses_unwrap() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 2,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == [
        {
            "file": "src/lib.rs",
            "line": 2,
            "message": "[clippy::unwrap_used] used `unwrap()` on an `Option` value",
            "detail": {
                "line": 2,
                "code": "clippy::unwrap_used",
                "kind": "unwrap_used",
            },
            "id": "clippy::unwrap_used@2:176e3c8b",
        }
    ]


def test_parse_clippy_messages_keeps_cfg_not_test_inline_module(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(not(test))]
mod production_only {
    pub fn value() -> usize {
        Some(1usize).unwrap()
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 4,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == [
        {
            "file": "src/lib.rs",
            "line": 4,
            "message": "[clippy::unwrap_used] used `unwrap()` on an `Option` value",
            "detail": {
                "line": 4,
                "code": "clippy::unwrap_used",
                "kind": "unwrap_used",
            },
            "id": "clippy::unwrap_used@4:176e3c8b",
        }
    ]


def test_parse_clippy_messages_skips_cfg_all_test_inline_module(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(all(test, feature = "unstable"))]
mod tests {
    pub fn helper() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 4,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_keeps_cfg_any_test_or_other_inline_module(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(any(test, feature = "bench"))]
mod maybe_test {
    pub fn helper() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 4,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == [
        {
            "file": "src/lib.rs",
            "line": 4,
            "message": "[clippy::unwrap_used] used `unwrap()` on an `Option` value",
            "detail": {
                "line": 4,
                "code": "clippy::unwrap_used",
                "kind": "unwrap_used",
            },
            "id": "clippy::unwrap_used@4:176e3c8b",
        }
    ]


def test_parse_clippy_messages_skips_inline_cfg_test_with_comment_between_attr_and_mod(
    tmp_path,
):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(test)]
// inline tests live below
mod tests {
    pub fn helper() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 5,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_ignores_commented_out_cfg_test_marker(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
// #[cfg(test)]
mod production {
    pub fn helper() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 4,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == [
        {
            "file": "src/lib.rs",
            "line": 4,
            "message": "[clippy::unwrap_used] used `unwrap()` on an `Option` value",
            "detail": {
                "line": 4,
                "code": "clippy::unwrap_used",
                "kind": "unwrap_used",
            },
            "id": "clippy::unwrap_used@4:176e3c8b",
        }
    ]


def test_parse_clippy_messages_skips_full_inline_module_when_strings_contain_closing_braces(
    tmp_path,
):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(test)]
mod tests {
    pub fn first() {
        println!("brace in string: }");
    }

    pub fn second() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 8,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_skips_inline_module_when_test_contains_url_string(
    tmp_path,
):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(test)]
mod tests {
    pub fn first() {
        let _url = "http://example.com";
    }

    pub fn second() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 8,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_skips_inline_module_when_test_contains_lifetime(
    tmp_path,
):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(test)]
mod tests {
    pub fn with_lifetime(input: &'static str) -> &'static str {
        let _ = Some(input).unwrap();
        input
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 4,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_skips_inline_module_with_raw_identifier_name(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(test)]
mod r#tests {
    pub fn helper() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 4,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_skips_inline_module_with_doc_attr_containing_bracket(
    tmp_path,
):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(test)]
#[doc = "]"]
mod tests {
    pub fn helper() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 5,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_clippy_messages_skips_inline_module_when_block_comment_contains_double_slash(
    tmp_path,
):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
#[cfg(test)]
/* this comment includes // text that should not terminate scanning */
mod tests {
    pub fn helper() {
        let _ = Some(1usize).unwrap();
    }
}
""".strip()
        + "\n"
    )

    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "used `unwrap()` on an `Option` value",
            "code": {"code": "clippy::unwrap_used"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 5,
                }
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == []


def test_parse_cargo_errors_prefers_primary_span_and_includes_error_code():
    message = {
        "reason": "compiler-message",
        "message": {
            "level": "error",
            "message": "cannot find value `answer` in this scope",
            "code": {"code": "E0425"},
            "spans": [
                {
                    "is_primary": False,
                    "file_name": "src/other.rs",
                    "line_start": 3,
                },
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 11,
                },
            ],
        },
    }

    entries = parse_cargo_errors(json.dumps(message), Path("."))

    assert entries == [
        {
            "file": "src/lib.rs",
            "line": 11,
            "message": "[E0425] cannot find value `answer` in this scope",
            "detail": {"line": 11, "code": "E0425", "kind": "E0425"},
            "id": "E0425@11:c55d372d",
        }
    ]


def _cargo_diag(
    *,
    level: str = "error",
    code: str = "E0308",
    text: str = "mismatched types",
    file_name: str = "src/lib.rs",
    line: int = 2,
    column: int = 5,
) -> str:
    """One `--message-format=json` line, in the shape cargo emits it."""
    return json.dumps(
        {
            "reason": "compiler-message",
            "message": {
                "level": level,
                "message": text,
                "code": {"code": code},
                "rendered": f"error[{code}]: {text}\n --> {file_name}:{line}:{column}\n",
                "spans": [
                    {
                        "is_primary": True,
                        "file_name": file_name,
                        "line_start": line,
                        "column_start": column,
                    }
                ],
            },
        }
    )


def test_parse_cargo_errors_collapses_a_diagnostic_re_emitted_per_target():
    duplicated = "\n".join([_cargo_diag(), _cargo_diag()])

    entries = parse_cargo_errors(duplicated, Path("."))

    assert entries == [
        {
            "file": "src/lib.rs",
            "line": 2,
            "message": "error[E0308]: mismatched types",
            "detail": {"line": 2, "column": 5, "code": "E0308", "kind": "E0308"},
            "id": "E0308@2:5",
        }
    ]


def test_parse_cargo_errors_keeps_diagnostics_that_differ_in_column():
    output = "\n".join(
        [
            _cargo_diag(column=5),
            _cargo_diag(column=19),
        ]
    )

    entries = parse_cargo_errors(output, Path("."))

    assert [e["line"] for e in entries] == [2, 2]
    assert len(entries) == 2


def test_parse_cargo_errors_keeps_diagnostics_that_differ_in_code_or_text():
    output = "\n".join(
        [
            _cargo_diag(code="E0308"),
            _cargo_diag(code="E0277"),
            _cargo_diag(code="E0308", text="mismatched types (second site)"),
        ]
    )

    entries = parse_cargo_errors(output, Path("."))

    assert len(entries) == 3


def test_parse_clippy_messages_collapses_diagnostics_across_targets():
    # §2 partition: rustc E-codes no longer ride the clippy parser; they
    # belong to parse_cargo_errors exclusively (one error, one detector).
    output = "\n".join(
        [
            _cargo_diag(level="warning", code="clippy::unwrap_used", text="used `unwrap()`"),
            _cargo_diag(level="warning", code="clippy::unwrap_used", text="used `unwrap()`"),
            _cargo_diag(level="error", code="E0425", text="cannot find value"),
        ]
    )

    entries = parse_clippy_messages(output, Path("."))

    assert [e["message"] for e in entries] == [
        "error[clippy::unwrap_used]: used `unwrap()`",
    ]
    assert [e["message"] for e in parse_cargo_errors(output, Path("."))] == [
        "error[E0425]: cannot find value",
    ]


def test_parse_rustdoc_messages_includes_lint_code():
    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "no documentation found for this crate's top-level module",
            "code": {"code": "rustdoc::missing_crate_level_docs"},
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "crates/lib/src/lib.rs",
                    "line_start": 1,
                }
            ],
        },
    }

    entries = parse_rustdoc_messages(json.dumps(message), Path("."))

    assert entries == [
        {
            "file": "crates/lib/src/lib.rs",
            "line": 1,
            "message": (
                "[rustdoc::missing_crate_level_docs] "
                "no documentation found for this crate's top-level module"
            ),
            "detail": {
                "line": 1,
                "code": "rustdoc::missing_crate_level_docs",
                "kind": "missing_crate_level_docs",
            },
            "id": "rustdoc::missing_crate_level_docs@1:a9496550",
        }
    ]

def _clippy_diag_line(
    *,
    code: str,
    file_name: str,
    text: str = "a clippy diagnostic",
    line: int = 2,
    column: int = 5,
    manifest_path: str = "",
    include_span_arrow: bool = True,
) -> str:
    """One cargo-clippy `--message-format=json` line in cargo's envelope shape.

    Workspace cargo lints render without a span arrow (the span is an
    arbitrary checked target), so identical facts render identically.
    """
    rendered = f"warning: {text}\n"
    if include_span_arrow:
        rendered += f" --> {file_name}:{line}:{column}\n"
    return json.dumps(
        {
            "reason": "compiler-message",
            "package_id": "path+file:///tmp/demo#0.1.0",
            "manifest_path": manifest_path,
            "target": {"name": "demo", "kind": ["lib"], "src_path": file_name},
            "message": {
                "level": "warning",
                "message": text,
                "code": {"code": code},
                "rendered": rendered,
                "spans": [
                    {
                        "is_primary": True,
                        "file_name": file_name,
                        "line_start": line,
                        "column_start": column,
                    }
                ],
                "children": [],
            },
        }
    )


def test_parse_clippy_messages_preserves_actionable_detail(tmp_path):
    message = {
        "reason": "compiler-message",
        "message": {
            "level": "warning",
            "message": "item in documentation is missing backticks",
            "code": {"code": "clippy::doc_markdown"},
            "rendered": (
                "warning: item in documentation is missing backticks\n"
                " --> src/lib.rs:3:43\n"
            ),
            "spans": [
                {
                    "is_primary": True,
                    "file_name": "src/lib.rs",
                    "line_start": 3,
                    "column_start": 43,
                    "text": [
                        {
                            "text": "//! are UUIDv7 (time-ordered).",
                            "highlight_start": 10,
                            "highlight_end": 16,
                        }
                    ],
                }
            ],
            "children": [
                {
                    "level": "help",
                    "message": (
                        "for further information visit "
                        "https://example.invalid/clippy/doc_markdown"
                    ),
                    "spans": [],
                },
                {
                    "level": "help",
                    "message": "try",
                    "spans": [{"suggested_replacement": "`UUIDv7`"}],
                },
            ],
        },
    }

    entries = parse_clippy_messages(json.dumps(message), tmp_path)

    assert entries == [
        {
            "file": "src/lib.rs",
            "line": 3,
            "message": (
                "[clippy::doc_markdown] "
                "warning: item in documentation is missing backticks"
            ),
            "detail": {
                "line": 3,
                "column": 43,
                "code": "clippy::doc_markdown",
                "kind": "doc_markdown",
                "snippet": "//! are UUIDv7 (time-ordered).",
                "suggestion": "try: `UUIDv7`",
            },
            "id": "clippy::doc_markdown@3:43",
        }
    ]


@pytest.mark.parametrize(
    "code",
    ["clippy::expect_used", "clippy::unwrap_used", "clippy::panic"],
)
def test_parse_clippy_messages_skips_restriction_lints_in_test_zone_files(
    tmp_path, code
):
    text = "used `expect()` on a value"

    for test_file in ("tests/integration.rs", "src/tests.rs"):
        entries = parse_clippy_messages(
            _clippy_diag_line(code=code, file_name=test_file, text=text), tmp_path
        )
        assert entries == [], test_file

    # The same lint in production code still reports.
    entries = parse_clippy_messages(
        _clippy_diag_line(code=code, file_name="src/lib.rs", text=text), tmp_path
    )
    assert [entry["file"] for entry in entries] == ["src/lib.rs"]

    # Non-restriction lints still report in test-zone files.
    entries = parse_clippy_messages(
        _clippy_diag_line(
            code="clippy::doc_markdown",
            file_name="tests/integration.rs",
            text=text,
        ),
        tmp_path,
    )
    assert [entry["file"] for entry in entries] == ["tests/integration.rs"]


def _workspace_fixture(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "Cargo.toml").write_text(
        "[workspace]\nmembers = ['crates/config', 'crates/other']\nresolver = '2'\n"
    )
    config_dir = tmp_path / "crates" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "Cargo.toml").write_text(
        "[package]\nname = 'sample-config'\nversion = '0.1.0'\nedition = '2021'\n"
    )
    other_dir = tmp_path / "crates" / "other"
    other_dir.mkdir(parents=True)
    (other_dir / "Cargo.toml").write_text(
        "[package]\nname = 'other'\nversion = '0.1.0'\nedition = '2021'\n"
    )
    return config_dir, other_dir


def _cargo_metadata_diag_line(
    *, field: str, span_file: str, manifest_path: str
) -> str:
    text = f"package `sample-config` is missing `package.{field}` metadata"
    return json.dumps(
        {
            "reason": "compiler-message",
            "package_id": "path+file:///tmp/ws/crates/other#0.1.0",
            "manifest_path": manifest_path,
            "target": {"name": "other", "kind": ["lib"], "src_path": span_file},
            "message": {
                "level": "warning",
                "message": text,
                "code": {"code": "clippy::cargo_common_metadata"},
                "rendered": f"warning: {text}\n  |\n",
                "spans": [
                    {
                        "is_primary": True,
                        "file_name": span_file,
                        "line_start": 1,
                        "column_start": 1,
                        "text": [],
                    }
                ],
                "children": [],
            },
        }
    )


def test_parse_clippy_messages_dedups_cargo_metadata_onto_owning_manifest(tmp_path):
    config_dir, other_dir = _workspace_fixture(tmp_path)
    other_manifest = str(other_dir / "Cargo.toml")
    output = "\n".join(
        [
            _cargo_metadata_diag_line(
                field="categories",
                span_file="crates/other/src/lib.rs",
                manifest_path=other_manifest,
            ),
            _cargo_metadata_diag_line(
                field="categories",
                span_file="crates/other/tests/it.rs",
                manifest_path=other_manifest,
            ),
            _cargo_metadata_diag_line(
                field="description",
                span_file="crates/config/src/lib.rs",
                manifest_path=str(config_dir / "Cargo.toml"),
            ),
        ]
    )

    entries = parse_clippy_messages(output, tmp_path)

    # One fact per missing field, attributed to the named package's
    # manifest even though cargo emitted it per checked target.
    assert [entry["file"] for entry in entries] == [
        "crates/config/Cargo.toml",
        "crates/config/Cargo.toml",
    ]
    assert all(entry["line"] == 1 for entry in entries)
    assert all(
        entry["detail"]["kind"] == "cargo_common_metadata" for entry in entries
    )
    assert all(
        entry["detail"].get("code") == "clippy::cargo_common_metadata"
        for entry in entries
    )
    assert "categories" in entries[0]["message"]
    assert "description" in entries[1]["message"]
    # Distinct facts on the same manifest:line must not collapse onto
    # one work-item id downstream. Slugs carry the package (§8.4).
    assert [entry["id"] for entry in entries] == [
        "clippy::cargo_common_metadata::sample_config::categories",
        "clippy::cargo_common_metadata::sample_config::description",
    ]
    assert [entry["detail"]["fact"] for entry in entries] == [
        "sample_config::categories",
        "sample_config::description",
    ]


def test_parse_clippy_messages_dedups_multiple_crate_versions_at_workspace_root(
    tmp_path,
):
    _workspace_fixture(tmp_path)
    syn = "multiple versions for dependency `syn`: 2.0.119, 3.0.10"
    windows_sys = (
        "multiple versions for dependency `windows-sys`: 0.52.0, 0.61.2"
    )
    output = "\n".join(
        [
            _clippy_diag_line(
                code="clippy::multiple_crate_versions",
                file_name="crates/other/src/lib.rs",
                text=syn,
                line=1,
                column=1,
                include_span_arrow=False,
            ),
            _clippy_diag_line(
                code="clippy::multiple_crate_versions",
                file_name="crates/config/src/lib.rs",
                text=syn,
                line=1,
                column=1,
                include_span_arrow=False,
            ),
            _clippy_diag_line(
                code="clippy::multiple_crate_versions",
                file_name="crates/config/src/lib.rs",
                text=windows_sys,
                line=1,
                column=1,
                include_span_arrow=False,
            ),
        ]
    )

    entries = parse_clippy_messages(output, tmp_path)

    assert entries == [
        {
            "file": "Cargo.toml",
            "line": 1,
            "message": (
                "[clippy::multiple_crate_versions] warning: "
                "multiple versions for dependency `syn`: 2.0.119, 3.0.10"
            ),
            "detail": {
                "line": 1,
                "column": 1,
                "code": "clippy::multiple_crate_versions",
                "kind": "multiple_crate_versions",
                "fact": "syn@2.0.119,3.0.10",
            },
            "id": "clippy::multiple_crate_versions::syn@2.0.119,3.0.10",
        },
        {
            "file": "Cargo.toml",
            "line": 1,
            "message": (
                "[clippy::multiple_crate_versions] warning: "
                "multiple versions for dependency `windows-sys`: 0.52.0, 0.61.2"
            ),
            "detail": {
                "line": 1,
                "column": 1,
                "code": "clippy::multiple_crate_versions",
                "kind": "multiple_crate_versions",
                "fact": "windows-sys@0.52.0,0.61.2",
            },
            "id": "clippy::multiple_crate_versions::windows-sys@0.52.0,0.61.2",
        },
    ]


def test_build_rustdoc_warning_cmd_targets_one_package():
    command = build_rustdoc_warning_cmd("demo-crate")

    assert "cargo rustdoc" in command
    assert "--package demo-crate" in command
    assert "--workspace" not in command
    assert "--lib" in command


def test_build_rustdoc_warning_cmd_never_denies_lints():
    """Detection lints must stay warn-level: deny-level lints turn ordinary
    findings into a non-zero cargo exit, which run_cargo_result classifies as
    tool_failed — the whole detector then reports reduced coverage instead of
    the diagnostics it successfully collected."""
    command = build_rustdoc_warning_cmd("demo-crate")

    assert "-D rustdoc::" not in command
    assert "-W rustdoc::broken_intra_doc_links" in command
    assert "-W rustdoc::private_intra_doc_links" in command


def test_run_rustdoc_result_scans_each_workspace_library_package(tmp_path):
    """Whole-workspace scope: one consolidated cargo doc run covers every
    library package (bin-only members excluded by the metadata filter)."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "Cargo.toml").write_text('[workspace]\nmembers = ["pkg-a", "pkg-b", "pkg-c"]\n')
    (workspace / "pkg-a" / "src").mkdir(parents=True)
    (workspace / "pkg-a" / "src" / "lib.rs").write_text("pub fn a() {}\n")
    (workspace / "pkg-c" / "src").mkdir(parents=True)
    (workspace / "pkg-c" / "src" / "lib.rs").write_text("pub fn c() {}\n")
    commands: list[str] = []

    metadata = {
        "workspace_members": ["pkg-a 0.1.0 (path+file:///workspace/pkg-a)", "pkg-b 0.1.0 (path+file:///workspace/pkg-b)", "pkg-c 0.1.0 (path+file:///workspace/pkg-c)"],
        "packages": [
            {
                "id": "pkg-a 0.1.0 (path+file:///workspace/pkg-a)",
                "name": "pkg-a",
                "targets": [{"kind": ["lib"], "crate_types": ["lib"]}],
            },
            {
                "id": "pkg-b 0.1.0 (path+file:///workspace/pkg-b)",
                "name": "pkg-b",
                "targets": [{"kind": ["bin"], "crate_types": ["bin"]}],
            },
            {
                "id": "pkg-c 0.1.0 (path+file:///workspace/pkg-c)",
                "name": "pkg-c",
                "targets": [{"kind": ["proc-macro"], "crate_types": ["proc-macro"]}],
            },
        ],
    }
    def rustdoc_message(file_name: str, line_no: int) -> str:
        return json.dumps(
            {
                "reason": "compiler-message",
                "message": {
                    "level": "warning",
                    "message": "missing docs",
                    "code": {"code": "rustdoc::missing_crate_level_docs"},
                    "spans": [
                        {
                            "is_primary": True,
                            "file_name": file_name,
                            "line_start": line_no,
                        }
                    ],
                },
            }
        )

    def runner(args, **kwargs):
        command = argv_text(args)
        commands.append(command)
        if command == "cargo metadata --format-version=1 --no-deps":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=json.dumps(metadata), stderr="")
        if command.startswith("cargo doc"):
            return subprocess.CompletedProcess(
                args=args,
                returncode=1,
                stdout="\n".join([
                    rustdoc_message("pkg-a/src/lib.rs", 3),
                    rustdoc_message("pkg-c/src/lib.rs", 8),
                ]),
                stderr="",
            )
        raise AssertionError(f"unexpected command: {command}")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "error"
    assert result.error_kind == "tool_failed"
    assert [e["file"] for e in result.entries] == [
        "pkg-a/src/lib.rs",
        "pkg-c/src/lib.rs",
    ]
    assert [e["line"] for e in result.entries] == [3, 8]
    assert commands[0] == "cargo metadata --format-version=1 --no-deps"
    doc_commands = [c for c in commands if c.startswith("cargo doc")]
    assert len(doc_commands) == 1
    assert "--workspace" in doc_commands[0]
    assert "--no-deps" in doc_commands[0]
    assert not any("--package" in command for command in commands)


def test_run_rustdoc_result_filters_missing_primary_span_files(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "Cargo.toml").write_text('[workspace]\nmembers = ["pkg-a"]\n')
    (workspace / "pkg-a" / "src").mkdir(parents=True)
    (workspace / "pkg-a" / "src" / "lib.rs").write_text("pub fn ok() {}\n")

    metadata = {
        "workspace_members": ["pkg-a 0.1.0 (path+file:///workspace/pkg-a)"],
        "packages": [
            {
                "id": "pkg-a 0.1.0 (path+file:///workspace/pkg-a)",
                "name": "pkg-a",
                "targets": [{"kind": ["lib"], "crate_types": ["lib"]}],
            }
        ],
    }

    def rustdoc_messages() -> str:
        existing = {
            "reason": "compiler-message",
            "message": {
                "level": "warning",
                "message": "missing docs",
                "code": {"code": "rustdoc::missing_crate_level_docs"},
                "spans": [{"is_primary": True, "file_name": "pkg-a/src/lib.rs", "line_start": 1}],
            },
        }
        missing = {
            "reason": "compiler-message",
            "message": {
                "level": "warning",
                "message": "stale docs warning",
                "code": {"code": "rustdoc::missing_crate_level_docs"},
                "spans": [{"is_primary": True, "file_name": "src/lib.rs", "line_start": 1}],
            },
        }
        return "\n".join(json.dumps(message) for message in (existing, missing))

    def runner(args, **kwargs):
        command = argv_text(args)
        if command == "cargo metadata --format-version=1 --no-deps":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=json.dumps(metadata), stderr="")
        if command.startswith("cargo doc"):
            return subprocess.CompletedProcess(args=args, returncode=1, stdout=rustdoc_messages(), stderr="")
        raise AssertionError(f"unexpected command: {command}")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "error"
    assert result.error_kind == "tool_failed"
    assert [e["file"] for e in result.entries] == ["pkg-a/src/lib.rs"]
    assert result.entries[0]["line"] == 1


def test_run_rustdoc_result_skips_binary_only_packages(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    commands: list[str] = []
    metadata = {
        "workspace_members": ["pkg-bin 0.1.0 (path+file:///workspace/pkg-bin)"],
        "packages": [
            {
                "id": "pkg-bin 0.1.0 (path+file:///workspace/pkg-bin)",
                "name": "pkg-bin",
                "targets": [{"kind": ["bin"], "crate_types": ["bin"]}],
            }
        ],
    }

    def runner(args, **kwargs):
        command = argv_text(args)
        commands.append(command)
        if command == "cargo metadata --format-version=1 --no-deps":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=json.dumps(metadata), stderr="")
        raise AssertionError(f"unexpected command: {command}")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "empty"
    assert commands == ["cargo metadata --format-version=1 --no-deps"]


def test_run_rustdoc_result_returns_error_for_unparsed_package_failure(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    metadata = {
        "workspace_members": ["pkg-a 0.1.0 (path+file:///workspace/pkg-a)"],
        "packages": [
            {
                "id": "pkg-a 0.1.0 (path+file:///workspace/pkg-a)",
                "name": "pkg-a",
                "targets": [{"kind": ["lib"], "crate_types": ["lib"]}],
            }
        ],
    }

    def runner(args, **kwargs):
        command = argv_text(args)
        if command == "cargo metadata --format-version=1 --no-deps":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=json.dumps(metadata), stderr="")
        if command.startswith("cargo doc"):
            return subprocess.CompletedProcess(args=args, returncode=2, stdout="not json", stderr="")
        raise AssertionError(f"unexpected command: {command}")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "error"
    # §2 partition: a codeless compiler error mints no rustdoc item, so
    # the consolidated run is tool_failed (compiler errors drive failure
    # status without minting doc items), not unparsed-output.
    assert result.error_kind == "tool_failed"
    assert result.message is not None
    # No error-level package_id in unparsed output -> no attribution prefix.
    assert not result.message.startswith("pkg-a:")


@pytest.mark.skipif(shutil.which("cargo") is None, reason="requires the Rust toolchain")
def test_clippy_collects_diagnostics_from_dependents_after_dependency_warning(tmp_path):
    # unwrap_used is now forced only in the backlog run; the
    # scored command respects project config (no forced groups), and
    # dependents' diagnostics still flow through the backlog parser.
    from amussis.languages.rust.tools import CLIPPY_BACKLOG_CMD
    from amussis.languages.rust.tools_messages import parse_clippy_backlog_messages

    toolchain = subprocess.run(
        ["cargo", "clippy", "--version"], capture_output=True, text=True, check=False
    )
    if toolchain.returncode != 0:
        pytest.skip("requires the Clippy component")
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["first", "second"]\nresolver = "2"\n'
    )
    for package in ("first", "second"):
        source = tmp_path / package / "src"
        source.mkdir(parents=True)
        dependencies = '\n[dependencies]\nfirst = { path = "../first" }\n' if package == "second" else ""
        (source.parent / "Cargo.toml").write_text(
            f'[package]\nname = "{package}"\nversion = "0.1.0"\nedition = "2021"\n{dependencies}'
        )
        source.joinpath("lib.rs").write_text(
            "pub fn value(input: Option<usize>) -> usize { input.unwrap() }\n"
        )
    result = subprocess.run(
        CLIPPY_BACKLOG_CMD, shell=True, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    entries = parse_clippy_backlog_messages(result.stdout, tmp_path)
    affected = {
        entry["file"] for entry in entries if "clippy::unwrap_used" in entry["message"]
    }
    assert affected == {"first/src/lib.rs", "second/src/lib.rs"}
    assert result.returncode == 0, result.stdout + result.stderr
    # Scored command no longer forces unwrap_used.
    scored = subprocess.run(
        CLIPPY_WARNING_CMD, shell=True, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert "clippy::unwrap_used" not in scored.stdout


@pytest.mark.skipif(shutil.which("cargo") is None, reason="requires the Rust toolchain")
def test_backlog_keeps_pedantic_doc_markdown_and_scored_respects_allow(tmp_path):
    """Live pin for the backlog/scored clippy routing split.

    Backlog routes by run (`-A clippy::all` + forced groups), so pedantic
    `doc_markdown` survives there with per-lint kind; the scored command
    matches the project's own `cargo clippy` output, so a `[lints]`
    `doc_markdown = "allow"` (or `multiple_crate_versions = "allow"`,
    the case that reopened on the downstream consumer) is never
    overridden on the scored path.
    """
    from amussis.languages.rust.tools import CLIPPY_BACKLOG_CMD
    from amussis.languages.rust.tools_messages import (
        parse_clippy_backlog_messages,
        parse_clippy_messages,
    )

    toolchain = subprocess.run(
        ["cargo", "clippy", "--version"], capture_output=True, text=True, check=False
    )
    if toolchain.returncode != 0:
        pytest.skip("requires the Clippy component")
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "w7live"\nversion = "0.1.0"\nedition = "2021"\n'
        '[lints.clippy]\ndoc_markdown = "allow"\nmultiple_crate_versions = "allow"\n'
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(
        "//! Crate mentioning UndefinedThing here\n"
        "pub fn f(x: Option<usize>) -> usize { x.unwrap() }\n"
    )
    backlog = subprocess.run(
        CLIPPY_BACKLOG_CMD, shell=True, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    backlog_entries = parse_clippy_backlog_messages(backlog.stdout, tmp_path)
    kinds = {e["detail"].get("kind") for e in backlog_entries}
    codes = {e["detail"].get("code") for e in backlog_entries}
    assert "doc_markdown" in kinds and "clippy::doc_markdown" in codes
    assert "unwrap_used" in kinds
    scored = subprocess.run(
        CLIPPY_WARNING_CMD, shell=True, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    scored_entries = parse_clippy_messages(scored.stdout, tmp_path)
    scored_codes = {e["detail"].get("code") for e in scored_entries}
    assert "clippy::doc_markdown" not in scored_codes
    assert "clippy::multiple_crate_versions" not in scored_codes
    assert "clippy::unwrap_used" not in scored_codes


# --- Diagnostic identity and namespace partition pins (pre-fix failing, post-fix passing) ---


def _diag(code, level, col, msg, line=10, file="src/lib.rs"):
    return json.dumps({
        "reason": "compiler-message",
        "message": {
            "level": level, "message": msg,
            "code": {"code": code} if code else None,
            "rendered": f"{level}[{code}]: {msg}\n --> {file}:{line}:{col}\n",
            "spans": [{"is_primary": True, "file_name": file,
                       "line_start": line, "column_start": col}],
        },
    })


def test_namespace_partition_one_error_one_detector():
    err = _diag("E0425", "error", 5, "cannot find value")
    assert len(parse_clippy_messages(err, Path("."))) == 0
    assert len(parse_cargo_errors(err, Path("."))) == 1
    assert len(parse_rustdoc_messages(err, Path("."))) == 0
    warn = _diag("dead_code", "warning", 1, "never used")
    assert len(parse_clippy_messages(warn, Path("."))) == 0
    assert len(parse_cargo_errors(warn, Path("."))) == 1
    entry = parse_cargo_errors(warn, Path("."))[0]
    assert entry["detail"]["kind"] == "dead_code"


def test_same_line_diagnostics_get_distinct_entry_ids():
    out = "\n".join([
        _diag("clippy::doc_markdown", "warning", 3, "missing backticks"),
        _diag("clippy::needless_return", "warning", 20, "unneeded return"),
        _diag("clippy::doc_markdown", "warning", 9, "different text"),
    ])
    entries = parse_clippy_messages(out, Path("."))
    assert len(entries) == 3
    assert len({e["id"] for e in entries}) == 3
    assert entries[0]["id"] == "clippy::doc_markdown@10:3"


def test_bare_string_code_does_not_nuke_phase():
    bad = json.dumps({"reason": "compiler-message", "message": {
        "level": "warning", "message": "m", "code": "clippy::x",
        "rendered": "warning: m\n --> src/lib.rs:1:1\n",
        "spans": [{"is_primary": True, "file_name": "src/lib.rs",
                   "line_start": 1, "column_start": 1}]}})
    good = _diag("clippy::y", "warning", 2, "ok")
    entries = parse_clippy_messages(bad + "\n" + good, Path("."))
    assert len(entries) == 2


def test_dedup_keys_on_structured_fields_not_rendered_tail():
    tail = json.dumps({"reason": "compiler-message", "message": {
        "level": "warning", "message": "m", "code": {"code": "clippy::x"},
        "rendered": "warning: m\n --> src/lib.rs:1:1\n = note: extra\n",
        "spans": [{"is_primary": True, "file_name": "src/lib.rs",
                   "line_start": 1, "column_start": 1}]}})
    base = json.dumps({"reason": "compiler-message", "message": {
        "level": "warning", "message": "m", "code": {"code": "clippy::x"},
        "rendered": "warning: m\n --> src/lib.rs:1:1\n",
        "spans": [{"is_primary": True, "file_name": "src/lib.rs",
                   "line_start": 1, "column_start": 1}]}})
    assert len(parse_clippy_messages(base + "\n" + tail, Path("."))) == 1


def test_secondary_only_span_is_not_filed_in_wrong_file():
    sec = json.dumps({"reason": "compiler-message", "message": {
        "level": "error", "message": "m", "code": {"code": "E0001"},
        "rendered": "error: m\n",
        "spans": [{"is_primary": False, "file_name": "src/other.rs",
                   "line_start": 3, "column_start": 1}]}})
    assert parse_cargo_errors(sec, Path(".")) == []
    empty_prim = json.dumps({"reason": "compiler-message", "message": {
        "level": "error", "message": "m", "code": {"code": "E0001"},
        "rendered": "error: m\n",
        "spans": [{"is_primary": True, "file_name": "", "line_start": 0},
                  {"is_primary": False, "file_name": "src/lib.rs",
                   "line_start": 7, "column_start": 2}]}})
    entries = parse_cargo_errors(empty_prim, Path("."))
    # §5.5 rescue: primary marked but unusable (empty file) → first
    # usable span wins; the diagnostic is not lost.
    assert [e["file"] for e in entries] == ["src/lib.rs"]


def test_codeless_partition_single_home_rustc():
    """§2: codeless warn/error → cargo parser only; clippy/rustdoc drop."""
    from amussis.languages.rust.tools_messages import parse_rustdoc_messages

    def line(level):
        return json.dumps({"reason": "compiler-message", "message": {
            "level": level, "message": "m", "code": None,
            "rendered": f"{level}: m\n --> src/lib.rs:1:1\n",
            "spans": [{"is_primary": True, "file_name": "src/lib.rs",
                       "line_start": 1, "column_start": 1}]}})

    for level in ("warning", "error"):
        output = line(level)
        assert parse_clippy_messages(output, Path(".")) == []
        assert parse_rustdoc_messages(output, Path(".")) == []
        assert len(parse_cargo_errors(output, Path("."))) == 1


def test_spanless_error_mints_manifest_pseudo_entry(tmp_path):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "x"\nversion = "0.1.0"\n')
    spanless = json.dumps({"reason": "compiler-message", "message": {
        "level": "error", "message": "linker failed", "code": None,
        "rendered": "error: linker failed\n", "spans": []}})
    entries = parse_cargo_errors(spanless, tmp_path)
    assert len(entries) == 1
    assert entries[0]["file"] == "Cargo.toml"
    assert entries[0]["detail"]["spanless"] is True


def test_restriction_lints_exempt_in_non_production_zones(tmp_path):
    for rel in ("benches/b.rs", "examples/e.rs", "fuzz/f.rs"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fn main() {}\n")
        line = json.dumps({"reason": "compiler-message", "message": {
            "level": "warning", "message": "used panic", "code": {"code": "clippy::panic"},
            "rendered": f"warning: m\n --> {rel}:1:1\n",
            "spans": [{"is_primary": True, "file_name": rel,
                       "line_start": 1, "column_start": 1}]}})
        assert parse_clippy_messages(line, tmp_path) == [], rel


def test_multiple_crate_versions_retained_on_member_scan(tmp_path):
    """§8.1: member scans keep the workspace fact (member manifest)."""
    (tmp_path / "Cargo.toml").write_text('[workspace]\nmembers=["crates/config","crates/other"]\n')
    for n in ("crates/config", "crates/other"):
        d = tmp_path / n
        (d / "src").mkdir(parents=True)
        (d / "Cargo.toml").write_text(f'[package]\nname="{n.split("/")[-1]}"\nversion="0.1.0"\n')
        (d / "src" / "lib.rs").write_text("pub fn f() {}\n")
    syn = "multiple versions for dependency `syn`: 2.0.119, 3.0.10"
    line = json.dumps({"reason": "compiler-message",
        "manifest_path": str(tmp_path / "crates/other/Cargo.toml"),
        "message": {"level": "warning", "message": syn,
            "code": {"code": "clippy::multiple_crate_versions"},
            "rendered": f"warning: {syn}\n",
            "spans": [{"is_primary": True, "file_name": "crates/other/src/lib.rs",
                       "line_start": 1, "column_start": 1}]}})
    entries = parse_clippy_messages(line, tmp_path / "crates/other")
    assert len(entries) == 1
    assert entries[0]["file"] == "Cargo.toml"


def test_unknown_package_metadata_falls_back_to_root_manifest(tmp_path):
    """§8.2: unknown package never files on the emitting target."""
    _workspace_fixture(tmp_path)
    text = "package `renamed-pkg` is missing `package.description` metadata"
    line = json.dumps({"reason": "compiler-message",
        "manifest_path": str(tmp_path / "crates/other/Cargo.toml"),
        "message": {"level": "warning", "message": text,
            "code": {"code": "clippy::cargo_common_metadata"},
            "rendered": f"warning: {text}\n",
            "spans": [{"is_primary": True, "file_name": "crates/other/src/lib.rs",
                       "line_start": 1, "column_start": 1}]}})
    entries = parse_clippy_messages(line, tmp_path)
    assert len(entries) == 1
    assert entries[0]["file"] == "Cargo.toml"


def test_cfg_test_fn_helper_inline_skip(tmp_path):
    source = tmp_path / "src" / "lib.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "#[cfg(test)]\nfn helper() { let _ = Some(1).unwrap(); }\npub fn f() {}\n"
    )
    line = json.dumps({"reason": "compiler-message", "message": {
        "level": "warning", "message": "used unwrap", "code": {"code": "clippy::unwrap_used"},
        "rendered": "warning: m\n --> src/lib.rs:2:20\n",
        "spans": [{"is_primary": True, "file_name": "src/lib.rs",
                   "line_start": 2, "column_start": 20}]}})
    assert parse_clippy_messages(line, tmp_path) == []


def test_cargo_metadata_spawn_wraps_cmd_shim(tmp_path, monkeypatch):
    """cargo.CMD reaches the runner as one raw cmd.exe string.

    Fail-pre: the metadata spawn passed the resolved shim bare.
    The consumer seam is pinned via the base ``shim_command_line``
    swap (never patch ``os.name`` — see base exec-resolution tests).
    """
    import amussis.languages.rust.tools as rust_tools
    from amussis.languages.rust.tools import _run_cargo_metadata

    captured: dict[str, object] = {}

    def _fake_runner(argv, **kwargs):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 1, "", "boom")

    monkeypatch.setattr(
        rust_tools,
        "resolve_command_argv",
        lambda *_a, **_k: [r"C:\Program Files\cargo\cargo.CMD", "metadata"],
    )
    monkeypatch.setattr(rust_tools, "prepare_spawn_command", shim_command_line)
    result, _pkgs, _members, _meta = _run_cargo_metadata(
        tmp_path, run_subprocess=_fake_runner
    )
    assert result is not None and result.status == "error"
    spawn = captured["argv"]
    assert isinstance(spawn, str)
    assert spawn.startswith(f'{cmd_exe_path()} /d /s /c "')
    assert '"C:\\Program Files\\cargo\\cargo.CMD"' in spawn


def test_cargo_metadata_unsafe_batch_shim_is_error(tmp_path, monkeypatch):
    """A refused cmd.exe shim is a tool error on the result channel."""
    import amussis.languages.rust.tools as rust_tools
    from amussis.languages.rust.tools import _run_cargo_metadata

    def _refuse(*args, **kwargs):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    monkeypatch.setattr(
        rust_tools,
        "resolve_command_argv",
        lambda *_a, **_k: [r"C:\Program Files\cargo\cargo.CMD", "metadata"],
    )
    monkeypatch.setattr(rust_tools, "prepare_spawn_command", _refuse)

    result, packages, members, metadata = _run_cargo_metadata(
        tmp_path, run_subprocess=lambda argv, **kw: None
    )
    assert result is not None
    assert result.status == "error"
    assert result.error_kind == "unsafe_tool_invocation"
    assert "batch shim invocation refused" in (result.message or "")
    assert packages == [] and members == [] and metadata == {}
