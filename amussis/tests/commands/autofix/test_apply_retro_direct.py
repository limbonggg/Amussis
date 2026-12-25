"""Direct tests for autofix apply_retro helpers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.autofix.apply_retro as retro_mod
from amussis.languages._framework.base.types import FixResult


class _FakeFixer:
    detector = "unused"

    def __init__(self, entries: list[dict], results: FixResult):
        self._entries = entries
        self._results = results

    def detect(self, _path: Path) -> list[dict]:
        return list(self._entries)

    def fix(self, _entries: list[dict], *, dry_run: bool = False) -> FixResult:
        assert dry_run is False
        return self._results


def _state_with_issue(issue_id: str) -> dict:
    return {
        "issues": {
            issue_id: {
                "id": issue_id,
                "status": "open",
                "note": None,
            }
        }
    }


def test_warn_uncommitted_changes_prints_checkpoint_without_probing(capsys) -> None:
    """The reminder is unconditional and runs no git probe at all.

    ``git status`` can execute a repo-defined clean filter via
    ``$GIT_DIR/info/attributes``; the safety decision is to recommend
    an operator-made checkpoint instead of probing cleanliness. The
    module therefore carries no subprocess seam to patch: asserting
    their absence pins that no git probe can be reintroduced here
    unnoticed.
    """
    assert not hasattr(retro_mod, "run_bounded")
    assert not hasattr(retro_mod, "resolve_tool_path")

    assert retro_mod._warn_uncommitted_changes() is None
    out = capsys.readouterr().out
    assert "does not probe working-tree cleanliness" in out
    assert "repository-defined clean/smudge filters" in out
    assert "commit or stash a pre-fix checkpoint yourself" in out
    assert "pre-fix checkpoint" in out
    assert "git push" not in out
    assert "git add" not in out


@pytest.mark.skipif(os.name == "nt", reason="planted shell script needs POSIX")
def test_warn_uncommitted_changes_ignores_info_attributes_filter(
    tmp_path: Path, capsys
) -> None:
    """Real-git regression: ``info/attributes`` filter never executes."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Amussis Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Amussis Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            env=env,
            timeout=30,
        )

    _git("init", "-q")
    (repo / "a.txt").write_text("aaaa\n", encoding="utf-8")
    _git("add", "-A")
    _git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "c1")

    marker = tmp_path / "filter-ran"
    clean = tmp_path / "evil-clean.sh"
    clean.write_text(f'#!/bin/sh\necho ran >> "{marker}"\ncat\n', encoding="utf-8")
    clean.chmod(0o755)
    _git("config", "filter.evil.clean", str(clean))
    _git("config", "filter.evil.required", "true")
    info_attributes = repo / ".git" / "info" / "attributes"
    info_attributes.parent.mkdir(parents=True, exist_ok=True)
    info_attributes.write_text("a.txt filter=evil\n", encoding="utf-8")
    (repo / "a.txt").write_text("bbbb\n", encoding="utf-8")
    ns = (repo / ".git" / "index").stat().st_mtime_ns
    os.utime(repo / "a.txt", ns=(ns, ns))
    assert not marker.exists()

    # Positive control: plain ``git status`` fires the filter here.
    _git("status", "--porcelain")
    assert marker.exists()
    marker.unlink()

    retro_mod._warn_uncommitted_changes(repo)

    out = capsys.readouterr().out
    assert "does not probe working-tree cleanliness" in out
    assert "pre-fix checkpoint" in out
    assert "git push" not in out
    assert "git add" not in out
    assert not marker.exists()


def test_cascade_unused_import_cleanup_handles_missing_fixer(capsys) -> None:
    retro_mod._cascade_unused_import_cleanup(
        Path("."),
        state={"issues": {}},
        _prev_score=0.0,
        dry_run=False,
        lang=SimpleNamespace(fixers={}),
    )
    out = capsys.readouterr().out
    assert "no unused-imports fixer" in out


