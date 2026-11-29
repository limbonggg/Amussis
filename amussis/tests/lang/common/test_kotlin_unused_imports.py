"""Regression tests for Kotlin unused import detection.

Kotlin resolves some imports by convention rather than by name, so the imported
symbol never appears in the file body. Flagging those as unused is actively
harmful: removing them breaks compilation.
"""

from __future__ import annotations

import textwrap

import pytest

from amussis.languages._framework.treesitter import is_available

# A module-scope ``importorskip`` hid these tests behind a collection skip; a
# per-test skip keeps them counted and names the missing package.
pytestmark = [
    pytest.mark.skipif(
        not is_available(),
        reason="tree_sitter_language_pack not installed (grammars come from the pack, not tree_sitter)",
    ),
    # The parse cache confines reads to the project root; the fixture tree is
    # that root here, exactly as it is for a real scan.
    pytest.mark.usefixtures("set_project_root"),
]


def _detect(tmp_path, contents: str, name: str = "Screen.kt"):
    from amussis.languages._framework.treesitter.analysis.unused_imports import (
        detect_unused_imports,
    )
    from amussis.languages._framework.treesitter.specs.compiled import KOTLIN_SPEC

    source = tmp_path / name
    source.write_text(textwrap.dedent(contents).lstrip())
    entries, _ = detect_unused_imports([str(source)], KOTLIN_SPEC)
    return entries


def _names(findings) -> set[str]:
    return {f["name"] for f in findings}


def test_delegation_imports_are_not_flagged_when_by_is_used(tmp_path):
    """`var x by remember { ... }` needs getValue/setValue even though it never names them."""
    findings = _detect(
        tmp_path,
        """
        package com.example

        import androidx.compose.runtime.Composable
        import androidx.compose.runtime.getValue
        import androidx.compose.runtime.mutableStateOf
        import androidx.compose.runtime.remember
        import androidx.compose.runtime.setValue

        @Composable
        fun Screen() {
            var expanded by remember { mutableStateOf(false) }
            if (expanded) {
                expanded = false
            }
        }
        """,
    )

    assert _names(findings) == set()


def test_delegation_imports_are_flagged_without_by(tmp_path):
    """No delegation in the file means the operator imports really are dead."""
    findings = _detect(
        tmp_path,
        """
        package com.example

        import androidx.compose.runtime.Composable
        import androidx.compose.runtime.getValue
        import androidx.compose.runtime.setValue

        @Composable
        fun Screen() {
            Text("static")
        }
        """,
    )

    assert _names(findings) == {"getValue", "setValue"}


def test_identifier_ending_in_by_does_not_mask_dead_delegation_imports(tmp_path):
    """`nearby` / `standby.set(...)` must not be mistaken for the `by` keyword."""
    findings = _detect(
        tmp_path,
        """
        package com.example

        import androidx.compose.runtime.getValue

        fun render(nearby: String) {
            println(nearby)
        }
        """,
    )

    assert _names(findings) == {"getValue"}


def test_component_imports_are_not_flagged_with_destructuring(tmp_path):
    findings = _detect(
        tmp_path,
        """
        package com.example

        import com.example.geo.component1
        import com.example.geo.component2

        fun render(point: GeoPoint) {
            val (lat, lon) = point
            println("$lat $lon")
        }
        """,
    )

    assert _names(findings) == set()


def test_genuinely_unused_import_is_still_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        package com.example

        import androidx.compose.foundation.background
        import androidx.compose.runtime.Composable

        @Composable
        fun Screen() {
            Text("hello")
        }
        """,
    )

    assert _names(findings) == {"background"}

def test_assignment_plugin_import_is_not_flagged_when_assign_is_written(tmp_path):
    """`property = value` resolves to an imported `assign` extension.

    Kotlin's assignment compiler plugin (used by Gradle's Kotlin DSL) turns every
    ``property = value`` into a call to an ``assign`` operator that never appears
    in the source text. ``assign`` is also the one convention name the coarse
    ``implicit_import_names`` fallback does not list, so it needs the syntax
    walk over the tree.
    """
    findings = _detect(
        tmp_path,
        """
        package com.example

        import kotlin.script.experimental.assign

        class Plugin {
            fun configure() {
                someProperty = 42
            }
        }
        """,
    )

    assert _names(findings) == set()

def test_assignment_in_the_file_does_not_mask_a_dead_import(tmp_path):
    """Negative control: the syntax walk retains `assign`, not everything nearby."""
    findings = _detect(
        tmp_path,
        """
        package com.example

        import kotlin.script.experimental.assign
        import com.example.unrelated.helper

        class Plugin {
            fun configure() {
                someProperty = 42
            }
        }
        """,
    )

    assert _names(findings) == {"helper"}
