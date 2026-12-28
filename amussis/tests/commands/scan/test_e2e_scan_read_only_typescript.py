"""Read-only end-to-end scan/detect for a TypeScript project with references.

The compiler is stubbed at the subprocess seam so the fixture needs no host
TypeScript toolchain, while the real unused-detector path still constructs its
temporary wrapper for a project with references. The project tree carries a
pre-existing ``tsconfig.amussis.json`` sentinel: neither ``scan`` nor
``detect unused`` may overwrite it, create temporary files inside the tree, or
change any non-state file or directory metadata.
"""

from __future__ import annotations

import json
from pathlib import Path

from amussis.state_io import load_state
from amussis.tests._cli_harness import (
    loads_single_json,
    run_child_python,
    state_file,
    tree_checksum,
    write_tree,
)

_BRIDGE = r"""
import json
import os
import sys
from pathlib import Path
from subprocess import CompletedProcess

import amussis.languages.typescript.detectors.unused as unused
from amussis.cli import main as cli_main

root = Path.cwd()
project_log = Path(os.environ["TS_PROJECT_LOG"])


def _record_project(argv):
    if "--project" in argv and "--showConfig" not in argv:
        project = Path(argv[argv.index("--project") + 1])
        with project_log.open("a", encoding="utf-8") as handle:
            handle.write(str(project) + "\n")


def fake_run_bounded(argv, *_args, **_kwargs):
    if "--showConfig" in argv:
        project = Path(argv[argv.index("--project") + 1])
        if project.name == "tsconfig.json":
            data = {
                "files": [str(root / "src" / "app.ts")],
                "references": [{"path": str(root / "tsconfig.lib.json")}],
            }
        else:
            data = {
                "files": [str(root / "lib" / "lib.ts")],
                "references": [],
            }
        return CompletedProcess(argv, 0, json.dumps(data), "")
    _record_project(argv)
    project = Path(argv[argv.index("--project") + 1])
    if project.name == "tsconfig.amussis.json":
        stdout = (
            f"{root / 'src' / 'app.ts'}(1,7): error TS6133: "
            "'unusedValue' is declared but its value is never read.\n"
        )
    else:
        stdout = (
            f"{root / 'lib' / 'lib.ts'}(1,7): error TS6133: "
            "'unusedHelper' is declared but its value is never read.\n"
        )
    return CompletedProcess(argv, 1, stdout, "")


unused._tsc_prefix = lambda _root: ["tsc"]
unused.run_bounded = fake_run_bounded

sys.argv = ["amussis", *sys.argv[1:]]
cli_main()
"""


def _project(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    root = tmp_path / "project"
    write_tree(
        root,
        {
            "package.json": json.dumps({"name": "ts-demo", "version": "0.1.0"}),
            "tsconfig.json": json.dumps(
                {
                    "files": ["src/app.ts"],
                    "references": [{"path": "./tsconfig.lib.json"}],
                }
            ),
            "tsconfig.lib.json": json.dumps({"files": ["lib/lib.ts"]}),
            "src/app.ts": (
                "const unusedValue = 1;\n"
                "export const usedValue = 2;\n"
            ),
            "lib/lib.ts": (
                "const unusedHelper = 3;\n"
                "export const libValue = 4;\n"
            ),
            "tsconfig.amussis.json": '{"sentinel": "pre-existing"}\n',
        },
    )
    (root / ".amussis").mkdir()
    child_tmp = tmp_path / "child-tmp"
    child_tmp.mkdir()
    project_log = tmp_path / "ts-projects.log"
    return root, child_tmp, project_log, root / "tsconfig.amussis.json"


def _scan_reports_unused_issues(
    tmp_path: Path, root: Path, env_extra: dict[str, str]
) -> None:
    scan = run_child_python(
        tmp_path,
        root,
        _BRIDGE,
        "scan",
        "--lang",
        "typescript",
        "--path",
        ".",
        "--no-badge",
        "--profile",
        "ci",
        "--skip-slow",
        env_extra=env_extra,
    )
    assert scan.returncode == 0, scan.stdout + scan.stderr
    state = load_state(state_file(root))
    unused_issues = [
        issue
        for issue in state["work_items"].values()
        if issue["detector"] == "unused"
    ]
    assert {issue["file"] for issue in unused_issues} == {
        "src/app.ts",
        "lib/lib.ts",
    }


def _detect_reports_unused_entries(
    tmp_path: Path, root: Path, env_extra: dict[str, str]
) -> None:
    detect = run_child_python(
        tmp_path,
        root,
        _BRIDGE,
        "--lang",
        "typescript",
        "detect",
        "unused",
        "--path",
        ".",
        "--json",
        env_extra=env_extra,
    )
    assert detect.returncode == 0, detect.stdout + detect.stderr
    payload = loads_single_json(detect.stdout)
    assert payload["count"] == 2
    assert {entry["file"] for entry in payload["entries"]} == {
        "src/app.ts",
        "lib/lib.ts",
    }


def _assert_wrappers_stay_in_child_tmp(
    root: Path, child_tmp: Path, project_log: Path
) -> None:
    logged: list[Path] = []
    if project_log.exists():
        logged = [
            Path(line)
            for line in project_log.read_text(encoding="utf-8").splitlines()
            if line
        ]
    wrappers = [path for path in logged if path.name == "tsconfig.amussis.json"]
    assert wrappers
    project_root = root.resolve()
    child_root = child_tmp.resolve()
    for wrapper in wrappers:
        resolved = wrapper.resolve()
        assert not resolved.is_relative_to(project_root)
        assert resolved.is_relative_to(child_root)
        assert not resolved.exists()
    assert any(path.name == "tsconfig.lib.json" for path in logged)


def test_typescript_scan_and_detect_do_not_write_inside_the_project_tree(
    tmp_path: Path,
) -> None:
    root, child_tmp, project_log, sentinel = _project(tmp_path)
    sentinel_before = sentinel.read_text(encoding="utf-8")
    checksum_before = tree_checksum(root, include_dir_mtime=True)
    env_extra = {
        "TMPDIR": str(child_tmp),
        "TS_PROJECT_LOG": str(project_log),
    }

    _scan_reports_unused_issues(tmp_path, root, env_extra)
    assert sentinel.read_text(encoding="utf-8") == sentinel_before
    assert tree_checksum(root, include_dir_mtime=True) == checksum_before

    _detect_reports_unused_entries(tmp_path, root, env_extra)
    assert sentinel.read_text(encoding="utf-8") == sentinel_before
    assert tree_checksum(root, include_dir_mtime=True) == checksum_before

    _assert_wrappers_stay_in_child_tmp(root, child_tmp, project_log)
