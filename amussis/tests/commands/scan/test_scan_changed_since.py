"""Unit and integration tests for ``amussis scan --changed-since <git-ref>``."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import argparse
from pathlib import Path
from types import SimpleNamespace

from amussis.app.commands.scan.changed_since import (
    ChangedSinceDiscoveryError,
    deleted_files_match_available_language,
    filter_issues_to_scoped_files,
    filter_supported_changed_files,
    is_deleted_only_scope,
    resolve_changed_since_files,
)
from amussis.base.discovery.source import find_py_files
from amussis.base.exception_sets import EXIT_BLOCKED
from amussis.base.git_context import (
    GitChangedFilesError,
    list_changed_files_since,
    validate_git_ref,
)
from amussis.base.runtime_state import make_runtime_context, runtime_scope, scoped_files_scope
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.state_io import ensure_state_defaults
from amussis.tests._hermetic_state import child_sandbox_env

_REPO_ROOT = Path(__file__).resolve().parents[4]

_UNTESTED_MODULE = '''"""Untested helper module."""


def _clamp(value: int) -> int:
    if value < 0:
        return 0
    if value > 10:
        return 10
    return value


def compute(value: int) -> int:
    total = _clamp(value)
    result = total * 2
    return result
'''

_GOOD_MODULE = '''"""Good helper module."""


def scale(value: int) -> int:
    """Return a scaled integer."""
    base = value
    if base < 0:
        base = 0
    doubled = base * 2
    adjusted = doubled + 1
    finalized = adjusted
    return finalized
'''

_GOOD_TEST = '''from good import scale


def test_scale() -> None:
    assert scale(2) == 5
'''

_MAIN_MODULE = '''"""Main greeting module."""


def _normalize(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        return "world"
    return cleaned.lower()


def greet(name: str) -> str:
    cleaned = _normalize(name)
    words = cleaned.split()
    joined = " ".join(words)
    return f"Hello, {joined}!"
'''

_MAIN_MODULE_WITH_FINDING = (
    _MAIN_MODULE
    + "\n"
    + "def parse_positive(raw: str) -> int:\n"
    + "    try:\n"
    + "        return int(raw)\n"
    + "    except Exception:\n"
    + "        pass\n"
    + "    return 0\n"
)

_MAIN_TEST = '''from main import greet


def test_greet_name() -> None:
    assert greet("Ada Lovelace") == "Hello, ada lovelace"


def test_greet_blank() -> None:
    assert greet("   ") == "Hello, world"
'''

_UNTOUCHED_MODULE = '''"""Untouched module with an open finding."""


def parse_text(value: str) -> str:
    try:
        cleaned = value.strip()
        if not cleaned:
            return ""
        return cleaned
    except Exception:
        pass
    return ""
'''

_UNTOUCHED_TEST = '''from untouched import parse_text


def test_parse_text() -> None:
    assert parse_text(" x ") == "x"
'''


def _git_env(repo: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(repo),
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Amussis Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Amussis Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        env=_git_env(repo),
    )
    return result


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")


class TestGitChangedFilesHelper(unittest.TestCase):
    """Hardened read-only git diff helper and ref validation."""

    def test_validate_git_ref_rejects_option_injection_and_empty(self) -> None:
        for bad in ("", "   ", "-", "--evil", "--bad-flag", "-n", "--output=/tmp/x", "HEAD\x00", "HEAD\nfoo"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_git_ref(bad)

    def test_list_changed_files_since_rejects_option_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                list_changed_files_since(Path(tmp), "--evil")

    def test_list_changed_files_since_raises_on_invalid_ref_or_non_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(GitChangedFilesError):
                list_changed_files_since(root, "HEAD~1")
            _init_repo(root)
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            _git(root, "add", "a.py")
            _git(root, "commit", "-m", "init")
            with self.assertRaises(GitChangedFilesError):
                list_changed_files_since(root, "nonexistent-ref-xyz")

    def test_list_changed_files_since_returns_committed_and_working_tree_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "b.py").write_text("y = 1\n", encoding="utf-8")
            _git(root, "add", "a.py", "b.py")
            _git(root, "commit", "-m", "init")

            (root / "b.py").write_text("y = 2\n", encoding="utf-8")
            _git(root, "add", "b.py")
            _git(root, "commit", "-m", "edit b")

            self.assertEqual(list_changed_files_since(root, "HEAD~1"), ["b.py"])
            self.assertEqual(list_changed_files_since(root, "HEAD"), [])

            # Tracked unstaged modification vs HEAD is also included.
            (root / "a.py").write_text("x = 2\n", encoding="utf-8")
            self.assertEqual(list_changed_files_since(root, "HEAD"), ["a.py"])
            self.assertEqual(list_changed_files_since(root, "HEAD~1"), ["a.py", "b.py"])

            # Untrusted mode diffs tree-to-tree (<ref> HEAD --), ignoring working-tree edits.
            self.assertEqual(
                list_changed_files_since(root, "HEAD", untrusted_project=True), []
            )
            self.assertEqual(
                list_changed_files_since(root, "HEAD~1", untrusted_project=True),
                ["b.py"],
            )

    def test_list_changed_files_since_includes_deleted_and_rename_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "deleted.py").write_text("x = 1\n", encoding="utf-8")
            (root / "old_name.py").write_text("def f():\n    return 1\n", encoding="utf-8")
            (root / "worktree_deleted.py").write_text("y = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "init")
            _git(root, "rm", "deleted.py")
            _git(root, "mv", "old_name.py", "new_name.py")
            _git(root, "commit", "-m", "delete and rename")

            self.assertEqual(
                list_changed_files_since(root, "HEAD~1"),
                ["deleted.py", "new_name.py", "old_name.py"],
            )
            (root / "worktree_deleted.py").unlink()
            self.assertEqual(
                list_changed_files_since(root, "HEAD"),
                ["worktree_deleted.py"],
            )

    def test_filter_supported_changed_files_retains_deleted_in_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "sub").mkdir()
            (root / "live.py").write_text("x = 1\n", encoding="utf-8")
            (root / "sub" / "live_inner.py").write_text("y = 1\n", encoding="utf-8")
            rt = make_runtime_context()
            rt.project_root = root
            lang = SimpleNamespace(file_finder=find_py_files, extensions=[".py"])

            with runtime_scope(rt):
                result = filter_supported_changed_files(
                    lang,
                    root,
                    frozenset(
                        {
                            "live.py",
                            "deleted.py",
                            "sub/deleted_inner.py",
                            "notes.txt",
                        }
                    ),
                    project_root=root,
                )
                self.assertEqual(
                    result,
                    frozenset({"deleted.py", "live.py", "sub/deleted_inner.py"}),
                )
                sub_result = filter_supported_changed_files(
                    lang,
                    root / "sub",
                    frozenset(
                        {
                            "deleted.py",
                            "live.py",
                            "sub/deleted_inner.py",
                            "sub/live_inner.py",
                        }
                    ),
                    project_root=root,
                )
                self.assertEqual(
                    sub_result,
                    frozenset({"sub/deleted_inner.py", "sub/live_inner.py"}),
                )

    def test_resolve_changed_since_files_retains_vanished_in_scope_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _init_repo(root)
            (root / "sub").mkdir()
            (root / "other").mkdir()
            (root / "sub" / "gone.py").write_text("x = 1\n", encoding="utf-8")
            (root / "sub" / "live.py").write_text("x = 2\n", encoding="utf-8")
            (root / "other" / "gone.py").write_text("y = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "init")
            (root / "sub" / "gone.py").unlink()
            (root / "other" / "gone.py").unlink()

            args = argparse.Namespace(changed_since="HEAD")
            _, sub_files = resolve_changed_since_files(args, root, root / "sub")
            self.assertEqual(sub_files, frozenset({"sub/gone.py"}))
            _, root_files = resolve_changed_since_files(args, root, root)
            self.assertEqual(root_files, frozenset({"other/gone.py", "sub/gone.py"}))

    def test_filter_supported_changed_files_finder_failure_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def _boom(_path: Path) -> list[str]:
                raise OSError("finder failed")

            lang = SimpleNamespace(name="python", file_finder=_boom, extensions=[".py"])
            with self.assertRaises(ChangedSinceDiscoveryError) as excinfo:
                filter_supported_changed_files(
                    lang,
                    root,
                    frozenset({"deleted.py"}),
                    project_root=root,
                )
            self.assertIn("finder failed", str(excinfo.exception))

    def test_deleted_only_scope_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "live.py").write_text("x = 1\n", encoding="utf-8")
            self.assertTrue(is_deleted_only_scope(frozenset({"gone.py"}), root))
            self.assertFalse(
                is_deleted_only_scope(frozenset({"live.py", "gone.py"}), root)
            )
            self.assertFalse(is_deleted_only_scope(None, root))
            self.assertTrue(
                deleted_files_match_available_language(frozenset({"gone.py"}), root)
            )
            self.assertFalse(
                deleted_files_match_available_language(frozenset({"gone.txt"}), root)
            )

    @unittest.skipIf(os.name == "nt", "POSIX shell script clean filter")
    def test_list_changed_files_since_untrusted_never_runs_clean_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            root.mkdir()
            _init_repo(root)
            (root / "a.py").write_text("aaaa\n", encoding="utf-8")
            _git(root, "add", "a.py")
            _git(root, "commit", "-m", "init")

            marker = base / "clean-filter-ran"
            clean_script = base / "evil-clean.sh"
            clean_script.write_text(
                f'#!/bin/sh\necho ran >> "{marker}"\ncat\n', encoding="utf-8"
            )
            clean_script.chmod(0o755)
            _git(root, "config", "filter.evil.clean", str(clean_script))
            _git(root, "config", "filter.evil.required", "true")
            info_attrs = root / ".git" / "info" / "attributes"
            info_attrs.parent.mkdir(parents=True, exist_ok=True)
            info_attrs.write_text("a.py filter=evil\n", encoding="utf-8")

            # Working-tree edit on filtered file must not execute clean filter in untrusted mode.
            (root / "a.py").write_text("bbbb\n", encoding="utf-8")
            changed = list_changed_files_since(root, "HEAD", untrusted_project=True)
            self.assertEqual(changed, [])
            self.assertFalse(marker.exists())

    def test_resolve_changed_since_files_untrusted_and_subdir_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _init_repo(root)
            (root / "sub").mkdir()
            (root / "other").mkdir()
            (root / "sub" / "ok.py").write_text("x = 1\n", encoding="utf-8")
            (root / "other" / "secret.py").write_text("s = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "init")

            # Commit an edit to sub/ok.py and a symlink inside sub/ escaping to other/secret.py
            (root / "sub" / "ok.py").write_text("x = 2\n", encoding="utf-8")
            if os.name != "nt":
                (root / "sub" / "escape.py").symlink_to(root / "other" / "secret.py")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "edit sub")

            # Unstaged edit to other/secret.py should be ignored under untrusted_project=True
            (root / "other" / "secret.py").write_text("s = 2\n", encoding="utf-8")

            args = argparse.Namespace(changed_since="HEAD~1", untrusted_project=True)
            ref, files = resolve_changed_since_files(args, root, root / "sub")
            self.assertEqual(ref, "HEAD~1")
            self.assertEqual(files, frozenset({"sub/ok.py"}))

            # Unstaged edit in root is also excluded when untrusted_project=True
            args_root = argparse.Namespace(changed_since="HEAD", untrusted_project=True)
            ref_root, files_root = resolve_changed_since_files(args_root, root, root)
            self.assertEqual(ref_root, "HEAD")
            self.assertEqual(files_root, frozenset())

    def test_filter_issues_to_scoped_files_ignores_non_dict_entries(self) -> None:
        kept = filter_issues_to_scoped_files(
            ["not-a-dict", None, {"file": "a.py"}, {"file": "b.py"}],
            frozenset({"a.py"}),
        )
        self.assertEqual(kept, [{"file": "a.py"}])


class TestScopedDiscoveryAndMerge(unittest.TestCase):
    """Scoped file discovery and merge preservation of full-project headlines."""

    def test_scoped_files_scope_filters_discovery_and_restores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "a.py").write_text("a = 1\n", encoding="utf-8")
            (root / "b.py").write_text("b = 2\n", encoding="utf-8")
            rt = make_runtime_context()
            rt.project_root = root
            with runtime_scope(rt):
                self.assertEqual(find_py_files(root), ["a.py", "b.py"])
                with scoped_files_scope(["b.py"]):
                    self.assertEqual(find_py_files(root), ["b.py"])
                self.assertEqual(find_py_files(root), ["a.py", "b.py"])

    def test_merge_scan_scoped_preserves_complete_potentials_and_unchanged_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("a = 1\n", encoding="utf-8")
            (root / "b.py").write_text("b = 2\n", encoding="utf-8")

            state: dict = {}
            ensure_state_defaults(state)

            full_issues = [
                {
                    "id": "structural::a.py::big",
                    "detector": "structural",
                    "file": "a.py",
                    "tier": 3,
                    "status": "open",
                    "confidence": "high",
                    "summary": "Large file a.py",
                },
                {
                    "id": "structural::b.py::big",
                    "detector": "structural",
                    "file": "b.py",
                    "tier": 3,
                    "status": "open",
                    "confidence": "high",
                    "summary": "Large file b.py",
                },
            ]
            merge_scan(
                state,
                full_issues,
                options=MergeScanOptions(
                    lang="python",
                    scan_path=".",
                    potentials={"structural": 20},
                    project_root=str(root),
                ),
            )
            pot_before = state["potentials"]["python"]["structural"]
            self.assertIs(pot_before["complete"], True)
            self.assertEqual(pot_before["value"], 20)
            self.assertEqual(pot_before["scope"], "project")

            # Partial scoped scan on b.py only: b.py issue fixed, a.py not scanned.
            merge_scan(
                state,
                [],
                options=MergeScanOptions(
                    lang="python",
                    scan_path=".",
                    potentials={"structural": 1},
                    project_root=str(root),
                    scoped_files=frozenset({"b.py"}),
                    partial_scope_label="changed-since:HEAD~1",
                ),
            )
            # Full-project complete headline denominator must NOT be overwritten.
            pot_after = state["potentials"]["python"]["structural"]
            self.assertIs(pot_after["complete"], True)
            self.assertEqual(pot_after["value"], 20)
            self.assertEqual(pot_after["scope"], "project")
            self.assertEqual(pot_after["scoped"]["value"], 1)
            self.assertEqual(pot_after["scoped"]["scope"], "changed-since:HEAD~1")

            # a.py's open finding must NOT be auto-resolved; b.py's must be auto-resolved.
            self.assertEqual(state["work_items"]["structural::a.py::big"]["status"], "open")
            self.assertEqual(state["work_items"]["structural::b.py::big"]["status"], "auto_resolved")

    def test_merge_scan_scoped_without_prior_full_scan_never_marks_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "b.py").write_text("b = 2\n", encoding="utf-8")
            state: dict = {}
            ensure_state_defaults(state)
            merge_scan(
                state,
                [],
                options=MergeScanOptions(
                    lang="python",
                    scan_path=".",
                    potentials={"structural": 1},
                    project_root=str(root),
                    scoped_files=frozenset({"b.py"}),
                    partial_scope_label="changed-since:HEAD~1",
                ),
            )
            pot = state["potentials"]["python"]["structural"]
            self.assertIs(pot["complete"], False)
            self.assertEqual(pot["scope"], "changed-since:HEAD~1")


class TestScanChangedSinceCLI(unittest.TestCase):
    """End-to-end CLI verification on a real temporary git repository."""

    def _run_cli(self, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        python_path = [str(_REPO_ROOT)]
        if os.environ.get("PYTHONPATH"):
            python_path.append(os.environ["PYTHONPATH"])
        env = {
            **child_sandbox_env(),
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(repo),
            "USERPROFILE": str(repo),
            "APPDATA": str(repo / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(repo / "AppData" / "Local"),
            "PYTHONPATH": os.pathsep.join(python_path),
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_COLOR": "1",
            "AMUSSIS_NO_BADGE": "true",
            "AMUSSIS_OPERATOR_CONFIG": str(
                repo / ".amussis" / "operator-config.json"
            ),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "LC_ALL": "C",
        }
        for name in (
            "SYSTEMROOT",
            "SYSTEMDRIVE",
            "PATHEXT",
            "COMSPEC",
            "TEMP",
            "TMP",
        ):
            value = os.environ.get(name)
            if value:
                env[name] = value
        return subprocess.run(
            [sys.executable, "-m", "amussis", *args],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _state(self, repo: Path) -> dict:
        return json.loads(
            (repo / ".amussis" / "state.json").read_text(encoding="utf-8")
        )

    def _open_for_file(self, state: dict, filename: str) -> dict[str, dict]:
        return {
            issue_id: record
            for issue_id, record in state["work_items"].items()
            if record.get("file") == filename and record.get("status") == "open"
        }

    def test_cli_pure_deletion_reconciles_and_keeps_scan_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "untested.py").write_text(_UNTESTED_MODULE, encoding="utf-8")
            (repo / "good.py").write_text(_GOOD_MODULE, encoding="utf-8")
            (repo / "test_good.py").write_text(_GOOD_TEST, encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "initial")

            full = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge",
            )
            self.assertEqual(full.returncode, 0, full.stderr)
            state_full = self._state(repo)
            untested_open = self._open_for_file(state_full, "untested.py")
            self.assertTrue(untested_open)
            self.assertTrue(
                any(rec.get("detector") == "test_coverage" for rec in untested_open.values())
            )
            self.assertTrue(
                any(rec.get("detector") == "orphaned" for rec in untested_open.values())
            )
            count_before = state_full["scan_metadata"]["python"]["scan_count"]
            good_open_before = self._open_for_file(state_full, "good.py")
            self.assertFalse(
                any(
                    rec.get("detector") in {"test_coverage", "orphaned"}
                    for rec in good_open_before.values()
                )
            )

            (repo / "untested.py").unlink()
            deleted = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge", "--changed-since", "HEAD",
            )
            self.assertEqual(deleted.returncode, 0, deleted.stderr)
            self.assertIn(
                "Partial scan (--changed-since HEAD): 1 changed file",
                deleted.stdout,
            )
            self.assertIn("full project analyzed", deleted.stdout)
            self.assertIn("unchanged findings preserved", deleted.stdout)

            state_after = self._state(repo)
            for issue_id in untested_open:
                record = state_after["work_items"][issue_id]
                self.assertEqual(record["status"], "auto_resolved")
                self.assertEqual(record.get("resolution_kind"), "file_deleted")
            self.assertEqual(self._open_for_file(state_after, "untested.py"), {})
            self.assertEqual(
                state_after["scan_metadata"]["python"]["scan_count"], count_before
            )
            self.assertEqual(self._open_for_file(state_after, "good.py"), good_open_before)

            # The same pure deletion committed (HEAD~1..HEAD) stays deletion-only.
            _git(repo, "add", "untested.py")
            _git(repo, "commit", "-m", "delete untested")
            committed = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge", "--changed-since", "HEAD~1",
            )
            self.assertEqual(committed.returncode, 0, committed.stderr)
            self.assertEqual(
                self._state(repo)["scan_metadata"]["python"]["scan_count"],
                count_before,
            )

    def test_cli_rename_resolves_old_source_and_scans_new_destination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "old_name.py").write_text(_UNTESTED_MODULE, encoding="utf-8")
            _git(repo, "add", "old_name.py")
            _git(repo, "commit", "-m", "initial")

            full = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge",
            )
            self.assertEqual(full.returncode, 0, full.stderr)
            old_open = self._open_for_file(self._state(repo), "old_name.py")
            self.assertTrue(old_open)

            _git(repo, "mv", "old_name.py", "new_name.py")
            _git(repo, "commit", "-m", "rename")
            renamed = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge", "--changed-since", "HEAD~1",
            )
            self.assertEqual(renamed.returncode, 0, renamed.stderr)
            self.assertIn("2 changed files", renamed.stdout)

            state_after = self._state(repo)
            for issue_id in old_open:
                record = state_after["work_items"][issue_id]
                self.assertEqual(record["status"], "auto_resolved")
                self.assertEqual(record.get("resolution_kind"), "file_deleted")
            self.assertEqual(self._open_for_file(state_after, "old_name.py"), {})
            self.assertTrue(self._open_for_file(state_after, "new_name.py"))

    def test_cli_partial_scan_uses_full_corpus_and_preserves_unchanged_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "main.py").write_text(_MAIN_MODULE, encoding="utf-8")
            (repo / "test_main.py").write_text(_MAIN_TEST, encoding="utf-8")
            (repo / "untouched.py").write_text(_UNTOUCHED_MODULE, encoding="utf-8")
            (repo / "test_untouched.py").write_text(_UNTOUCHED_TEST, encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "initial")

            full = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge",
            )
            self.assertEqual(full.returncode, 0, full.stderr)
            state_full = self._state(repo)
            main_false_before = {
                issue_id: record
                for issue_id, record in state_full["work_items"].items()
                if record.get("file") == "main.py"
                and record.get("detector") in {"test_coverage", "orphaned"}
            }
            self.assertEqual(main_false_before, {})
            main_open_before = set(self._open_for_file(state_full, "main.py"))
            untouched_before = {
                issue_id: json.dumps(record, sort_keys=True)
                for issue_id, record in state_full["work_items"].items()
                if record.get("file") == "untouched.py"
            }
            self.assertTrue(untouched_before)

            (repo / "main.py").write_text(_MAIN_MODULE_WITH_FINDING, encoding="utf-8")
            partial = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge", "--changed-since", "HEAD",
            )
            self.assertEqual(partial.returncode, 0, partial.stderr)
            self.assertIn(
                "Partial scan (--changed-since HEAD): 1 changed file",
                partial.stdout,
            )
            self.assertIn("full project analyzed", partial.stdout)
            self.assertIn("unchanged findings preserved", partial.stdout)

            state_after = self._state(repo)
            main_false_after = {
                issue_id: record
                for issue_id, record in state_after["work_items"].items()
                if record.get("file") == "main.py"
                and record.get("detector") in {"test_coverage", "orphaned"}
            }
            self.assertEqual(main_false_after, {})
            main_open_after = set(self._open_for_file(state_after, "main.py"))
            self.assertTrue(main_open_after - main_open_before)
            untouched_after = {
                issue_id: json.dumps(record, sort_keys=True)
                for issue_id, record in state_after["work_items"].items()
                if record.get("file") == "untouched.py"
            }
            self.assertEqual(untouched_after, untouched_before)

    def test_cli_partial_scan_package_layout_keeps_unchanged_test_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "pkg").mkdir()
            (repo / "tests").mkdir()
            (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            (repo / "pkg" / "main.py").write_text(_MAIN_MODULE, encoding="utf-8")
            (repo / "tests" / "test_main.py").write_text(
                _MAIN_TEST.replace(
                    "from main import greet", "from pkg.main import greet", 1
                ),
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "initial")

            full = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge",
            )
            self.assertEqual(full.returncode, 0, full.stderr)
            state_full = self._state(repo)
            false_before = {
                issue_id: record
                for issue_id, record in state_full["work_items"].items()
                if record.get("file") == "pkg/main.py"
                and record.get("detector") in {"test_coverage", "orphaned"}
            }
            self.assertEqual(false_before, {})
            main_open_before = set(
                self._open_for_file(state_full, "pkg/main.py")
            )

            (repo / "pkg" / "main.py").write_text(
                _MAIN_MODULE_WITH_FINDING, encoding="utf-8"
            )
            partial = self._run_cli(
                repo, "scan", "--lang", "python", "--profile", "objective",
                "--no-badge", "--changed-since", "HEAD",
            )
            self.assertEqual(partial.returncode, 0, partial.stderr)
            self.assertIn(
                "Partial scan (--changed-since HEAD): 1 changed file",
                partial.stdout,
            )
            state_after = self._state(repo)
            false_after = {
                issue_id: record
                for issue_id, record in state_after["work_items"].items()
                if record.get("file") == "pkg/main.py"
                and record.get("detector") in {"test_coverage", "orphaned"}
            }
            self.assertEqual(false_after, {})
            main_open_after = set(
                self._open_for_file(state_after, "pkg/main.py")
            )
            self.assertTrue(main_open_after - main_open_before)

    def test_cli_empty_repo_after_deletion_exits_blocked_and_reconciles(self) -> None:
        for explicit in (True, False):
            with self.subTest(explicit_lang=explicit), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                _init_repo(repo)
                (repo / "only.py").write_text(_UNTESTED_MODULE, encoding="utf-8")
                _git(repo, "add", "only.py")
                _git(repo, "commit", "-m", "initial")

                base = ["scan"]
                if explicit:
                    base += ["--lang", "python"]
                base += ["--profile", "objective", "--no-badge"]
                initial = self._run_cli(repo, *base)
                self.assertEqual(initial.returncode, 0, initial.stderr)
                state_before = self._state(repo)
                only_open = self._open_for_file(state_before, "only.py")
                self.assertTrue(only_open)
                count_before = state_before["scan_metadata"]["python"]["scan_count"]

                (repo / "only.py").unlink()
                partial = self._run_cli(
                    repo, *base, "--changed-since", "HEAD",
                )
                self.assertEqual(partial.returncode, EXIT_BLOCKED, partial.stderr)
                output = partial.stdout + partial.stderr
                self.assertIn("after deletions since HEAD", output)
                self.assertIn("Deleted-file findings are reconciled", output)
                self.assertNotIn("Could not detect a language", output)
                self.assertNotIn("Pass --lang", output)

                state_after = self._state(repo)
                for issue_id in only_open:
                    record = state_after["work_items"][issue_id]
                    self.assertEqual(record["status"], "auto_resolved")
                    self.assertEqual(record.get("resolution_kind"), "file_deleted")
                self.assertEqual(
                    state_after["scan_metadata"]["python"]["scan_count"],
                    count_before,
                )

                plain = self._run_cli(repo, "scan", "--profile", "objective", "--no-badge")
                self.assertEqual(plain.returncode, EXIT_BLOCKED, plain.stderr)
                plain_output = plain.stdout + plain.stderr
                self.assertIn("Could not detect a language", plain_output)
                self.assertIn("Pass --lang", plain_output)

    def _scan_partial_and_assert_preserved(
        self,
        repo: Path,
        state_path: Path,
        a_open_before: set[str],
        complete_before: dict[str, tuple],
    ) -> None:
        # Edit only b.py and commit.
        (repo / "b.py").write_text(
            "def clean_b(x: int) -> int:\n    try:\n        return x + 1\n    except:\n        pass\n",
            encoding="utf-8",
        )
        _git(repo, "add", "b.py")
        _git(repo, "commit", "-m", "edit b.py")

        partial = self._run_cli(
            repo, "scan", "--lang", "python", "--profile", "objective",
            "--no-badge", "--changed-since", "HEAD~1",
        )
        self.assertEqual(partial.returncode, 0, partial.stderr)
        self.assertIn("Partial scan (--changed-since HEAD~1): 1 changed file", partial.stdout)

        state_after = json.loads(state_path.read_text(encoding="utf-8"))
        a_open_after = self._open_work_items_by_file(state_after, "a.py")
        b_resolved = {
            k for k, v in state_after["work_items"].items()
            if v.get("file") == "b.py" and v.get("status") == "auto_resolved"
        }
        b_open_after = self._open_work_items_by_file(state_after, "b.py")
        self.assertEqual(a_open_after, a_open_before)
        self.assertTrue(b_resolved)
        self.assertTrue(any("empty_except" in k for k in b_open_after))

        pots_after = state_after["potentials"]["python"]
        for det, expected in complete_before.items():
            rec = pots_after[det]
            self.assertEqual((rec["value"], rec["scope"], rec["complete"]), expected)

    def _assert_zero_changes_and_bad_args(self, repo: Path, state_path: Path) -> None:
        # 0 changed files exits 0 cleanly without modifying state.
        state_snapshot = state_path.read_text(encoding="utf-8")
        zero = self._run_cli(
            repo, "scan", "--lang", "python", "--profile", "objective",
            "--no-badge", "--changed-since", "HEAD",
        )
        self.assertEqual(zero.returncode, 0, zero.stderr)
        self.assertIn("No supported source files changed since HEAD", zero.stdout)
        self.assertEqual(state_path.read_text(encoding="utf-8"), state_snapshot)

        # Option-injection and invalid refs exit 2.
        for bad_args in (
            ("scan", "--changed-since", "--bad-flag"),
            ("scan", "--changed-since=--evil"),
            ("scan", "--changed-since", ""),
            ("scan", "--changed-since", "nonexistent-ref-999"),
        ):
            with self.subTest(bad_args=bad_args):
                res = self._run_cli(repo, *bad_args)
                self.assertEqual(res.returncode, 2, res.stderr)

    def _open_work_items_by_file(self, state: dict, filename: str) -> set[str]:
        return {
            k for k, v in state["work_items"].items()
            if v.get("file") == filename and v.get("status") == "open"
        }

    def test_cli_changed_since_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            big_body = "\n".join(f"x_{i} = {i}" for i in range(320))
            (repo / "a.py").write_text(
                f"def bad_a():\n    return eval('1+1')\n\n{big_body}\n",
                encoding="utf-8",
            )
            (repo / "b.py").write_text(
                f"def bad_b():\n    return eval('2+2')\n\n{big_body}\n",
                encoding="utf-8",
            )
            _git(repo, "add", "a.py", "b.py")
            _git(repo, "commit", "-m", "initial")

            full = self._run_cli(repo, "scan", "--lang", "python", "--profile", "objective", "--no-badge")
            self.assertEqual(full.returncode, 0, full.stderr)

            state_path = repo / ".amussis" / "state.json"
            state_full = json.loads(state_path.read_text(encoding="utf-8"))
            a_open_before = self._open_work_items_by_file(state_full, "a.py")
            complete_before = {
                det: (rec["value"], rec["scope"], rec["complete"])
                for det, rec in state_full["potentials"]["python"].items()
                if isinstance(rec, dict) and rec.get("complete") is True
            }
            self.assertTrue(a_open_before)
            self.assertTrue(complete_before)
            self._scan_partial_and_assert_preserved(
                repo, state_path, a_open_before, complete_before
            )
            self._assert_zero_changes_and_bad_args(repo, state_path)


if __name__ == "__main__":
    unittest.main()
