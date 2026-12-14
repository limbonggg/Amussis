"""Gitignore threading for tools that re-enumerate the tree (ruff, jscpd).

Discovery excludes exactly the untracked-and-ignored set git reports for a
scan root. Ruff and jscpd enumerate the directory themselves, so that set
must reach them as exclusion arguments or they analyse (and report) files
discovery already excluded -- and jscpd can burn its whole timeout inside a
large ignored tree. These pins cover the seam and both adapters end to end,
plus the non-git fallback: no classified set, no threading, tools unchanged.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from amussis.base.discovery import source as source_mod
from amussis.base.discovery.source import (
    collect_gitignore_exclude_paths,
    file_cache_scope,
    get_gitignore_exclude_relpaths,
    set_exclusions,
    set_respect_gitignore,
)
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.detectors import jscpd_adapter
from amussis.engine.detectors.jscpd_adapter import (
    _jscpd_ignore_arg,
    detect_with_jscpd_result,
)
from amussis.languages.python.detectors.ruff_smells import detect_with_ruff_smells
from amussis.languages.python.detectors.unused import detect_unused

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

_RUFF_AVAILABLE = (
    shutil.which("ruff") is not None or importlib.util.find_spec("ruff") is not None
)
needs_ruff = pytest.mark.skipif(not _RUFF_AVAILABLE, reason="ruff not installed")

# Gate on what the adapter can actually resolve outside the scan root,
# not on bare PATH presence: an npx shim on PATH wins the old
# check but refuses to run from this module's import context on Windows,
# and a repo-root npx is refused by design. Resolution is the contract
# the real-run tests exercise; when it fails the adapter reports no
# entries and the reduced-coverage contract applies instead.
try:
    from amussis.base.config.operator import operator_scope_overrides as _op_overrides
    from amussis.base.exec_resolution import resolve_tool_path as _resolve_tool

    _NPX_ALLOWED = _op_overrides().get("allow_jscpd_npx") is True
    _JSCPD_AVAILABLE = _resolve_tool("jscpd", ".") is not None or (
        _NPX_ALLOWED and _resolve_tool("npx", ".") is not None
    )
except Exception:  # pragma: no cover - resolution must never break collection
    _JSCPD_AVAILABLE = False
needs_jscpd = pytest.mark.skipif(
    not _JSCPD_AVAILABLE,
    reason="jscpd not resolvable outside the scan root, and the pinned npx "
    "fallback is not operator-enabled (allow_jscpd_npx); "
    "adapter reduced-coverage contract applies",
)

_JS_BLOCK = """function computeTotal(items) {
  let total = 0;
  for (const item of items) {
    total += item.price * item.quantity;
  }
  if (total > 1000) {
    total = total * 0.9;
  }
  return total;
}
"""


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        timeout=30,
    )


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@contextmanager
def _scope(project: Path) -> Iterator[None]:
    """Scan *project* with none of amussis's own exclusions in play."""
    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions([])
        yield


@pytest.fixture()
def git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A hermetic git worktree at tmp_path, also the project root."""
    empty_global = tmp_path / "gitconfig-empty"
    empty_global.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_global))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)
    _git(tmp_path, "init", "-q", ".")
    with _scope(tmp_path):
        yield tmp_path


def _build_python_project(repo: Path) -> None:
    """Tracked app/bad/forced survive; ignored files/dir/gen.py are untracked."""
    _write(repo, ".gitignore", "ignored_dir/\nignored_file.py\n*.gen.py\nforced.py\n")
    _write(repo, "src/app.py", "import os\n\nprint('app')\n")
    _write(repo, "src/bad.py", "try:\n    value = 1\nexcept:\n    pass\n")
    _write(repo, "src/req.gen.py", "import os\n\nprint('req')\n")
    _write(repo, "ignored_file.py", "import os\n\nprint('ig')\n")
    _write(repo, "ignored_dir/bad_ig.py", "import os\n\ntry:\n    value = 1\nexcept:\n    pass\n")
    _write(repo, "forced.py", "import os\n\nprint('forced')\n")
    _git(repo, "add", "-f", "forced.py", "src/app.py", "src/bad.py", ".gitignore")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")


def _build_js_project(repo: Path) -> None:
    """Same shape in JS: forced.js tracked despite matching a pattern."""
    _write(repo, ".gitignore", "ignored_dir/\nignored_file.js\nforced.js\n")
    for rel in (
        "src/a.js",
        "src/b.js",
        "forced.js",
        "ignored_dir/c.js",
        "ignored_dir/d.js",
        "ignored_file.js",
    ):
        _write(repo, rel, _JS_BLOCK + "\nconsole.log(computeTotal([]));\n")
    _git(repo, "add", "-f", "forced.js", "src/a.js", "src/b.js", ".gitignore")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")


def test_seam_returns_exact_git_set_and_absolute_paths(git_repo: Path) -> None:
    _build_python_project(git_repo)

    assert get_gitignore_exclude_relpaths(git_repo) == frozenset(
        {"ignored_dir/", "ignored_file.py", "src/req.gen.py"}
    )
    assert set(collect_gitignore_exclude_paths(git_repo)) == {
        f"{git_repo.resolve().as_posix()}/ignored_dir",
        f"{git_repo.resolve().as_posix()}/ignored_file.py",
        f"{git_repo.resolve().as_posix()}/src/req.gen.py",
    }


def test_seam_memoised_within_scan_pass(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discovery, the seam and the jscpd arg share one git run per pass."""
    _build_python_project(git_repo)
    real = source_mod._git_ignored_relpaths
    calls = 0

    def _counting(root: Path) -> frozenset[str] | None:
        nonlocal calls
        calls += 1
        return real(root)

    monkeypatch.setattr(source_mod, "_git_ignored_relpaths", _counting)
    # Outside a pass nothing is memoised: each query re-classifies (pinned).
    assert collect_gitignore_exclude_paths(git_repo)
    assert collect_gitignore_exclude_paths(git_repo)
    assert calls == 2
    calls = 0
    with file_cache_scope():
        assert source_mod.find_py_files(git_repo)
        assert get_gitignore_exclude_relpaths(git_repo) is not None
        assert collect_gitignore_exclude_paths(git_repo)
        assert _jscpd_ignore_arg(git_repo)
    assert calls == 1


