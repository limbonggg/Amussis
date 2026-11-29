"""Tests for TypeScript move helpers."""

from __future__ import annotations

import amussis.languages.typescript.move as ts_move


def test_find_replacements_rewrites_importers_of_the_moved_file(set_project_root):
    """An importer using the `@/` alias must be repointed at the new location."""
    root = set_project_root
    src = root / "src"
    (src / "components").mkdir(parents=True)
    moved = src / "components" / "Button.ts"
    moved.write_text("export const Button = 1;\n")
    importer = src / "App.ts"
    importer.write_text('import { Button } from "@/components/Button";\n')

    graph = {str(moved.resolve()): {"importers": {str(importer.resolve())}, "imports": set()}}
    dest = (src / "ui" / "Button.ts").resolve()

    changes = ts_move.find_replacements(str(moved.resolve()), str(dest), graph)

    assert changes == {
        str(importer.resolve()): [
            ('"@/components/Button"', '"@/ui/Button"'),
        ]
    }


def test_find_self_replacements_rewrites_the_moved_files_own_relative_imports(
    tmp_path,
):
    """Moving deeper must fix the moved file's own `../x` specifiers."""
    src = tmp_path / "src"
    (src / "utils").mkdir(parents=True)
    helper = src / "utils" / "helper.ts"
    helper.write_text("export const h = 1;\n")
    moved = src / "components" / "Button.ts"
    moved.parent.mkdir(parents=True)
    moved.write_text('import { h } from "../utils/helper";\n')

    graph = {str(moved.resolve()): {"importers": set(), "imports": {str(helper.resolve())}}}
    dest = (src / "ui" / "deep" / "Button.ts").resolve()

    changes = ts_move.find_self_replacements(str(moved.resolve()), str(dest), graph)

    assert changes == [('"../utils/helper"', '"../../utils/helper"')]


class TestMoveTsHelpers:
    def test_strip_ts_ext(self):
        assert ts_move._strip_ts_ext("foo.ts") == "foo"
        assert ts_move._strip_ts_ext("foo.tsx") == "foo"
        assert ts_move._strip_ts_ext("foo.js") == "foo"
        assert ts_move._strip_ts_ext("foo.jsx") == "foo"
        assert ts_move._strip_ts_ext("foo") == "foo"
        assert ts_move._strip_ts_ext("foo.css") == "foo.css"

    def test_compute_ts_specifiers_relative(self):
        alias, relative = ts_move._compute_ts_specifiers(
            "/project/src/a.ts", "/project/src/b.ts"
        )
        assert relative == "./b"
        assert alias is None

    def test_compute_ts_specifiers_parent(self):
        alias, relative = ts_move._compute_ts_specifiers(
            "/project/src/sub/a.ts", "/project/src/b.ts"
        )
        assert relative == "../b"
        assert alias is None

    def test_strip_index_from_relative(self):
        alias, relative = ts_move._compute_ts_specifiers(
            "/project/src/a.ts",
            "/project/src/utils/index.ts",
        )
        assert relative == "./utils"
        assert not relative.endswith("/index")
        assert alias is None
