"""Direct coverage smoke tests for modules often covered only transitively."""

from __future__ import annotations

import argparse
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.cli_support.parser as cli_parser
import amussis.app.cli_support.parser_groups as cli_parser_groups
import amussis.app.commands.next.output as next_output
import amussis.app.commands.registry as cmd_registry
import amussis.app.output.tree_text as tree_text_mod
import amussis.base.runtime_state as runtime_state
import amussis.engine._state.noise as noise
import amussis.engine._work_queue.finalize as work_queue_finalize_mod
import amussis.engine._work_queue.inputs as work_queue_inputs_mod
import amussis.engine._work_queue.selection as work_queue_selection_mod
import amussis.engine.planning.helpers as plan_common
import amussis.intelligence.integrity as subjective_review_integrity
import amussis.intelligence.review._context.structure as review_context_structure
import amussis.intelligence.review.dimensions.holistic as review_dimensions_holistic
import amussis.intelligence.review.dimensions.validation as review_dimensions_validation
import amussis.languages._framework.scaffold_move as dart_move
import amussis.languages._framework.scaffold_move as gdscript_move
import amussis.languages.dart.commands as dart_commands
import amussis.languages.dart.phases as dart_phases
import amussis.languages.dart.review as dart_review
import amussis.languages.gdscript.commands as gdscript_commands
import amussis.languages.gdscript.phases as gdscript_phases
import amussis.languages.gdscript.review as gdscript_review
import amussis.languages.python.detectors.private_imports as private_imports
import amussis.languages.python.phases as py_phases
import amussis.languages.rust.detectors._shared as rust_shared_mod
import amussis.languages.rust.move as rust_move_mod
import amussis.languages.rust.phases_smells as rust_phases_smells_mod
import amussis.languages.typescript.detectors.smells.helpers as ts_smell_helpers_mod
from amussis.engine._work_queue.models import QueueBuildOptions, QueueVisibility
from amussis.languages._framework.base.types import DetectorPhase
from amussis.languages.framework import get_lang, make_lang_run
from amussis.languages.csharp import move as csharp_move
from amussis.languages.csharp import review as csharp_review
from amussis.languages.typescript import review as ts_review


# Every module below is covered only transitively elsewhere, so a silent
# removal or a re-export that drifts to a different definer would otherwise go
# unnoticed. Each row is (module path, attribute name, defining module). The
# defining module is pinned because that is what distinguishes a real entry
# point from a re-export that quietly changed owner; `callable()` could not.
COMMAND_ENTRY_POINTS = (
    ("amussis.app.commands.config", "cmd_config", "amussis.app.commands.config"),
    ("amussis.app.commands.plan.cmd", "cmd_plan_output", "amussis.app.commands.plan.cmd"),
    ("amussis.app.commands.move.directory", "run_directory_move", "amussis.app.commands.move.directory"),
    ("amussis.app.commands.move.reporting", "print_file_move_plan", "amussis.app.commands.move.reporting"),
    ("amussis.app.commands.move.reporting", "print_directory_move_plan", "amussis.app.commands.move.reporting"),
    ("amussis.app.commands.move.cmd", "cmd_move", "amussis.app.commands.move.cmd"),
    ("amussis.app.commands.scan.cmd", "cmd_scan", "amussis.app.commands.scan.cmd"),
    ("amussis.app.commands.scan.artifacts", "build_scan_query_payload", "amussis.app.commands.scan.artifacts"),
    ("amussis.app.commands.scan.artifacts", "emit_scorecard_badge", "amussis.app.commands.scan.artifacts"),
    ("amussis.app.commands.scan.workflow", "prepare_scan_runtime", "amussis.app.commands.scan.workflow"),
    ("amussis.app.commands.scan.workflow", "run_scan_generation", "amussis.app.commands.scan.workflow"),
    ("amussis.app.commands.scan.workflow", "merge_scan_results", "amussis.app.commands.scan.workflow"),
    ("amussis.app.commands.next.output", "serialize_item", "amussis.app.commands.next.output"),
    ("amussis.app.commands.next.output", "build_query_payload", "amussis.app.commands.next.output"),
    ("amussis.app.commands.next.render_support", "render_queue_header", "amussis.app.commands.next.render_support"),
    ("amussis.intelligence.review.batch.merge", "merge_batch_results", "amussis.intelligence.review.batch.merge"),
    ("amussis.app.commands.review.batch.execution", "BatchRunDeps", "amussis.app.commands.review.batch.execution"),
    ("amussis.app.commands.review.importing.cmd", "do_import", "amussis.app.commands.review.importing.cmd"),
    ("amussis.app.commands.review.importing.helpers", "load_import_issues_data", "amussis.app.commands.review.importing.helpers"),
    ("amussis.app.commands.review.prepare", "do_prepare", "amussis.app.commands.review.prepare"),
    ("amussis.app.commands.runner.codex_batch", "run_codex_batch", "amussis.app.commands.runner.codex_batch"),
    ("amussis.app.commands.review.runtime.setup", "setup_lang", "amussis.app.commands.review.runtime.setup"),
    ("amussis.app.commands.status.cmd", "cmd_status", "amussis.app.commands.status.cmd"),
    # Deliberate re-export: `status.render` forwards the table renderer.
    ("amussis.app.commands.status.render", "show_tier_progress_table", "amussis.app.commands.status.render_io"),
    ("amussis.app.commands.status.summary", "score_summary_lines", "amussis.app.commands.status.summary"),
    ("amussis.app.commands.scan.reporting.presentation", "show_score_model_breakdown", "amussis.app.commands.scan.reporting.presentation"),
    ("amussis.app.commands.scan.reporting.presentation", "show_detector_progress", "amussis.app.commands.scan.reporting.presentation"),
    ("amussis.app.commands.scan.reporting.subjective", "subjective_rerun_command", "amussis.app.commands.scan.reporting.subjective"),
    ("amussis.app.commands.scan.reporting.subjective", "subjective_integrity_followup", "amussis.app.commands.scan.reporting.subjective"),
    ("amussis.app.commands.scan.reporting.subjective", "build_subjective_followup", "amussis.app.commands.scan.reporting.subjective"),
)