def test_seam_none_when_respect_gitignore_off(git_repo: Path) -> None:
    _build_python_project(git_repo)
    set_respect_gitignore(False)

    assert get_gitignore_exclude_relpaths(git_repo) is None
    assert collect_gitignore_exclude_paths(git_repo) == []


def test_seam_none_outside_git_worktree(tmp_path: Path) -> None:
    _write(tmp_path, ".gitignore", "ignored_file.py\n")
    _write(tmp_path, "ignored_file.py", "import os\n")

    with _scope(tmp_path):
        assert get_gitignore_exclude_relpaths(tmp_path) is None
        assert collect_gitignore_exclude_paths(tmp_path) == []


def _unused_names(repo: Path) -> set[str]:
    entries, _total = detect_unused(repo, category="imports")
    return {Path(entry["file"]).name for entry in entries}


def _smell_files(entries: list[dict], smell_id: str) -> list[str]:
    return [
        Path(match["file"]).name
        for entry in entries
        if entry["id"] == smell_id
        for match in entry["matches"]
    ]


@needs_ruff
def test_ruff_skips_ignored_but_keeps_tracked_matching(git_repo: Path) -> None:
    _build_python_project(git_repo)

    unused = _unused_names(git_repo)
    assert {"app.py", "forced.py"} <= unused
    assert unused.isdisjoint({"ignored_file.py", "bad_ig.py", "req.gen.py"})

    entries = detect_with_ruff_smells(git_repo)
    assert entries is not None
    bare_except = _smell_files(entries, "bare_except")
    assert "bad.py" in bare_except
    assert "bad_ig.py" not in bare_except


@needs_ruff
def test_ruff_non_git_tree_unchanged(tmp_path: Path) -> None:
    """No worktree, no classified set: a .gitignore-looking file filters nothing."""
    _write(tmp_path, ".gitignore", "ignored_file.py\n")
    _write(tmp_path, "app.py", "import os\n\nprint('app')\n")
    _write(tmp_path, "ignored_file.py", "import os\n\nprint('ig')\n")

    with _scope(tmp_path):
        assert _unused_names(tmp_path) == {"app.py", "ignored_file.py"}


def test_jscpd_ignore_arg_threads_absolute_gitignore_globs(git_repo: Path) -> None:
    _build_js_project(git_repo)

    patterns = set(_jscpd_ignore_arg(git_repo).split(","))
    root = git_repo.resolve().as_posix()

    assert f"{root}/ignored_dir" in patterns
    assert f"{root}/ignored_dir/**" in patterns
    assert f"{root}/ignored_file.js" in patterns
    # Relative/suffix forms would over-exclude tracked same-suffix paths
    # (jscpd matches them unanchored); absolute forms are exact.
    assert "**/ignored_dir/**" not in patterns
    assert "**/ignored_file.js" not in patterns
    assert "ignored_dir/**" not in patterns
    # Tracked files are never classified ignored, so never threaded.
    assert not any("forced.js" in pattern for pattern in patterns)