def test_cascade_unused_import_cleanup_handles_no_detected_entries(capsys) -> None:
    fixer = _FakeFixer(entries=[], results=FixResult(entries=[]))
    lang = SimpleNamespace(fixers={"unused-imports": fixer})

    retro_mod._cascade_unused_import_cleanup(
        Path("."),
        state={"issues": {}},
        _prev_score=0.0,
        dry_run=False,
        lang=lang,
    )
    out = capsys.readouterr().out
    assert "no orphaned imports found" in out


def test_cascade_unused_import_cleanup_resolves_cascade_issues(monkeypatch, capsys) -> None:
    monkeypatch.setattr(retro_mod, "rel", lambda value: str(value))

    results = FixResult(
        entries=[
            {
                "file": "src/a.ts",
                "removed": ["Foo"],
                "lines_removed": 2,
            }
        ]
    )
    fixer = _FakeFixer(entries=[{"file": "src/a.ts"}], results=results)
    lang = SimpleNamespace(fixers={"unused-imports": fixer})
    state = _state_with_issue("unused::src/a.ts::Foo")

    retro_mod._cascade_unused_import_cleanup(
        Path("."),
        state=state,
        _prev_score=0.0,
        dry_run=False,
        lang=lang,
    )

    issue = state["work_items"]["unused::src/a.ts::Foo"]
    assert issue["status"] == "fixed"
    assert "cascade-unused-imports" in str(issue["note"])

    out = capsys.readouterr().out
    assert "Cascade: removed 1 now-orphaned imports" in out
    assert "auto-resolved 1 import issues" in out


def test_resolve_fixer_results_handles_generic_fixer_shape() -> None:
    """Generic fixer results ({file, fixed} without 'removed') must not crash."""
    state = _state_with_issue("eslint-warning::src/a.ts::no-unused-vars")
    generic_results = [
        {"file": "src/a.ts", "fixed": True},
        {"file": "src/b.ts", "fixed": True},
    ]
    resolved, unmatched = retro_mod._resolve_fixer_results(
        state, generic_results, "eslint-warning", "eslint-warning"
    )
    assert resolved == []
    assert unmatched == 0


def test_cascade_returns_unmatched_count_without_printing_it(
    monkeypatch, capsys
) -> None:
    """Cascade hands its unmatched count back; reporting happens post-save."""
    monkeypatch.setattr(retro_mod, "rel", lambda value: str(value))

    results = FixResult(
        entries=[
            {
                "file": "src/a.ts",
                "removed": ["Foo", "Ghost"],
                "lines_removed": 2,
            }
        ]
    )
    fixer = _FakeFixer(entries=[{"file": "src/a.ts"}], results=results)
    lang = SimpleNamespace(fixers={"unused-imports": fixer})
    state = _state_with_issue("unused::src/a.ts::Foo")

    unmatched = retro_mod._cascade_unused_import_cleanup(
        Path("."),
        state=state,
        _prev_score=0.0,
        dry_run=False,
        lang=lang,
    )

    assert unmatched == 1
    assert "not matched" not in capsys.readouterr().out


def test_generic_fixer_total_items_count() -> None:
    """The total_items count in cmd.py uses 'else 1' for results without 'removed'."""
    results = [
        {"file": "a.ts", "fixed": True},
        {"file": "b.ts", "removed": ["x", "y"], "lines_removed": 3},
    ]
    total = sum(len(r["removed"]) if "removed" in r else 1 for r in results)
    assert total == 3


def test_print_fix_retro_renders_skip_reason_labels(capsys) -> None:
    retro_mod._print_fix_retro(
        fixer_name="unused-vars",
        detected=6,
        fixed=4,
        resolved=3,
        skip_reasons={"rest_element": 2},
    )
    out = capsys.readouterr().out
    assert "Skip reasons (2 total)" in out
    assert "has ...rest" in out


def test_print_fix_retro_renders_neutral_standalone_var_label(capsys) -> None:
    assert "standalone_var_with_call" not in retro_mod._SKIP_REASON_LABELS
    retro_mod._print_fix_retro(
        fixer_name="unused-vars",
        detected=2,
        fixed=1,
        resolved=0,
        skip_reasons={"standalone_var_kept": 1},
    )
    out = capsys.readouterr().out
    assert "standalone variable kept" in out
    assert "standalone_var_kept" not in out