ENGINE_ENTRY_POINTS = (
    ("amussis.engine._state.persistence", "load_state", "amussis.engine._state.persistence"),
    ("amussis.engine._state.persistence", "save_state", "amussis.engine._state.persistence"),
    ("amussis.engine._state.resolution", "match_issues", "amussis.engine._state.resolution"),
    ("amussis.engine._state.resolution", "resolve_issues", "amussis.engine._state.resolution"),
    ("amussis.engine._state.noise", "resolve_issue_noise_budget", "amussis.engine._state.noise"),
    ("amussis.engine._state.noise", "resolve_issue_noise_global_budget", "amussis.engine._state.noise"),
    ("amussis.engine._state.noise", "resolve_issue_noise_settings", "amussis.engine._state.noise"),
    ("amussis.languages.python.detectors.private_imports", "detect_private_imports", "amussis.languages.python.detectors.private_imports"),
    ("amussis.languages.python.detectors.private_imports", "_is_dunder", "amussis.languages.python.detectors.private_imports"),
    ("amussis.languages.python.detectors.smells_ast._dispatch", "detect_ast_smells", "amussis.languages.python.detectors.smells_ast._dispatch"),
    ("amussis.languages.python.detectors.smells_ast._helpers", "_looks_like_path_var", "amussis.languages.python.detectors.smells_ast._helpers"),
    ("amussis.languages.python.detectors.smells_ast._source_detectors", "detect_duplicate_constants", "amussis.languages.python.detectors.smells_ast._source_detectors"),
    ("amussis.languages.python.detectors.smells_ast._source_detectors", "detect_vestigial_parameter", "amussis.languages.python.detectors.smells_ast._source_detectors"),
    ("amussis.languages.python.detectors.smells_ast._tree_context_paths", "_detect_hardcoded_path_sep", "amussis.languages.python.detectors.smells_ast._tree_context_paths"),
    # The split modules re-export the shared implementation; that ownership is
    # the property being pinned.
    ("amussis.languages.python.detectors.smells_ast._tree_quality_detectors", "_detect_optional_param_sprawl", "amussis.languages.python.detectors.smells_ast._tree_quality_detectors_types"),
    ("amussis.languages.python.detectors.smells_ast._tree_quality_detectors_types", "_detect_optional_param_sprawl", "amussis.languages.python.detectors.smells_ast._tree_quality_detectors_types"),
    ("amussis.languages.python.detectors.smells_ast._tree_safety_detectors", "_detect_silent_except", "amussis.languages.python.detectors.smells_ast._tree_safety_detectors_runtime"),
    ("amussis.languages.python.detectors.smells_ast._tree_safety_detectors_runtime", "_detect_silent_except", "amussis.languages.python.detectors.smells_ast._tree_safety_detectors_runtime"),
    ("amussis.languages.python.extractors_classes", "extract_py_classes", "amussis.languages.python.extractors_classes"),
    ("amussis.languages.python.extractors_shared", "extract_py_params", "amussis.languages.python.extractors_shared"),
    ("amussis.languages.python.phases_quality", "phase_smells", "amussis.languages.python.phases_quality"),
    ("amussis.languages.python.phases_quality", "phase_dict_keys", "amussis.languages.python.phases_quality"),
    ("amussis.languages.typescript.detectors.smells.detector_safety", "_detect_swallowed_errors", "amussis.languages.typescript.detectors.smells.detector_safety"),
    ("amussis.languages.typescript.detectors.deps.runtime", "build_dynamic_import_targets", "amussis.languages.typescript.detectors.deps.runtime"),
    ("amussis.languages.typescript.extractors_components", "extract_ts_components", "amussis.languages.typescript.extractors_components"),
)