def _capture_jscpd_cmd(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    captured: dict[str, list[str]] = {}

    def _run(
        cmd: list[str], *, timeout: int, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, env
        captured["cmd"] = list(cmd)
        output = Path(cmd[cmd.index("--output") + 1])
        (output / "jscpd-report.json").write_text(
            json.dumps({"duplicates": []}), encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(jscpd_adapter, "_resolve_jscpd_command", lambda *_a, **_k: ["jscpd"])
    monkeypatch.setattr(jscpd_adapter, "_run_jscpd_command", _run)
    return captured



@contextmanager
def _jscpd_diagnostics(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict]:
    """Call-through wrapper capturing report/stderr (or the failure) for diagnosis."""
    diag: dict = {}
    real_run = jscpd_adapter._run_jscpd_command

    def _run(
        cmd: list[str], *, timeout: int, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        diag["cmd"] = list(cmd)
        try:
            result = real_run(cmd, timeout=timeout, env=env)
        except BaseException as exc:  # capture, then let the adapter arm handle it
            diag["exception"] = f"{type(exc).__name__}: {exc!s}"[:1000]
            diag["stderr"] = (getattr(exc, "stderr", "") or "")[:2000]
            raise
        output = Path(cmd[cmd.index("--output") + 1])
        report = output / "jscpd-report.json"
        diag["report"] = report.read_text(encoding="utf-8")[:4000] if report.exists() else "<missing>"
        diag["stderr"] = (result.stderr or "")[:2000]
        return result

    monkeypatch.setattr(jscpd_adapter, "_run_jscpd_command", _run)
    yield diag


def test_jscpd_command_threads_no_gitignore_in_git_tree(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build_js_project(git_repo)
    captured = _capture_jscpd_cmd(monkeypatch)

    assert detect_with_jscpd_result(git_repo).entries == []

    cmd = captured["cmd"]
    assert "--no-gitignore" in cmd
    ignore_arg = cmd[cmd.index("--ignore") + 1]
    root = git_repo.resolve().as_posix()
    assert f"{root}/ignored_dir/**" in ignore_arg.split(",")
    assert f"{root}/ignored_file.js" in ignore_arg.split(",")


def test_jscpd_command_unchanged_outside_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing cache: no flag, no threaded globs -- exactly the old invocation."""
    _write(tmp_path, ".gitignore", "ignored_file.js\n")
    _write(tmp_path, "ignored_file.js", _JS_BLOCK)
    captured = _capture_jscpd_cmd(monkeypatch)

    with _scope(tmp_path):
        assert detect_with_jscpd_result(tmp_path).entries == []

    cmd = captured["cmd"]
    assert "--no-gitignore" not in cmd
    assert "ignored_file.js" not in cmd[cmd.index("--ignore") + 1]


@needs_jscpd
def test_jscpd_real_run_excludes_ignored_keeps_tracked_matching(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build_js_project(git_repo)

    with _jscpd_diagnostics(monkeypatch) as diag:
        entries = detect_with_jscpd_result(git_repo).entries
    print("DIAG report:", diag.get("report", "<none>")[:1500])
    print("DIAG stderr:", diag.get("stderr", "")[:500])
    print("DIAG exception:", diag.get("exception", "<none>")[:1000])
    print("DIAG cmd:", diag.get("cmd", "<none>"))

    assert entries is not None, diag.get("exception", "<no exception captured>")
    files = {loc["file"] for entry in entries for loc in entry["locations"]}
    if "forced.js" not in files:
        print("DIAG files:", sorted(files))
        print("DIAG entries count:", len(entries))
    assert files.isdisjoint({"ignored_dir/c.js", "ignored_dir/d.js", "ignored_file.js"})
    # Forced-tracked despite matching a .gitignore pattern: amussis scans it,
    # and jscpd must too -- its own gitignore reading is disabled in favour
    # of the threaded set, which never contains tracked paths.
    assert "forced.js" in files


@needs_jscpd
def test_jscpd_real_run_keeps_tracked_same_suffix_collisions(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absolute threading is exact: tracked paths sharing a suffix with an
    ignored relpath survive, while the ignored entries themselves vanish."""
    _write(git_repo, ".gitignore", "src/req.gen.js\na/gen/\n")
    for rel in (
        "src/a.js",
        "src/b.js",
        "other/src/req.gen.js",
        "x/a/gen/keep.js",
        "src/req.gen.js",
        "a/gen/x.js",
        "a/gen/y.js",
    ):
        _write(git_repo, rel, _JS_BLOCK + "\nconsole.log(computeTotal([]));\n")
    _git(
        git_repo,
        "add",
        "-f",
        ".gitignore",
        "src/a.js",
        "src/b.js",
        "other/src/req.gen.js",
        "x/a/gen/keep.js",
    )
    _git(git_repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")

    with _jscpd_diagnostics(monkeypatch) as diag:
        entries = detect_with_jscpd_result(git_repo).entries
    print("DIAG report:", diag.get("report", "<none>")[:1500])
    print("DIAG stderr:", diag.get("stderr", "")[:500])
    print("DIAG exception:", diag.get("exception", "<none>")[:1000])
    print("DIAG cmd:", diag.get("cmd", "<none>"))

    assert entries is not None, diag.get("exception", "<no exception captured>")
    files = {loc["file"] for entry in entries for loc in entry["locations"]}
    assert files.isdisjoint({"src/req.gen.js", "a/gen/x.js", "a/gen/y.js"})
    assert {"other/src/req.gen.js", "x/a/gen/keep.js"} <= files
