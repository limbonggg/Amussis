"""Import boundary and layering regression tests."""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]


def _module_name_from_import(node: ast.AST) -> str:
    if isinstance(node, ast.Import):
        if not node.names:
            return ""
        return node.names[0].name
    if isinstance(node, ast.ImportFrom):
        return node.module or ""
    return ""


def test_detectors_layer_does_not_import_lang_layer():
    detector_dir = _REPO_ROOT / "amussis" / "engine" / "detectors"
    assert detector_dir.is_dir(), f"missing {detector_dir}"
    detector_files = [
        path
        for path in sorted(detector_dir.rglob("*.py"))
        if path.name != "__init__.py"
    ]
    assert detector_files, f"guard vacuous: no Python files under {detector_dir}"
    offenders: list[tuple[str, str]] = []

    for py_file in detector_files:
        tree = ast.parse(py_file.read_text(), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Import | ast.ImportFrom):
                continue
            module_name = _module_name_from_import(node)
            if module_name.startswith("amussis.languages"):
                offenders.append((str(py_file), module_name))

    assert offenders == [], f"detectors imported lang modules: {offenders}"


def test_review_entrypoint_wires_the_split_implementations():
    """The entrypoint must re-export the implementations, not reimplement them.

    The old guard asserted that import statements appeared in the file's
    source text: a comment or a dead import kept it green while the command
    dispatched somewhere else.  Identity pins what the CLI actually calls.
    """
    from amussis.app.commands import registry, review
    from amussis.app.commands.review import cmd as review_cmd
    from amussis.app.commands.review import merge, preflight, prepare
    from amussis.app.commands.review.importing import cmd as importing_cmd

    assert review_cmd.do_import is importing_cmd.do_import
    assert review_cmd.do_validate_import is importing_cmd.do_validate_import
    assert review_cmd.do_merge is merge.do_merge
    assert review_cmd.review_rerun_preflight is preflight.review_rerun_preflight
    assert review_cmd.do_prepare is prepare.do_prepare
    assert registry.get_command_handlers()["review"] is review.cmd_review


def test_scan_reporting_aggregator_uses_split_modules():
    """The aggregator must expose the split module's own callables."""
    from amussis.app.commands.helpers import subjective
    from amussis.app.commands.scan.reporting import dimensions, presentation

    assert dimensions.presentation_mod is presentation
    for name in (
        "SubjectiveFollowup",
        "build_subjective_followup",
        "flatten_cli_keys",
        "show_subjective_paths",
        "subjective_entries_for_dimension_keys",
        "subjective_integrity_followup",
        "subjective_integrity_notice_lines",
        "subjective_rerun_command",
    ):
        assert getattr(dimensions, name) is getattr(subjective, name), name


def test_scan_subjective_paths_aggregator_removed():
    assert not (
        _REPO_ROOT
        / "amussis"
        / "app"
        / "commands"
        / "scan"
        / "scan_reporting_subjective_paths.py"
    ).exists()


def test_cli_parser_uses_group_module():
    """The parser must use the group constructors and still build live commands.

    Source text containing an import proves nothing about which function the
    parser calls.  Identity against ``parser_groups`` plus a real parse of a
    subcommand proves the wiring.
    """
    from amussis.app.cli_support import parser, parser_groups, parser_groups_plan_impl

    for name in (
        "_add_review_parser",
        "_add_scan_parser",
        "_add_status_parser",
        "_lang_option_help",
    ):
        assert getattr(parser, name) is getattr(parser_groups, name), name
    assert parser.add_plan_parser is parser_groups_plan_impl.add_plan_parser

    parsed = parser.create_parser(langs=["python"], detector_names=[]).parse_args(
        ["status"]
    )
    assert parsed.command == "status"