LANG_ENTRY_POINTS = (
    ("amussis.languages", "register_lang", "amussis.languages"),
    ("amussis.languages", "available_langs", "amussis.languages._framework.registry.resolution"),
    ("amussis.languages._framework.registry.discovery", "load_all", "amussis.languages._framework.registry.discovery"),
    ("amussis.languages._framework.registry.discovery", "raise_load_errors", "amussis.languages._framework.registry.discovery"),
    ("amussis.languages._framework.registry.resolution", "make_lang_config", "amussis.languages._framework.registry.resolution"),
    ("amussis.languages._framework.registry.resolution", "get_lang", "amussis.languages._framework.registry.resolution"),
    ("amussis.languages._framework.registry.resolution", "auto_detect_lang", "amussis.languages._framework.registry.resolution"),
    ("amussis.languages.csharp.extractors", "find_csharp_files", "amussis.languages.csharp.extractors"),
    ("amussis.languages.csharp.extractors", "extract_csharp_functions", "amussis.languages.csharp.extractors"),
    ("amussis.languages.csharp.extractors_classes", "extract_csharp_classes", "amussis.languages.csharp.extractors_classes"),
    ("amussis.languages.dart.commands", "get_detect_commands", "amussis.languages.dart.commands"),
    ("amussis.languages.dart.extractors", "find_dart_files", "amussis.languages.dart.extractors"),
    ("amussis.languages.dart.extractors", "extract_functions", "amussis.languages.dart.extractors"),
    ("amussis.languages.dart.review", "module_patterns", "amussis.languages.dart.review"),
    ("amussis.languages.dart.review", "api_surface", "amussis.languages.dart.review"),
    ("amussis.languages.gdscript.commands", "get_detect_commands", "amussis.languages.gdscript.commands"),
    ("amussis.languages.gdscript.extractors", "find_gdscript_files", "amussis.languages.gdscript.extractors"),
    ("amussis.languages.gdscript.extractors", "extract_functions", "amussis.languages.gdscript.extractors"),
    ("amussis.languages.gdscript.review", "module_patterns", "amussis.languages.gdscript.review"),
    ("amussis.languages.gdscript.review", "api_surface", "amussis.languages.gdscript.review"),
)

