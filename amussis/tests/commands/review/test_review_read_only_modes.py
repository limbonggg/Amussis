"""Review modes that promise no state change must load state read-only.

``review --coverage`` documents that it never writes state, and the dry-run
previews of ``--import`` and ``--merge`` say the same. Loading their runtime
write-capably consolidates a legacy sibling layout before the report prints,
so the promise is false for exactly the projects that need the report most.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.cli as cli_mod
from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import read_only_mode
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.engine._plan.schema import empty_plan
from amussis.engine.state_api import load_state_read_only
from amussis.tests._cli_harness import invoke_cli


def _review_args(**flags: object) -> SimpleNamespace:
    return SimpleNamespace(command="review", **flags)


@pytest.mark.parametrize(
    "flags",
    [
        {"validate_import_file": "issues.json"},
        {"coverage": True},
        {"merge": True, "dry_run": True},
        {"import_file": "issues.json", "dry_run": True},
    ],
)
def test_read_only_mode_covers_reporting_review_modes(
    flags: dict[str, object]
) -> None:
    assert read_only_mode(_review_args(**flags)) is True


@pytest.mark.parametrize(
    "flags",
    [
        {"merge": True},
        {"import_file": "issues.json"},
        {"merge": True, "dry_run": False},
    ],
)
def test_read_only_mode_leaves_writing_review_modes_alone(
    flags: dict[str, object]
) -> None:
    assert read_only_mode(_review_args(**flags)) is False


def test_read_only_mode_covers_the_pure_views_and_leaves_scan_writing() -> None:
    assert read_only_mode(SimpleNamespace(command="scan")) is False
    for command in ("status", "trend", "gate"):
        assert read_only_mode(SimpleNamespace(command=command)) is True, command


def _pending_sibling_project(root: Path) -> Path:
    """Lay out a scanned project whose per-language state is unconsolidated."""
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = state_mod.empty_state()
    state["scan_count"] = 1
    state["last_scan"] = "2026-12-01T00:00:00+00:00"
    sibling = state_dir / "state-python.json"
    sibling.write_text(json.dumps(state), encoding="utf-8")
    (root / "main.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (root / "issues.json").write_text("{}", encoding="utf-8")
    return sibling


@pytest.mark.parametrize(
    "argv",
    [
        ["review", "--coverage"],
        ["review", "--merge", "--dry-run"],
        ["review", "--import", "issues.json", "--dry-run"],
    ],
)
def test_reporting_review_mode_refuses_pending_consolidation_without_writing(
    monkeypatch, capsys, tmp_path: Path, argv: list[str]
) -> None:
    sibling = _pending_sibling_project(tmp_path)
    before = sibling.read_bytes()

    code, out, err = invoke_cli(monkeypatch, capsys, tmp_path, argv)

    assert code == 3, out + err
    assert "pending consolidation" in err
    state_dir = tmp_path / ".amussis"
    assert not (state_dir / "state.json").exists()
    assert not (state_dir / "state-python.json.bak").exists()
    assert sibling.read_bytes() == before


_READ_ONLY_REVIEW_ARGV = (
    ["review", "--coverage"],
    ["review", "--merge", "--dry-run"],
    ["review", "--import", "issues.json", "--dry-run"],
    ["review", "--validate-import", "issues.json"],
)


@pytest.mark.parametrize("argv", _READ_ONLY_REVIEW_ARGV)
def test_read_only_review_mode_keeps_the_saved_subpath_scan_scope(
    monkeypatch, tmp_path: Path, argv: list[str]
) -> None:
    """A polyglot root must not hijack the scope a subpath scan recorded."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "pyproject.toml").write_text(
        '[project]\nname = "api"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (backend / "main.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"name": "web"}', encoding="utf-8")
    (tmp_path / "index.ts").write_text("export const a = 1;\n", encoding="utf-8")
    (tmp_path / "issues.json").write_text('{"issues": []}', encoding="utf-8")
    state = state_mod.empty_state()
    state["scan_metadata"] = {
        "python": {
            "scan_path": "backend",
            "scan_count": 1,
            "last_scan": "2026-12-01T00:00:00+00:00",
        }
    }
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
    monkeypatch.setattr(cli_mod, "get_project_root", lambda: tmp_path)
    args = cli_mod.create_parser().parse_args(argv)
    cli_mod._resolve_default_path(args)

    assert Path(args.path).resolve() == backend.resolve()
    assert resolve_lang(args).name == "python"


