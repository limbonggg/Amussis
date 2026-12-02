"""Direct tests for move-command plan rendering (app/commands/move/reporting.py)."""

from __future__ import annotations

from pathlib import Path

from amussis.app.commands.move.planning import DirectoryMovePlan
from amussis.app.commands.move.reporting import (
    print_directory_move_plan,
    print_file_move_plan,
)

def test_print_file_move_plan_renders_header_counts_and_replacements(
    set_project_root, capsys
):
    root: Path = set_project_root
    source = str(root / "pkg" / "module.py")
    dest = str(root / "pkg" / "renamed.py")
    importer = str(root / "app" / "user.py")

    print_file_move_plan(
        source,
        dest,
        importer_changes={
            importer: [
                ("from pkg.module import A", "from pkg.renamed import A"),
                ("from pkg.module import B", "from pkg.renamed import B"),
            ]
        },
        self_changes=[("import pkg.module", "import pkg.renamed")],
    )

    out = capsys.readouterr().out
    assert "Move: pkg/module.py → pkg/renamed.py" in out
    assert "3 import replacements across 2 files" in out
    assert "Own imports (1 changes):" in out
    assert "import pkg.module  →  import pkg.renamed" in out
    assert "Importers (1 files):" in out
    assert "app/user.py:" in out
    assert "from pkg.module import A  →  from pkg.renamed import A" in out

def test_print_file_move_plan_reports_unreferenced_move(set_project_root, capsys):
    root: Path = set_project_root

    print_file_move_plan(
        str(root / "solo.py"), str(root / "moved.py"), importer_changes={}, self_changes=[]
    )

    out = capsys.readouterr().out
    assert "0 import replacements across 0 files" in out
    assert "No import references found — only the file will be moved." in out
    assert "Importers" not in out
    assert "Own imports" not in out

def test_print_directory_move_plan_groups_all_replacement_sections(
    set_project_root, capsys
):
    root: Path = set_project_root
    plan = DirectoryMovePlan(
        file_moves=[
            (str(root / "pkg" / "a.py"), str(root / "npkg" / "a.py")),
            (str(root / "pkg" / "b.py"), str(root / "npkg" / "b.py")),
        ],
        self_changes={
            str(root / "pkg" / "a.py"): [("from pkg.b import B", "from npkg.b import B")]
        },
        intra_package_changes={
            str(root / "pkg" / "c.py"): [("import pkg.a", "import npkg.a")]
        },
        external_changes={
            str(root / "app" / "z.py"): [("from pkg.a import A", "from npkg.a import A")],
            str(root / "app" / "a.py"): [("from pkg.b import B", "from npkg.b import B")],
        },
    )

    print_directory_move_plan(str(root / "pkg"), str(root / "npkg"), plan)

    out = capsys.readouterr().out
    assert "Move directory: pkg/ → npkg/" in out
    assert "2 files in package" in out
    assert "4 import replacements across 4 files" in out
    assert "Own imports (1 changes across 1 files):" in out
    assert "pkg/a.py:" in out
    assert "from pkg.b import B  →  from npkg.b import B" in out
    assert "Intra-package imports (1 changes across 1 files):" in out
    assert "pkg/c.py:" in out
    assert "import pkg.a  →  import npkg.a" in out
    assert "External importers (2 files):" in out
    assert out.index("app/a.py:") < out.index("app/z.py:")

def test_print_directory_move_plan_reports_unreferenced_move(set_project_root, capsys):
    root: Path = set_project_root
    plan = DirectoryMovePlan(
        file_moves=[(str(root / "solo" / "a.py"), str(root / "dest" / "a.py"))],
        self_changes={},
        intra_package_changes={},
        external_changes={},
    )

    print_directory_move_plan(str(root / "solo"), str(root / "dest"), plan)

    out = capsys.readouterr().out
    assert "1 files in package" in out
    assert "No import references found — only the directory will be moved." in out
    assert "External importers" not in out
    assert "Own imports" not in out