INTELLIGENCE_ENTRY_POINTS = (
    ("amussis.intelligence.review.prepare_batches_builders", "build_investigation_batches", "amussis.intelligence.review.prepare_batches_builders"),
    ("amussis.intelligence.review._context.structure", "compute_structure_context", "amussis.intelligence.review._context.structure"),
    ("amussis.intelligence.review.dimensions.validation", "parse_dimensions_payload", "amussis.intelligence.review.dimensions.validation"),
    ("amussis.intelligence.integrity", "subjective_review_open_breakdown", "amussis.intelligence.integrity"),
    # `draw` composes the two panels; only the right panel is defined there.
    ("amussis.app.output.scorecard_parts.draw", "draw_left_panel", "amussis.app.output.scorecard_parts.left_panel"),
    ("amussis.app.output.scorecard_parts.draw", "draw_right_panel", "amussis.app.output.scorecard_parts.draw"),
    ("amussis.app.output.scorecard_parts.draw", "draw_ornament", "amussis.app.output.scorecard_parts.ornaments"),
    ("amussis.app.output.scorecard_parts.left_panel", "draw_left_panel", "amussis.app.output.scorecard_parts.left_panel"),
    ("amussis.app.output.scorecard_parts.ornaments", "draw_ornament", "amussis.app.output.scorecard_parts.ornaments"),
    ("amussis.app.output._viz_cmd_context", "load_cmd_context", "amussis.app.output._viz_cmd_context"),
    ("amussis.app.output.tree_text", "_aggregate", "amussis.app.output.tree_text"),
)

ENTRY_POINTS = (
    COMMAND_ENTRY_POINTS
    + ENGINE_ENTRY_POINTS
    + LANG_ENTRY_POINTS
    + INTELLIGENCE_ENTRY_POINTS
)


@pytest.mark.parametrize("module_path,attr_name,defining_module", ENTRY_POINTS)
def test_public_entry_points_resolve_to_their_defining_module(
    module_path, attr_name, defining_module
):
    """The module still exposes the entry point, and it is the real object.

    Fails on removal, on a non-callable replacement, and on a re-export that
    drifts to a different definer. `callable()` failed only on the first.
    """
    module = importlib.import_module(module_path)

    assert hasattr(module, attr_name), f"{module_path} no longer exports {attr_name}"
    entry = getattr(module, attr_name)
    assert entry.__module__ == defining_module, (
        f"{module_path}.{attr_name} is defined in {entry.__module__}, "
        f"expected {defining_module}"
    )


def test_smoke_parser():
    """Parser and CLI support modules."""
    parser = cli_parser.create_parser(langs=["python"], detector_names=["unused"])
    commands = next(
        action.choices for action in parser._actions if action.dest == "command"
    )
    assert "scan" in commands

    subparsers = argparse.ArgumentParser().add_subparsers()
    cli_parser_groups._add_scan_parser(subparsers)
    assert "scan" in subparsers.choices


def test_smoke_planning():
    """Planning modules: common, scan, select."""
    subjective = DetectorPhase("Subjective review", lambda *_a: ([], {}))
    mechanical = DetectorPhase("Unused imports", lambda *_a: ([], {}))
    assert plan_common.is_subjective_phase(subjective) is True
    assert plan_common.is_subjective_phase(mechanical) is False


def test_smoke_commands():
    """App command modules: config, plan, move, scan, next, review, status.

    The entry points themselves are pinned by
    ``test_public_entry_points_resolve_to_their_defining_module``; what is left
    here is the registry and runtime wiring those commands depend on.
    """
    handlers = cmd_registry.get_command_handlers()
    assert "scan" in handlers
    assert "status" in handlers
    assert "next" in handlers
    assert "plan" in handlers

    runtime = runtime_state.current_runtime_context()
    assert isinstance(runtime.exclusions, tuple)
    assert isinstance(runtime.source_file_cache.max_entries, int)
    runtime.cache_enabled = True
    assert runtime.cache_enabled
    runtime.cache_enabled = False


def test_smoke_engine():
    """Engine modules: state internals, python detectors.

    Entry points are pinned by
    ``test_public_entry_points_resolve_to_their_defining_module``.
    """
    assert private_imports._is_dunder("__all__") is True
    assert isinstance(py_phases.PY_ENTRY_PATTERNS, list)
    assert isinstance(py_phases.PY_COMPLEXITY_SIGNALS, list)
    assert isinstance(py_phases.PY_GOD_RULES, list)