def _write_repairable_state(root: Path) -> Path:
    """State a current-version loader normalizes by replacing a bad container."""
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = state_mod.empty_state()
    state["scan_metadata"] = {
        "python": {
            "scan_path": None,
            "scan_count": 1,
            "last_scan": "2026-12-01T00:00:00+00:00",
        }
    }
    state["review_cache"] = []
    plan = empty_plan()
    plan["clusters"] = {"c1": {"issue_ids": "not-a-list"}}
    state["plan"] = plan
    state_file = state_dir / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    (root / "main.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (root / "issues.json").write_text('{"issues": []}', encoding="utf-8")
    return state_file


def _state_files_without_progression(root: Path) -> dict[str, bytes]:
    return {
        path.name: path.read_bytes()
        for path in sorted((root / ".amussis").iterdir())
        if not path.name.startswith("progression.jsonl")
    }


@pytest.mark.parametrize(
    "argv",
    [
        ["review", "--import", "issues.json", "--dry-run"],
        ["review", "--coverage"],
        ["review", "--merge", "--dry-run"],
    ],
)
def test_read_only_review_mode_preserves_no_repair_copies(
    monkeypatch, capsys, tmp_path: Path, argv: list[str]
) -> None:
    """A repairable state or plan gets normalized in memory, never on disk."""
    _write_repairable_state(tmp_path)
    before = _state_files_without_progression(tmp_path)

    code, out, err = invoke_cli(monkeypatch, capsys, tmp_path, argv)

    assert code == 0, out + err
    assert _state_files_without_progression(tmp_path) == before
    assert not (tmp_path / ".amussis" / "state.json.corrupted").exists()


def test_read_only_review_does_not_migrate_embedded_state_config(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    """Plugin trust must not create config.json in a no-write review mode."""
    state_file = _write_repairable_state(tmp_path)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["config"] = {"target_strict_score": 90}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    plugin_dir = tmp_path / ".amussis" / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "untrusted.py").write_text(
        "raise RuntimeError('untrusted plugin executed')\n", encoding="utf-8"
    )

    code, out, err = invoke_cli(monkeypatch, capsys, tmp_path, ["review", "--coverage"])

    assert code == 0, out + err
    assert not (tmp_path / ".amussis" / "config.json").exists()


def test_read_only_state_load_folds_legacy_plan_in_memory(tmp_path: Path) -> None:
    """Legacy sibling plan content must survive without a state rewrite."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state = state_mod.empty_state()
    state.pop("plan")
    issue_id = "python::main.py::unused"
    work_items = {issue_id: {"id": issue_id}}
    state["work_items"] = work_items
    state["issues"] = work_items
    state_file = state_dir / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    legacy_plan = empty_plan()
    legacy_plan["clusters"] = {"c1": {"issue_ids": [issue_id]}}
    legacy_plan["queue_order"] = [issue_id]
    (state_dir / "plan.json").write_text(json.dumps(legacy_plan), encoding="utf-8")
    before = {
        path.name: path.read_bytes() for path in sorted(state_dir.iterdir())
    }

    loaded = load_state_read_only(state_file)

    assert loaded["plan"]["clusters"]["c1"]["issue_ids"] == [issue_id]
    assert loaded["plan"]["queue_order"] == [issue_id]
    assert {
        path.name: path.read_bytes() for path in sorted(state_dir.iterdir())
    } == before


@pytest.mark.parametrize("include_state", [True, False])
def test_read_only_state_load_repairs_saved_legacy_plan_without_sidecars(
    tmp_path: Path, include_state: bool
) -> None:
    """A repairable saved/legacy plan loaded via _saved_plan_load_status keeps .amussis byte-identical."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_file = state_dir / "state.json"
    if include_state:
        state = state_mod.empty_state()
        # Leaving the embedded plan absent makes the saved/legacy plan.json the
        # source _saved_plan_load_status resolves.
        state.pop("plan")
        state_file.write_text(json.dumps(state), encoding="utf-8")
    legacy_plan = empty_plan()
    legacy_plan["clusters"] = {"c1": {"issue_ids": "not-a-list"}}
    (state_dir / "plan.json").write_text(json.dumps(legacy_plan), encoding="utf-8")
    before = {
        path.name: path.read_bytes() for path in sorted(state_dir.iterdir())
    }

    loaded = load_state_read_only(state_file)

    after = {
        path.name: path.read_bytes() for path in sorted(state_dir.iterdir())
    }
    assert after == before
    assert not (state_dir / "plan.json.corrupted").exists()
    assert loaded["plan"]["clusters"]["c1"]["issue_ids"] == []