def test_work_queue_split_modules_have_direct_behavior(monkeypatch):
    items = [{"id": "issue::1", "kind": "issue"}]
    monkeypatch.setattr(
        work_queue_finalize_mod,
        "enrich_with_impact",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        work_queue_finalize_mod,
        "item_sort_key",
        lambda item: item["id"],
    )
    monkeypatch.setattr(
        work_queue_finalize_mod,
        "item_explain",
        lambda item: f"why:{item['id']}",
    )
    monkeypatch.setattr(
        work_queue_finalize_mod,
        "group_queue_items",
        lambda grouped_items, _mode: {"item": list(grouped_items)},
    )
    result = work_queue_finalize_mod.finalize_queue(
        items,
        state={"dimension_scores": {}},
        plan=None,
        opts=QueueBuildOptions(explain=True),
    )
    assert result["items"][0]["explain"] == "why:issue::1"
    assert result["grouped"]["item"][0]["id"] == "issue::1"

    opts = QueueBuildOptions(
        status="open",
        subjective_threshold="oops",
        context=SimpleNamespace(plan={"queue": []}, target_strict="oops"),
    )
    plan, scan_path, status, threshold = work_queue_inputs_mod.resolve_queue_inputs(
        opts,
        {"scan_path": "src"},
    )
    assert plan == {"queue": []}
    assert scan_path == "src"
    assert status == "open"
    assert threshold == 100.0

    monkeypatch.setattr(
        work_queue_inputs_mod,
        "build_subjective_items",
        lambda *_a, **_k: [
            {
                "id": "subjective::x",
                "kind": "subjective_dimension",
                "summary": "X",
            }
        ],
    )
    gathered = work_queue_inputs_mod.gather_subjective_items({}, opts, 50.0)
    assert gathered[0]["id"] == "subjective::x"

    snapshot = SimpleNamespace(
        backlog_items=[{"id": "backlog::1", "kind": "issue"}],
        execution_items=[{"id": "exec::1", "kind": "issue"}],
        plan_tracks_work=True,
    )
    monkeypatch.setattr(
        work_queue_selection_mod,
        "build_queue_snapshot",
        lambda *_a, **_k: snapshot,
    )
    selected = work_queue_selection_mod.select_queue_items(
        {},
        opts=QueueBuildOptions(),
        plan=None,
        scan_path=".",
        status="open",
        threshold=95.0,
        visibility=QueueVisibility.BACKLOG,
    )
    assert selected == [{"id": "backlog::1", "kind": "issue"}]

    # A plan that tracks nothing must fall back to the execution partition;
    # a plan that tracks work must not, or the execution head is duplicated.
    empty_backlog = SimpleNamespace(
        backlog_items=(),
        execution_items=[{"id": "exec::1", "kind": "issue"}],
        plan_tracks_work=False,
    )
    monkeypatch.setattr(
        work_queue_selection_mod,
        "build_queue_snapshot",
        lambda *_a, **_k: empty_backlog,
    )
    assert work_queue_selection_mod.select_queue_items(
        {},
        opts=QueueBuildOptions(),
        plan=None,
        scan_path=".",
        status="open",
        threshold=95.0,
        visibility=QueueVisibility.BACKLOG,
    ) == [{"id": "exec::1", "kind": "issue"}]

    empty_backlog.plan_tracks_work = True
    assert work_queue_selection_mod.select_queue_items(
        {},
        opts=QueueBuildOptions(),
        plan=None,
        scan_path=".",
        status="open",
        threshold=95.0,
        visibility=QueueVisibility.BACKLOG,
    ) == []


def test_smoke_lang_plugins(tmp_path):
    """Language plugin modules: package, discovery, resolution, per-lang.

    Entry points are pinned by
    ``test_public_entry_points_resolve_to_their_defining_module``; the rest of
    this test exercises the per-plugin move/review/phase behaviour.
    """
    # csharp
    assert isinstance(csharp_move.VERIFY_HINT, str)
    assert "dotnet build" in csharp_move.VERIFY_HINT
    assert csharp_move.find_replacements("a.cs", "b.cs", {}) == {}
    assert csharp_move.find_self_replacements("a.cs", "b.cs", {}) == []
    assert csharp_move.filter_intra_package_importer_changes(
        "a.cs", [("a", "b")], set()
    ) == [("a", "b")]
    assert csharp_move.filter_directory_self_changes("a.cs", [("a", "b")], set()) == [
        ("a", "b")
    ]
    assert isinstance(csharp_review.module_patterns("public class A {}"), list)
    assert csharp_review.api_surface({"A.cs": "public class A {}"}) == {}

    # typescript
    assert isinstance(ts_review.module_patterns("export default function A() {}"), list)
    assert ts_review.api_surface({"a.ts": "export function f() {}"}) == {}

    # dart
    assert isinstance(dart_move.get_verify_hint(), str)
    assert dart_move.find_replacements("a.dart", "b.dart", {}) == {}
    assert dart_move.find_self_replacements("a.dart", "b.dart", {}) == []
    assert set(dart_commands.get_detect_commands()) == {
        "complexity",
        "cycles",
        "deps",
        "dupes",
        "large",
        "orphaned",
    }
    assert isinstance(dart_phases.DART_COMPLEXITY_SIGNALS, list)
    assert isinstance(dart_review.HOLISTIC_REVIEW_DIMENSIONS, list)
    assert dart_review.api_surface({"a.dart": "class A {}"})["public_types"] == ["A"]

    # gdscript
    assert isinstance(gdscript_move.get_verify_hint(), str)
    assert gdscript_move.find_replacements("a.gd", "b.gd", {}) == {}
    assert gdscript_move.find_self_replacements("a.gd", "b.gd", {}) == []
    assert set(gdscript_commands.get_detect_commands()) == {
        "complexity",
        "cycles",
        "deps",
        "dupes",
        "large",
        "orphaned",
    }
    assert isinstance(gdscript_phases.GDSCRIPT_COMPLEXITY_SIGNALS, list)
    assert isinstance(gdscript_review.HOLISTIC_REVIEW_DIMENSIONS, list)

    # Both plugins' structural/coupling phases must run against a real lang
    # object; `callable()` could not tell a wired phase from a stub that raises.
    for plugin_name, phases_mod, extension, body in (
        ("dart", dart_phases, ".dart", "void main() {}\n"),
        ("gdscript", gdscript_phases, ".gd", "extends Node\n"),
    ):
        project = tmp_path / plugin_name
        project.mkdir()
        (project / f"main{extension}").write_text(body, encoding="utf-8")
        lang = make_lang_run(get_lang(plugin_name))

        for phase_name in ("phase_structural", "phase_coupling"):
            issues, potentials = getattr(phases_mod, phase_name)(project, lang)
            assert issues == [], f"{plugin_name}.{phase_name}"
            assert isinstance(potentials, dict), f"{plugin_name}.{phase_name}"


def test_rust_move_smells_and_shared_helpers_have_direct_coverage(monkeypatch, tmp_path):
    assert rust_move_mod.VERIFY_HINT == "cargo check"
    assert rust_move_mod.find_replacements("src/lib.rs", "src/new.rs", {}) == {}
    assert rust_move_mod.find_self_replacements("src/lib.rs", "src/new.rs", {}) == []
    assert rust_move_mod.filter_intra_package_importer_changes(
        "src/lib.rs",
        [("old", "new")],
        {"src/lib.rs"},
    ) == [("old", "new")]

    monkeypatch.setattr(
        rust_phases_smells_mod,
        "detect_smells",
        lambda _path: (
            [
                {
                    "id": "allow_attr",
                    "label": "Allow attr",
                    "severity": "medium",
                    "matches": [
                        {
                            "file": "src/lib.rs",
                            "line": 3,
                            "content": "#[allow(dead_code)]",
                        }
                    ],
                }
            ],
            4,
        ),
    )
    monkeypatch.setattr(
        rust_phases_smells_mod,
        "normalize_smell_entries",
        lambda entries: [
            SimpleNamespace(to_mapping=lambda entry=entry: entry) for entry in entries
        ],
    )
    monkeypatch.setattr(
        rust_phases_smells_mod,
        "make_smell_issues",
        lambda entries, _log: [{"detector": "smells", "entries": entries}],
    )
    issues, potentials = rust_phases_smells_mod.phase_smells(
        Path("."),
        SimpleNamespace(zone_map=None),
    )
    assert issues[0]["detector"] == "smells"
    assert potentials == {"smells": 4}

    manifest = tmp_path / "Cargo.toml"
    manifest.write_text(
        """
[package]
name = "demo"
version = "0.1.0"

[features]
serde = []

[dependencies]
tokio = { version = "1", optional = true }
""".strip()
        + "\n"
    )
    assert rust_shared_mod._declared_features(manifest) == {"serde", "tokio"}

    public_fns = rust_shared_mod._iter_public_functions(
        "#[inline]\npub fn run(&self, value: i32) -> i32 {\n    value + 1\n}\n"
    )
    assert public_fns[0].name == "run"
    assert rust_shared_mod._receiver_from_signature(public_fns[0].signature) == "&self"

    public_types = rust_shared_mod._iter_public_types(
        "pub struct Widget {\n    pub value: i32,\n}\n"
    )
    assert public_types[0].name == "Widget"


def test_typescript_split_smell_helpers_have_direct_coverage():
    lines = [
        "function demo() {",
        "  const text = '{ok}';",
        "  if (ready) {",
        "    return value;",
        "  }",
        "}",
    ]
    assert ts_smell_helpers_mod._track_brace_body(lines, 0) == 5
    body = ts_smell_helpers_mod._extract_block_body("if (ok) { keep(); }", 8)
    assert body == " keep(); "
    masked = ts_smell_helpers_mod._code_text('const x = "message"; // hi')
    assert "message" not in masked

    assert ts_smell_helpers_mod._scan_template_content("x`${a}`", 1, 0)[1] is True
    assert ts_smell_helpers_mod._scan_code_line("/* open comment") == (True, False, 0)
    states = ts_smell_helpers_mod._build_ts_line_state(
        [
            "const a = 1;",
            "/* block",
            "still block",
            "end */",
            "const tpl = `",
            "value",
            "`;",
        ]
    )
    assert states[2] == "block_comment"
    assert states[5] == "template_literal"


def test_smoke_intelligence():
    """Intelligence modules: review dimensions, context, prepare, integrity.

    Entry points are pinned by
    ``test_public_entry_points_resolve_to_their_defining_module``; the calls
    below pin what they compute.
    """
    assert isinstance(review_dimensions_holistic.DIMENSIONS, list)
    assert "cross_module_architecture" in review_dimensions_holistic.DIMENSIONS

    structure = review_context_structure.compute_structure_context(
        {}, SimpleNamespace(dep_graph={})
    )
    assert structure == {"directory_profiles": {}}

    # A malformed payload must be rejected; a stub would silently accept it.
    with pytest.raises(ValueError, match="missing="):
        review_dimensions_validation.parse_dimensions_payload({}, context_prefix="ctx")

    assert subjective_review_integrity.subjective_review_open_breakdown({}) == (
        0,
        {},
        {},
    )
    assert tree_text_mod._aggregate(
        {
            "name": "root",
            "children": [{"name": "a", "value": 2}, {"name": "b", "value": 3}],
        }
    ) == {"files": 2, "loc": 0, "issues": 0, "max_coupling": 0}


# ---------------------------------------------------------------------------
# Behavioral tests for key functions (beyond assert callable)
# ---------------------------------------------------------------------------


def test_noise_budget_defaults():
    """resolve_issue_noise_budget returns default for None config."""
    assert noise.resolve_issue_noise_budget(None) == 10
    assert noise.resolve_issue_noise_budget({}) == 10


def test_noise_budget_from_config():
    """resolve_issue_noise_budget reads the config value."""
    assert noise.resolve_issue_noise_budget({"issue_noise_budget": 5}) == 5
    assert noise.resolve_issue_noise_budget({"issue_noise_budget": 0}) == 0


def test_noise_settings_invalid_config():
    """resolve_issue_noise_settings returns warning for invalid values."""
    per, glob, warning = noise.resolve_issue_noise_settings(
        {"issue_noise_budget": "bad"}
    )
    assert per == 10  # default
    assert warning is not None
    assert "Invalid" in warning


def test_serialize_item_minimal():
    """serialize_item extracts expected fields from a minimal item dict."""
    item = {
        "id": "smells::foo.py::1",
        "kind": "issue",
        "tier": 2,
        "confidence": "high",
        "detector": "smells",
        "file": "foo.py",
        "summary": "Unused import",
        "status": "open",
    }
    result = next_output.serialize_item(item)
    assert result["id"] == "smells::foo.py::1"
    assert result["kind"] == "issue"
    assert result["confidence"] == "high"
    assert result["detector"] == "smells"
    assert result["file"] == "foo.py"
    assert "explain" not in result
    # Non-workflow items omit blocked_by/is_blocked
    assert "blocked_by" not in result
    assert "is_blocked" not in result


def test_serialize_item_includes_blocked_by_for_workflow_stage():
    """serialize_item includes blocked_by and is_blocked for workflow_stage items."""
    item = {
        "id": "triage::reflect",
        "kind": "workflow_stage",
        "confidence": "high",
        "detector": "triage",
        "file": ".",
        "summary": "Planning: reflect",
        "status": "open",
        "blocked_by": ["triage::observe"],
        "is_blocked": True,
    }
    result = next_output.serialize_item(item)
    assert result["blocked_by"] == ["triage::observe"]
    assert result["is_blocked"] is True


def test_serialize_item_omits_blocked_by_when_empty():
    """serialize_item omits blocked_by/is_blocked when not blocked."""
    item = {
        "id": "triage::observe",
        "kind": "workflow_stage",
        "confidence": "high",
        "detector": "triage",
        "file": ".",
        "summary": "Planning: observe",
        "status": "open",
        "blocked_by": [],
        "is_blocked": False,
    }
    result = next_output.serialize_item(item)
    assert "blocked_by" not in result
    assert "is_blocked" not in result


def test_serialize_cluster_item_caps_member_payload():
    """Cluster serialization should cap nested members and strip heavy metadata."""
    sibling_ids = [f"security::src/f{i}.py::B101::{i}" for i in range(80)]
    members = [
        {
            "id": f"security::src/f{i}.py::B101::{i}",
            "kind": "issue",
            "confidence": "high",
            "detector": "security",
            "file": f"src/f{i}.py",
            "summary": "Security issue",
            "status": "open",
            "primary_command": "amussis plan resolve ...",
            "plan_cluster": {
                "name": "auto/security",
                "sibling_ids": sibling_ids,
            },
        }
        for i in range(80)
    ]
    cluster = {
        "id": "auto/security",
        "kind": "cluster",
        "action_type": "refactor",
        "summary": "Fix security issues",
        "member_count": len(members),
        "members": members,
        "cluster_name": "auto/security",
        "cluster_auto": True,
        "detector": "security",
        "primary_command": "amussis next --cluster auto/security --count 10",
    }

    result = next_output.serialize_item(cluster)
    assert result["kind"] == "cluster"
    assert result["member_count"] == 80
    assert len(result["members"]) == 25
    assert result["members_truncated"] is True
    assert result["members_sample_limit"] == 25
    assert "plan_cluster" not in result["members"][0]


def test_build_query_payload_structure():
    """build_query_payload returns well-formed dict with queue metadata."""
    items = [{"id": "f1", "kind": "issue", "tier": 1}]
    queue = {"tier_counts": {1: 1}, "total": 1}
    payload = next_output.build_query_payload(
        queue, items, command="next", narrative=None
    )
    assert payload["command"] == "next"
    assert len(payload["items"]) == 1
    assert payload["queue"]["total"] == 1
    assert payload["queue"]["mode"] == "execution"
    assert payload["narrative"] is None


def test_render_markdown_for_backlog_uses_backlog_heading():
    text = next_output.render_markdown_for_command([], command="backlog")
    assert "# Amussis Backlog" in text


def test_private_imports_is_dunder():
    """_is_dunder correctly identifies dunder names."""
    assert private_imports._is_dunder("__all__") is True
    assert private_imports._is_dunder("__init__") is True
    assert private_imports._is_dunder("_private") is False
    assert private_imports._is_dunder("public") is False


def test_command_registry_has_core_commands():
    """get_command_handlers maps each core command to its command module."""
    handlers = cmd_registry.get_command_handlers()
    for cmd in ("scan", "status", "next", "plan"):
        assert cmd in handlers, f"Missing command handler: {cmd}"
        # A stub would also be callable; the handler must come from the
        # command module that owns that verb.
        assert handlers[cmd].__module__ == f"amussis.app.commands.{cmd}", cmd
