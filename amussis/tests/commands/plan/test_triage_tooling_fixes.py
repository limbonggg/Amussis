"""Tests for triage tooling fixes: path validation, effort tags, overlaps, dependencies."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import pytest

from amussis.app.commands.plan.cluster import update as cluster_update_mod
from amussis.base.exception_sets import PlanGateBlockedError, UsageError

from amussis.engine._plan.triage.validation.enrich_checks import (
    cluster_file_overlaps,
    _detail_paths,
    _path_exists_or_alt_exists,
    steps_with_bad_paths,
    steps_without_effort,
)


def _plan_with_steps(steps: list[dict], cluster_name: str = "test-cluster") -> dict:
    return {
        "clusters": {
            cluster_name: {
                "issue_ids": ["review::a::b"],
                "action_steps": steps,
            }
        }
    }


def _materialize_path(tmp_path: Path, reported_path: str) -> None:
    """Create the reported path (ignoring any ``:line`` suffix) on disk."""
    existing = tmp_path.joinpath(*reported_path.split(":")[0].split("/"))
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("content")


def _symlink_or_skip(
    link: Path, target: Path, *, target_is_directory: bool = False
) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


def _assert_single_bad_path(
    result: list[tuple[str, int, list[str]]], path_str: str
) -> None:
    assert result == [("test-cluster", 1, [path_str])]


def test_steps_with_bad_paths_valid(tmp_path: Path) -> None:
    """Step with a valid path should not be flagged."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.ts").write_text("export {}")
    plan = _plan_with_steps([{"title": "fix", "detail": "Update src/foo.ts to remove dead code"}])
    result = steps_with_bad_paths(plan, tmp_path)
    assert result == []


def test_steps_with_bad_paths_invalid(tmp_path: Path) -> None:
    """Step with a non-existent path should be flagged."""
    (tmp_path / "src").mkdir()
    plan = _plan_with_steps([{"title": "fix", "detail": "Update src/nonexistent.ts to fix bug"}])
    result = steps_with_bad_paths(plan, tmp_path)
    assert len(result) == 1
    cluster_name, step_num, bad = result[0]
    assert cluster_name == "test-cluster"
    assert step_num == 1
    assert "src/nonexistent.ts" in bad


def test_steps_with_bad_paths_extension_swap(tmp_path: Path) -> None:
    """Step referencing .ts that exists as .tsx should not be flagged."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.tsx").write_text("export {}")
    plan = _plan_with_steps([{"title": "fix", "detail": "Update src/foo.ts component"}])
    result = steps_with_bad_paths(plan, tmp_path)
    assert result == []


def test_steps_with_bad_paths_no_paths(tmp_path: Path) -> None:
    """Step with no file paths in detail should not be flagged."""
    plan = _plan_with_steps([{"title": "fix", "detail": "Refactor the error handling logic"}])
    result = steps_with_bad_paths(plan, tmp_path)
    assert result == []


def test_steps_with_bad_paths_monorepo_prefix(tmp_path: Path) -> None:
    """Monorepo paths like packages/backend/src/foo.ts should be validated correctly."""
    (tmp_path / "packages" / "backend" / "src").mkdir(parents=True)
    (tmp_path / "packages" / "backend" / "src" / "middleware" / "auth.ts").parent.mkdir(parents=True)
    (tmp_path / "packages" / "backend" / "src" / "middleware" / "auth.ts").write_text("export {}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update packages/backend/src/middleware/auth.ts to fix auth"},
    ])
    result = steps_with_bad_paths(plan, tmp_path)
    assert result == [], f"Valid monorepo path was flagged as bad: {result}"


def test_steps_with_bad_paths_monorepo_invalid(tmp_path: Path) -> None:
    """Monorepo paths that don't exist should still be flagged."""
    (tmp_path / "packages" / "backend" / "src").mkdir(parents=True)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update packages/backend/src/nonexistent.ts"},
    ])
    result = steps_with_bad_paths(plan, tmp_path)
    assert len(result) == 1
    assert "packages/backend/src/nonexistent.ts" in result[0][2]


def test_steps_with_bad_paths_missing_non_src_flagged(tmp_path: Path) -> None:
    """Missing paths outside src/ should be flagged."""
    (tmp_path / "amussis" / "base").mkdir(parents=True)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update amussis/base/missing.py:10 to fix"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(plan, tmp_path), "amussis/base/missing.py:10"
    )


def test_steps_with_bad_paths_existing_non_src_valid(tmp_path: Path) -> None:
    """Existing paths outside src/ should validate."""
    source = tmp_path / "amussis" / "base" / "present.py"
    source.parent.mkdir(parents=True)
    source.write_text("sentinel = 1\n")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update amussis/base/present.py:10 to fix"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_urls_and_bare_symbols_ignored(tmp_path: Path) -> None:
    """HTTP(S) URLs and bare dotted symbols are not in-repo paths."""
    plan = _plan_with_steps([
        {
            "title": "fix",
            "detail": (
                "See https://example.com/amussis/base/missing.py and "
                "http://example.com/src/missing.ts; call os.path.join instead"
            ),
        },
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_scoped_package_path_uses_full_spelling(tmp_path: Path) -> None:
    """Scoped package paths (@scope/...) validate whole and report whole when missing."""
    existing = tmp_path / "node_modules" / "@scope" / "pkg" / "index.ts"
    existing.parent.mkdir(parents=True)
    existing.write_text("export {}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update node_modules/@scope/pkg/index.ts to fix it"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []

    missing_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update node_modules/@scope/pkg/missing.ts to fix it"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(missing_plan, tmp_path),
        "node_modules/@scope/pkg/missing.ts",
    )


def test_steps_with_bad_paths_backslash_path_uses_slash_spelling(tmp_path: Path) -> None:
    """Windows backslash paths validate against the tree and report slash-normalized."""
    missing_plan = _plan_with_steps([
        {"title": "fix", "detail": r"Update src\missing.ts to fix the bug"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(missing_plan, tmp_path), "src/missing.ts"
    )

    existing = tmp_path / "src" / "foo.ts"
    existing.parent.mkdir(parents=True)
    existing.write_text("export {}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": r"Update src\foo.ts to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_schemeless_urls_are_not_repo_paths(tmp_path: Path) -> None:
    """Schemeless URLs with a dotted host are not in-repo paths."""
    plan = _plan_with_steps([
        {"title": "fix", "detail": "See docs.python.org/3/library/os.html for the docs"},
        {"title": "fix", "detail": "See example.com/src/missing.ts for the example"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_plus_suffix_extension_keeps_full_spelling(tmp_path: Path) -> None:
    """Extensions ending in ++ keep the plus suffix for validation and reporting."""
    existing = tmp_path / "src" / "main.c++"
    existing.parent.mkdir(parents=True)
    existing.write_text("int main() {}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/main.c++:42 to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []

    missing_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/missing.c++ to fix the bug"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(missing_plan, tmp_path), "src/missing.c++"
    )


def test_steps_with_bad_paths_schemeless_authority_urls_are_not_repo_paths(tmp_path: Path) -> None:
    """Schemeless URLs carrying a port or userinfo are not in-repo paths."""
    plan = _plan_with_steps([
        {"title": "fix", "detail": "See example.com:8080/src/file.py for the example"},
        {"title": "fix", "detail": "See user@example.com/src/file.py for the example"},
        {"title": "fix", "detail": "See user:secret@example.com/src/file.py for it"},
        {"title": "fix", "detail": "See localhost:8000/src/file.py for the local app"},
        {"title": "fix", "detail": "See see:example.com:8080/src/file.py for it"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []

    mixed_plan = _plan_with_steps([
        {
            "title": "fix",
            "detail": "See example.com:8080/src/file.py, then update src/missing.ts",
        },
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(mixed_plan, tmp_path), "src/missing.ts"
    )


def test_steps_with_bad_paths_ipv4_schemeless_urls_are_not_repo_paths(tmp_path: Path) -> None:
    """Schemeless URLs on an IPv4 host, with or without a port, are skipped."""
    plan = _plan_with_steps([
        {"title": "fix", "detail": "See 127.0.0.1/src/file.py for the local copy"},
        {"title": "fix", "detail": "See 127.0.0.1:8000/src/file.py for the local app"},
        {"title": "fix", "detail": "See see:127.0.0.1:8000/src/file.py for it"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_schemeless_authority_evidence_falls_through(tmp_path: Path) -> None:
    """Empty userinfo or a non-numeric port add no evidence but disqualify nothing."""
    details = [
        "user@example.com:abc/src/file.py",
        "@example.com:8080/src/file.py",
        "@example.com:abc/src/file.py",
        "user@foo.bar:abc/src/file.py",
        "@foo.bar:8080/src/file.py",
        "example.com:abc/src/file.py",
        "127.0.0.1:abc/src/file.py",
    ]
    for detail in details:
        plan = _plan_with_steps([{"title": "fix", "detail": f"See {detail} for it"}])
        assert steps_with_bad_paths(plan, tmp_path) == [], detail

    mixed_plan = _plan_with_steps([
        {
            "title": "fix",
            "detail": "See user@example.com:abc/src/file.py, then update src/missing.ts",
        },
    ])
    _assert_single_bad_path(steps_with_bad_paths(mixed_plan, tmp_path), "src/missing.ts")


def test_steps_with_bad_paths_underscore_hosts_keep_authority_evidence(tmp_path: Path) -> None:
    """An underscore label invalidates DNS shape but not earned authority evidence.

    Intranet hostnames carry underscores in practice; without the fall-through
    the port tail leaked back in as a bogus in-repo path.
    """
    plan = _plan_with_steps([
        {"title": "fix", "detail": "See user@foo_bar.com:8080/src/file.py for it"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []

    path_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update foo_bar/baz.ts in the tree"},
    ])
    _assert_single_bad_path(steps_with_bad_paths(path_plan, tmp_path), "foo_bar/baz.ts")

    scoped_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update @scope/pkg/missing.ts to fix it"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(scoped_plan, tmp_path), "@scope/pkg/missing.ts"
    )


def test_steps_with_bad_paths_trailing_root_dot_hosts_are_schemeless_urls(tmp_path: Path) -> None:
    """One trailing root dot on the host does not hide URL authority evidence."""
    details = [
        "example.com./src/file.py",
        "example.com.:8080/src/file.py",
        "user@example.com./src/file.py",
        "127.0.0.1./src/file.py",
    ]
    for detail in details:
        plan = _plan_with_steps([{"title": "fix", "detail": f"See {detail} for it"}])
        assert steps_with_bad_paths(plan, tmp_path) == [], detail

    mixed_plan = _plan_with_steps([
        {
            "title": "fix",
            "detail": "See example.com./src/file.py, then update src/missing.ts",
        },
    ])
    _assert_single_bad_path(steps_with_bad_paths(mixed_plan, tmp_path), "src/missing.ts")

    double_dot_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update example.com../src/file.py to fix it"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(double_dot_plan, tmp_path), "example.com../src/file.py"
    )


@pytest.mark.parametrize(
    ("detail_path", "reported_path"),
    [
        ("foo.bar/src/file.py", "foo.bar/src/file.py"),
        ("My-App.xcodeproj/src/main.swift", "My-App.xcodeproj/src/main.swift"),
        ("My-App.app/src/file.ts", "My-App.app/src/file.ts"),
        (r"my.project\src\file.ts", "my.project/src/file.ts"),
    ],
)
def test_steps_with_bad_paths_dotted_directory_is_extracted_despite_host_shape(
    tmp_path: Path, detail_path: str, reported_path: str
) -> None:
    """Dotted directories that are not well-known hosts keep whole-path validation."""
    missing_plan = _plan_with_steps([
        {"title": "fix", "detail": f"Update {detail_path} to fix the bug"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(missing_plan, tmp_path), reported_path
    )

    _materialize_path(tmp_path, reported_path)
    plan = _plan_with_steps([
        {"title": "fix", "detail": f"Update {detail_path} to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_plus_separator_splits_glued_paths(tmp_path: Path) -> None:
    """A plus ending an extension splits glued paths instead of joining them."""
    existing = tmp_path / "src" / "foo.ts"
    existing.parent.mkdir(parents=True)
    existing.write_text("export {}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/foo.ts+extra to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []

    missing_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/bar.ts+extra to fix the bug"},
    ])
    _assert_single_bad_path(
        steps_with_bad_paths(missing_plan, tmp_path), "src/bar.ts"
    )

    glued_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/file.ts+src/other.ts to fix them"},
    ])
    result = steps_with_bad_paths(glued_plan, tmp_path)
    assert result == [("test-cluster", 1, ["src/file.ts", "src/other.ts"])]

    suffixed_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/file.ts:42+src/other.ts to fix them"},
    ])
    assert steps_with_bad_paths(suffixed_plan, tmp_path) == [
        ("test-cluster", 1, ["src/file.ts:42", "src/other.ts"])
    ]

    for glued_path in ("src/file.ts", "src/other.ts"):
        glued_existing = tmp_path.joinpath(*glued_path.split("/"))
        glued_existing.parent.mkdir(parents=True, exist_ok=True)
        glued_existing.write_text("export {}")
    assert steps_with_bad_paths(glued_plan, tmp_path) == []


@pytest.mark.parametrize(
    ("detail_path", "reported_paths"),
    [
        ("src/file.ts+other.ts", ["src/file.ts", "other.ts"]),
        ("file.ts+src/other.ts", ["file.ts", "src/other.ts"]),
        ("file.ts+other.ts", ["file.ts", "other.ts"]),
        ("src/a.ts+b.ts+c/d.ts", ["src/a.ts", "b.ts", "c/d.ts"]),
        ("src/a.ts+b/c.ts", ["src/a.ts", "b/c.ts"]),
        ("x/y.ts+z/a.py+w.ts", ["x/y.ts", "z/a.py", "w.ts"]),
        ("src/file.ts:42+other.ts", ["src/file.ts:42", "other.ts"]),
        ("file.ts:42+src/other.ts", ["file.ts:42", "src/other.ts"]),
    ],
)
def test_steps_with_bad_paths_plus_glued_paths_split_in_every_segment_position(
    tmp_path: Path, detail_path: str, reported_paths: list[str]
) -> None:
    """A non-trailing plus ends each completed glued path, directory prefix or not."""
    plan = _plan_with_steps([
        {"title": "fix", "detail": f"Update {detail_path} to fix them"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == [
        ("test-cluster", 1, reported_paths)
    ]

    _materialize_path(tmp_path, reported_paths[0])
    _materialize_path(tmp_path, reported_paths[1])
    if len(reported_paths) > 2:
        _materialize_path(tmp_path, reported_paths[2])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_plus_in_stem_and_lone_bare_names_do_not_split(tmp_path: Path) -> None:
    """A plus before any extension dot is part of the name; a lone bare filename is not a path."""
    for detail_path in ("src/a+b.ts", "src/file+docs/report.ts"):
        missing_plan = _plan_with_steps([
            {"title": "fix", "detail": f"Update {detail_path} to fix it"},
        ])
        _assert_single_bad_path(steps_with_bad_paths(missing_plan, tmp_path), detail_path)

        existing = tmp_path.joinpath(*detail_path.split("/"))
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text("content")
        plan = _plan_with_steps([
            {"title": "fix", "detail": f"Update {detail_path} to fix it"},
        ])
        assert steps_with_bad_paths(plan, tmp_path) == []
        existing.unlink()

    bare_plan = _plan_with_steps([
        {"title": "fix", "detail": "Update file.ts via os.path.join now"},
    ])
    assert steps_with_bad_paths(bare_plan, tmp_path) == []


def test_steps_with_bad_paths_long_slash_heavy_detail_completes_quickly(tmp_path: Path) -> None:
    """A long slash-heavy detail with no paths finishes promptly, without quadratic retry."""
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update " + "a/" * 8000 + " to fix the bug"},
    ])
    start = time.perf_counter()
    result = steps_with_bad_paths(plan, tmp_path)
    elapsed = time.perf_counter() - start
    assert result == []
    assert elapsed < 1.0


def test_steps_with_bad_paths_auto_cluster_skipped(tmp_path: Path) -> None:
    """Auto clusters should be skipped."""
    plan = {
        "clusters": {
            "auto-cluster": {
                "auto": True,
                "issue_ids": ["review::a::b"],
                "action_steps": [{"title": "fix", "detail": "Update src/bad.ts"}],
            }
        }
    }
    result = steps_with_bad_paths(plan, tmp_path)
    assert result == []


@pytest.mark.parametrize("target_exists", [True, False])
def test_steps_with_bad_paths_parent_escape(tmp_path: Path, target_exists: bool) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside" / "src"
    outside.mkdir(parents=True)
    if target_exists:
        (outside / "token.json").write_text("{}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update ../outside/src/token.json to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, repo)
    _assert_single_bad_path(result, "../outside/src/token.json")


def test_path_exists_or_alt_exists_bad_paths_absolute_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo with spaces"
    repo.mkdir()
    outside_file = tmp_path / "outside with spaces" / "src" / "token.json"
    outside_file.parent.mkdir(parents=True)
    outside_file.write_text("{}")
    assert not _path_exists_or_alt_exists(repo, str(outside_file))


def test_steps_with_bad_paths_prefix_sibling_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    sibling_file = tmp_path / "repo-evil" / "src" / "token.json"
    sibling_file.parent.mkdir(parents=True)
    sibling_file.write_text("{}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update ../repo-evil/src/token.json to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, repo)
    _assert_single_bad_path(result, "../repo-evil/src/token.json")


def test_steps_with_bad_paths_symlink_directory_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    outside = tmp_path / "outside" / "src"
    outside.mkdir(parents=True)
    (outside / "token.json").write_text("{}")
    _symlink_or_skip(repo / "src" / "escape", outside, target_is_directory=True)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/escape/token.json to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, repo)
    _assert_single_bad_path(result, "src/escape/token.json")


def test_steps_with_bad_paths_symlink_file_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    outside_file = tmp_path / "outside" / "src" / "token.json"
    outside_file.parent.mkdir(parents=True)
    outside_file.write_text("{}")
    _symlink_or_skip(repo / "src" / "token.json", outside_file)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/token.json to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, repo)
    _assert_single_bad_path(result, "src/token.json")


def test_steps_with_bad_paths_alternate_symlink_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    outside_file = tmp_path / "outside" / "src" / "token.tsx"
    outside_file.parent.mkdir(parents=True)
    outside_file.write_text("export {}")
    _symlink_or_skip(repo / "src" / "alt.tsx", outside_file)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/alt.ts to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, repo)
    _assert_single_bad_path(result, "src/alt.ts")


def test_steps_with_bad_paths_escaping_parent_alternate_symlink(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    outside = tmp_path / "outside" / "src"
    outside.mkdir(parents=True)
    (outside / "token.tsx").write_text("export {}")
    _symlink_or_skip(repo / "src" / "escape", outside, target_is_directory=True)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/escape/token.ts to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, repo)
    _assert_single_bad_path(result, "src/escape/token.ts")


def test_steps_with_bad_paths_symlink_loop_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop-induced stat failure is a bad path, not a raised exception."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    loop = repo / "src" / "loop.ts"
    _symlink_or_skip(loop, Path("loop.tsx"))
    _symlink_or_skip(loop.with_suffix(".tsx"), Path("loop.ts"))
    real_exists = Path.exists

    def fail_loop_stat(path: Path) -> bool:
        if path.name in {"loop.ts", "loop.tsx"}:
            raise OSError("symlink loop")
        return real_exists(path)

    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/loop.ts to fix the bug"},
    ])
    with monkeypatch.context() as patch:
        patch.setattr(Path, "exists", fail_loop_stat)
        result = steps_with_bad_paths(plan, repo)
    _assert_single_bad_path(result, "src/loop.ts")


@pytest.mark.parametrize(
    ("detail_path", "matched_path"),
    [
        ("/outside/src/token.json", "/outside/src/token.json"),
        ("//server/share/src/token.json", "//server/share/src/token.json"),
        ("C:/outside/src/token.json", "/outside/src/token.json"),
        ("//file.py", "//file.py"),
        ("///file.py", "///file.py"),
        ("a//file.py", "a//file.py"),
    ],
)
def test_steps_with_bad_paths_rooted_spellings(
    tmp_path: Path, detail_path: str, matched_path: str
) -> None:
    plan = _plan_with_steps([
        {"title": "fix", "detail": f"Update {detail_path} to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, tmp_path)
    _assert_single_bad_path(result, matched_path)


def test_steps_with_bad_paths_lone_rooted_filename_not_extracted(tmp_path: Path) -> None:
    """A lone leading slash with no directory segment is not extracted as a path."""
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update /file.py to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_never_probes_outside_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo with spaces"
    (repo / "src").mkdir(parents=True)
    inside_file = repo / "src" / "inside.ts"
    inside_file.write_text("export {}")
    outside = tmp_path / "outside with spaces" / "src"
    outside.mkdir(parents=True)
    outside_file = outside / "token.json"
    outside_file.write_text("{}")
    (outside / "token.tsx").write_text("export {}")
    sibling_file = tmp_path / "repo-evil" / "src" / "token.json"
    sibling_file.parent.mkdir(parents=True)
    sibling_file.write_text("{}")
    _symlink_or_skip(repo / "src" / "escape", outside, target_is_directory=True)
    _symlink_or_skip(repo / "src" / "direct.ts", outside_file)
    _symlink_or_skip(repo / "src" / "alt.tsx", outside / "token.tsx")
    root = repo.resolve()
    real_exists = Path.exists
    probed: list[Path] = []

    def guarded_exists(path: Path) -> bool:
        resolved = path.resolve()
        assert resolved.is_relative_to(root), f"existence probe escaped root: {path}"
        assert path == resolved, f"existence probe was not canonical: {path}"
        probed.append(resolved)
        return real_exists(path)

    bad_paths = [
        "../outside/src/token.json",
        "../repo-evil/src/token.json",
        "src/escape/token.json",
        "src/direct.ts",
        "src/alt.ts",
        "src/escape/token.ts",
        "/outside/src/token.json",
        "//server/share/src/token.json",
    ]
    detail = "Update " + " ".join(["src/inside.ts", *bad_paths]) + " to fix the bug"
    plan = _plan_with_steps([{"title": "fix", "detail": detail}])
    with monkeypatch.context() as patch:
        patch.setattr(Path, "exists", guarded_exists)
        assert not _path_exists_or_alt_exists(repo, str(outside_file))
        assert _path_exists_or_alt_exists(repo, str(inside_file))
        result = steps_with_bad_paths(plan, repo)
        assert result == [("test-cluster", 1, bad_paths)]
        assert inside_file.resolve() in probed
        assert outside_file.resolve() not in probed


@pytest.mark.parametrize("suffix", [":10", ":10-20", ":10:20"])
def test_steps_with_bad_paths_line_suffixes(tmp_path: Path, suffix: str) -> None:
    source = tmp_path / "src" / "foo.ts"
    source.parent.mkdir()
    source.write_text("export {}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": f"Update src/foo.ts{suffix} to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_supabase(tmp_path: Path) -> None:
    migration = tmp_path / "supabase" / "migrations" / "001.sql"
    migration.parent.mkdir(parents=True)
    migration.write_text("select 1;")
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update supabase/migrations/001.sql:10 to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


@pytest.mark.parametrize(
    ("referenced", "existing"),
    [
        ("src/foo.ts", "src/foo.tsx"),
        ("src/foo.tsx", "src/foo.ts"),
        ("src/foo.js", "src/foo.jsx"),
        ("src/foo.jsx", "src/foo.js"),
    ],
)
def test_steps_with_bad_paths_all_extension_swaps(
    tmp_path: Path, referenced: str, existing: str
) -> None:
    source = tmp_path / existing
    source.parent.mkdir()
    source.write_text("export {}")
    plan = _plan_with_steps([
        {"title": "fix", "detail": f"Update {referenced} to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_path_exists_or_alt_exists_bad_paths_absolute_inside(tmp_path: Path) -> None:
    repo = tmp_path / "repo with spaces"
    source = repo / "src" / "foo.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export {}")
    assert _path_exists_or_alt_exists(repo, str(source))


@pytest.mark.parametrize(
    ("link_path", "target_path", "detail", "target_is_directory"),
    [
        ("src/link.ts", "src/foo.ts", "src/link.ts", False),
        ("src/linked", "real", "src/linked/foo.ts", True),
    ],
)
def test_steps_with_bad_paths_in_root_symlink(
    tmp_path: Path,
    link_path: str,
    target_path: str,
    detail: str,
    target_is_directory: bool,
) -> None:
    target = tmp_path / target_path
    if target_is_directory:
        target.mkdir()
        (target / "foo.ts").write_text("export {}")
    else:
        target.parent.mkdir(parents=True)
        target.write_text("export {}")
    link = tmp_path / link_path
    link.parent.mkdir(parents=True, exist_ok=True)
    _symlink_or_skip(link, target, target_is_directory=target_is_directory)
    plan = _plan_with_steps([{"title": "fix", "detail": f"Update {detail} to fix"}])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_missing_in_root_symlink_target(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    _symlink_or_skip(tmp_path / "src" / "dangling.ts", Path("missing.ts"))
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/dangling.ts to fix the bug"},
    ])
    result = steps_with_bad_paths(plan, tmp_path)
    _assert_single_bad_path(result, "src/dangling.ts")


def test_steps_with_bad_paths_cwd_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    source = repo / "src" / "foo.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export {}")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/foo.ts to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, repo) == []


def test_steps_with_bad_paths_normalized_parent_inside(tmp_path: Path) -> None:
    source = tmp_path / "src" / "foo.ts"
    source.parent.mkdir()
    source.write_text("export {}")
    (source.parent / "nested").mkdir()
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/nested/../foo.ts to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_with_bad_paths_symlinked_root(tmp_path: Path) -> None:
    real_repo = tmp_path / "real"
    source = real_repo / "src" / "foo.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export {}")
    alias = tmp_path / "alias"
    _symlink_or_skip(alias, real_repo, target_is_directory=True)
    plan = _plan_with_steps([
        {"title": "fix", "detail": "Update src/foo.ts to fix the bug"},
    ])
    assert steps_with_bad_paths(plan, alias) == []


@pytest.mark.parametrize("error_type", [OSError, RuntimeError, ValueError])
def test_steps_with_bad_paths_root_resolution_errors_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
) -> None:
    source = tmp_path / "src" / "foo.ts"
    source.parent.mkdir()
    source.write_text("export {}")
    real_resolve = Path.resolve

    def fail_root(path: Path, *args, **kwargs) -> Path:
        if path == tmp_path:
            raise error_type("root resolution failed")
        return real_resolve(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", fail_root)
        assert not _path_exists_or_alt_exists(tmp_path, "src/foo.ts")


@pytest.mark.parametrize("error_type", [OSError, RuntimeError, ValueError])
def test_steps_with_bad_paths_candidate_resolution_errors_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
) -> None:
    source = tmp_path / "src" / "foo.ts"
    source.parent.mkdir()
    source.write_text("export {}")
    canonical_source = source.resolve()
    real_resolve = Path.resolve

    def fail_candidate(path: Path, *args, **kwargs) -> Path:
        if path == canonical_source:
            raise error_type("candidate resolution failed")
        return real_resolve(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", fail_candidate)
        assert not _path_exists_or_alt_exists(tmp_path, "src/foo.ts")


@pytest.mark.parametrize("error_type", [OSError, RuntimeError, ValueError])
def test_steps_with_bad_paths_exists_errors_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
) -> None:
    source = tmp_path / "src" / "foo.ts"
    source.parent.mkdir()
    source.write_text("export {}")
    canonical_source = source.resolve()
    real_exists = Path.exists

    def fail_stat(path: Path) -> bool:
        if path == canonical_source:
            raise error_type("stat failed")
        return real_exists(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "exists", fail_stat)
        assert not _path_exists_or_alt_exists(tmp_path, "src/foo.ts")


@pytest.mark.parametrize("failure", ["resolve", "exists"])
def test_steps_with_bad_paths_tries_alternate_after_candidate_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    source = tmp_path / "src" / "foo.ts"
    source.parent.mkdir()
    source.with_suffix(".tsx").write_text("export {}")
    canonical_source = source.resolve()
    with monkeypatch.context() as patch:
        if failure == "resolve":
            real_resolve = Path.resolve

            def fail_candidate(path: Path, *args, **kwargs) -> Path:
                if path == canonical_source:
                    raise RuntimeError("candidate resolution failed")
                return real_resolve(path, *args, **kwargs)

            patch.setattr(Path, "resolve", fail_candidate)
        else:
            real_exists = Path.exists

            def fail_stat(path: Path) -> bool:
                if path == canonical_source:
                    raise OSError("stat failed")
                return real_exists(path)

            patch.setattr(Path, "exists", fail_stat)
        plan = _plan_with_steps([
            {"title": "fix", "detail": "Update src/foo.ts to fix the bug"},
        ])
        assert steps_with_bad_paths(plan, tmp_path) == []


def test_steps_without_effort_all_tagged() -> None:
    """Steps with effort tags should not be flagged."""
    plan = _plan_with_steps([
        {"title": "step 1", "effort": "small"},
        {"title": "step 2", "effort": "large"},
    ])
    result = steps_without_effort(plan)
    assert result == []


def test_steps_without_effort_missing() -> None:
    """Steps without effort tags should be flagged."""
    plan = _plan_with_steps([
        {"title": "step 1", "effort": "small"},
        {"title": "step 2"},
        {"title": "step 3"},
    ])
    result = steps_without_effort(plan)
    assert len(result) == 1
    name, missing, total = result[0]
    assert name == "test-cluster"
    assert missing == 2
    assert total == 3


def test_steps_without_effort_invalid_tag() -> None:
    """Invalid effort values should be flagged as missing."""
    plan = _plan_with_steps([{"title": "step 1", "effort": "huge"}])
    result = steps_without_effort(plan)
    assert len(result) == 1


def test_cluster_file_overlaps_detected() -> None:
    """Two clusters referencing the same file should be reported."""
    plan = {
        "clusters": {
            "cluster-a": {
                "issue_ids": ["review::a::b"],
                "action_steps": [{"title": "fix", "detail": "Update src/shared.ts"}],
            },
            "cluster-b": {
                "issue_ids": ["review::c::d"],
                "action_steps": [{"title": "fix", "detail": "Refactor src/shared.ts"}],
            },
        }
    }
    result = cluster_file_overlaps(plan)
    assert len(result) == 1
    a, b, files = result[0]
    assert "src/shared.ts" in files


def test_cluster_file_overlaps_none() -> None:
    """Clusters with no overlapping files should be clean."""
    plan = {
        "clusters": {
            "cluster-a": {
                "issue_ids": ["review::a::b"],
                "action_steps": [{"title": "fix", "detail": "Update src/foo.ts"}],
            },
            "cluster-b": {
                "issue_ids": ["review::c::d"],
                "action_steps": [{"title": "fix", "detail": "Refactor src/bar.ts"}],
            },
        }
    }
    result = cluster_file_overlaps(plan)
    assert result == []


def test_cluster_file_overlaps_auto_excluded() -> None:
    """Auto clusters should be excluded from overlap detection."""
    plan = {
        "clusters": {
            "auto-a": {
                "auto": True,
                "issue_ids": ["review::a::b"],
                "action_steps": [{"title": "fix", "detail": "Update src/shared.ts"}],
            },
            "cluster-b": {
                "issue_ids": ["review::c::d"],
                "action_steps": [{"title": "fix", "detail": "Refactor src/shared.ts"}],
            },
        }
    }
    result = cluster_file_overlaps(plan)
    assert result == []


def test_depends_on_persisted(monkeypatch, capsys, tmp_path: Path) -> None:
    """--depends-on should persist on cluster dict."""
    from amussis.app.commands.plan.cluster import dispatch as cluster_handlers

    test_plan = {
        "clusters": {
            "cluster-a": {"issue_ids": ["review::a::b"], "action_steps": []},
            "cluster-b": {"issue_ids": ["review::c::d"], "action_steps": []},
        },
        "queue_order": [],
        "execution_log": [],
    }
    saved_plans: list[dict] = []
    monkeypatch.setattr(cluster_update_mod, "load_plan", lambda: test_plan)
    monkeypatch.setattr(cluster_update_mod, "save_plan", lambda p: saved_plans.append(p))
    monkeypatch.setattr(cluster_update_mod, "append_log_entry", lambda *a, **kw: None)

    args = argparse.Namespace(
        cluster_name="cluster-b",
        description=None, steps=None, steps_file=None,
        add_step=None, detail=None, update_step=None,
        remove_step=None, done_step=None, undone_step=None,
        priority=None, effort=None, depends_on=["cluster-a"],
        issue_refs=None, state=None,
    )
    cluster_handlers._cmd_cluster_update(args)
    assert test_plan["clusters"]["cluster-b"]["depends_on_clusters"] == ["cluster-a"]


def test_depends_on_invalid_cluster(monkeypatch, capsys) -> None:
    """--depends-on with invalid cluster name should error."""
    from amussis.app.commands.plan.cluster import dispatch as cluster_handlers

    test_plan = {
        "clusters": {
            "cluster-a": {"issue_ids": ["review::a::b"], "action_steps": []},
        },
        "queue_order": [],
        "execution_log": [],
    }
    monkeypatch.setattr(cluster_update_mod, "load_plan", lambda: test_plan)

    args = argparse.Namespace(
        cluster_name="cluster-a",
        description=None, steps=None, steps_file=None,
        add_step=None, detail=None, update_step=None,
        remove_step=None, done_step=None, undone_step=None,
        priority=None, effort=None, depends_on=["nonexistent"],
        issue_refs=None, state=None,
    )
    with pytest.raises(UsageError, match="nonexistent"):
        cluster_handlers._cmd_cluster_update(args)
    captured = capsys.readouterr()
    assert captured.out == ""


def test_effort_persisted_add_step(monkeypatch, capsys) -> None:
    """--effort should persist on new step."""
    from amussis.app.commands.plan.cluster import dispatch as cluster_handlers

    test_plan = {
        "clusters": {
            "cluster-a": {"issue_ids": ["review::a::b"], "action_steps": []},
        },
        "queue_order": [],
        "execution_log": [],
    }
    monkeypatch.setattr(cluster_update_mod, "load_plan", lambda: test_plan)
    monkeypatch.setattr(cluster_update_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(cluster_update_mod, "append_log_entry", lambda *a, **kw: None)

    args = argparse.Namespace(
        cluster_name="cluster-a",
        description=None, steps=None, steps_file=None,
        add_step="Fix the thing", detail="Details here",
        update_step=None, remove_step=None,
        done_step=None, undone_step=None,
        priority=None, effort="small", depends_on=None,
        issue_refs=None, state=None,
    )
    cluster_handlers._cmd_cluster_update(args)
    steps = test_plan["clusters"]["cluster-a"]["action_steps"]
    assert len(steps) == 1
    assert steps[0]["effort"] == "small"


def test_effort_persisted_update_step(monkeypatch, capsys) -> None:
    """--effort should persist on updated step."""
    from amussis.app.commands.plan.cluster import dispatch as cluster_handlers

    test_plan = {
        "clusters": {
            "cluster-a": {
                "issue_ids": ["review::a::b"],
                "action_steps": [{"title": "old step"}],
            },
        },
        "queue_order": [],
        "execution_log": [],
    }
    monkeypatch.setattr(cluster_update_mod, "load_plan", lambda: test_plan)
    monkeypatch.setattr(cluster_update_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(cluster_update_mod, "append_log_entry", lambda *a, **kw: None)

    args = argparse.Namespace(
        cluster_name="cluster-a",
        description=None, steps=None, steps_file=None,
        add_step=None, detail="New detail",
        update_step=1, remove_step=None,
        done_step=None, undone_step=None,
        priority=None, effort="medium", depends_on=None,
        issue_refs=None, state=None,
    )
    cluster_handlers._cmd_cluster_update(args)
    steps = test_plan["clusters"]["cluster-a"]["action_steps"]
    assert steps[0]["effort"] == "medium"
    assert steps[0]["detail"] == "New detail"


def test_long_title_warning(monkeypatch, capsys) -> None:
    """Long step title should trigger warning."""
    from amussis.app.commands.plan.cluster import dispatch as cluster_handlers

    test_plan = {
        "clusters": {
            "cluster-a": {"issue_ids": ["review::a::b"], "action_steps": []},
        },
        "queue_order": [],
        "execution_log": [],
    }
    monkeypatch.setattr(cluster_update_mod, "load_plan", lambda: test_plan)
    monkeypatch.setattr(cluster_update_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(cluster_update_mod, "append_log_entry", lambda *a, **kw: None)

    long_title = "x" * 200
    args = argparse.Namespace(
        cluster_name="cluster-a",
        description=None, steps=None, steps_file=None,
        add_step=long_title, detail=None,
        update_step=None, remove_step=None,
        done_step=None, undone_step=None,
        priority=None, effort=None, depends_on=None,
        issue_refs=None, state=None,
    )
    cluster_handlers._cmd_cluster_update(args)
    captured = capsys.readouterr()
    assert "Warning" in captured.out
    assert "200 chars" in captured.out


def test_short_title_no_warning(monkeypatch, capsys) -> None:
    """Short step title should not trigger warning."""
    from amussis.app.commands.plan.cluster import dispatch as cluster_handlers

    test_plan = {
        "clusters": {
            "cluster-a": {"issue_ids": ["review::a::b"], "action_steps": []},
        },
        "queue_order": [],
        "execution_log": [],
    }
    monkeypatch.setattr(cluster_update_mod, "load_plan", lambda: test_plan)
    monkeypatch.setattr(cluster_update_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(cluster_update_mod, "append_log_entry", lambda *a, **kw: None)

    args = argparse.Namespace(
        cluster_name="cluster-a",
        description=None, steps=None, steps_file=None,
        add_step="Fix the thing", detail=None,
        update_step=None, remove_step=None,
        done_step=None, undone_step=None,
        priority=None, effort=None, depends_on=None,
        issue_refs=None, state=None,
    )
    cluster_handlers._cmd_cluster_update(args)
    captured = capsys.readouterr()
    assert "Warning" not in captured.out


def test_issue_refs_persisted_add_step(monkeypatch, capsys) -> None:
    """--issue-refs should persist on new step."""
    from amussis.app.commands.plan.cluster import dispatch as cluster_handlers

    test_plan = {
        "clusters": {
            "cluster-a": {"issue_ids": ["review::a::b"], "action_steps": []},
        },
        "queue_order": [],
        "execution_log": [],
    }
    monkeypatch.setattr(cluster_update_mod, "load_plan", lambda: test_plan)
    monkeypatch.setattr(cluster_update_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(cluster_update_mod, "append_log_entry", lambda *a, **kw: None)

    args = argparse.Namespace(
        cluster_name="cluster-a",
        description=None, steps=None, steps_file=None,
        add_step="Fix the thing", detail="Details",
        update_step=None, remove_step=None,
        done_step=None, undone_step=None,
        priority=None, effort=None, depends_on=None,
        issue_refs=["review::a::b", "review::c::d"], state=None,
    )
    cluster_handlers._cmd_cluster_update(args)
    steps = test_plan["clusters"]["cluster-a"]["action_steps"]
    assert steps[0]["issue_refs"] == ["review::a::b", "review::c::d"]


def test_steps_missing_issue_refs() -> None:
    """Steps without issue_refs should be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import steps_missing_issue_refs

    plan = _plan_with_steps([
        {"title": "step 1", "detail": "fix things", "issue_refs": ["review::a::b"]},
        {"title": "step 2", "detail": "fix more things"},
    ])
    result = steps_missing_issue_refs(plan)
    assert len(result) == 1
    name, missing, total = result[0]
    assert name == "test-cluster"
    assert missing == 1
    assert total == 2


def test_steps_missing_issue_refs_all_have_refs() -> None:
    """Steps with issue_refs should not be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import steps_missing_issue_refs

    plan = _plan_with_steps([
        {"title": "step 1", "detail": "fix things", "issue_refs": ["review::a::b"]},
    ])
    result = steps_missing_issue_refs(plan)
    assert result == []


def test_steps_with_vague_detail_flagged(tmp_path: Path) -> None:
    """Short detail with no file paths should be flagged as vague."""
    from amussis.engine._plan.triage.validation.enrich_checks import steps_with_vague_detail

    plan = _plan_with_steps([{"title": "fix", "detail": "Fix the error handling"}])
    result = steps_with_vague_detail(plan, tmp_path)
    assert len(result) == 1
    name, step_num, title = result[0]
    assert name == "test-cluster"
    assert step_num == 1


def test_steps_with_vague_detail_ok_with_path(tmp_path: Path) -> None:
    """Short detail with a file path should not be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import steps_with_vague_detail

    plan = _plan_with_steps([{"title": "fix", "detail": "Fix src/foo.ts error"}])
    result = steps_with_vague_detail(plan, tmp_path)
    assert result == []


def test_steps_with_vague_detail_flags_long_without_path(tmp_path: Path) -> None:
    """Length no longer substitutes for a path: long path-less detail is flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import steps_with_vague_detail

    plan = _plan_with_steps([{"title": "fix", "detail": "x" * 80}])
    result = steps_with_vague_detail(plan, tmp_path)
    assert len(result) == 1


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ("Fix src/app.py now", ["src/app.py"]),
        ("See docs/README.md for context", ["docs/README.md"]),
        (r"Fix src\app.py now", ["src/app.py"]),
        ("Fix src/app.py:42", ["src/app.py:42"]),
        ("Touch src/app.py+src/other.py", ["src/app.py", "src/other.py"]),
        ("Touch src/app.py+other.py", ["src/app.py", "other.py"]),
        ("See README.md", []),
        ("Update src/dir", []),
        ("Fix file.py", []),
        ("", []),
        ("See https://example.com/src/app.py", []),
        ("See example.com/src/app.py", []),
    ],
)
def test_detail_paths_truth_table(detail: str, expected: list[str]) -> None:
    """Only a slashed path to an extension-bearing file counts as a path.

    Extensionless paths, bare filenames, and URLs do not count; a
    plus-resumed candidate after a counted path may be bare (the
    validator's documented resumed-candidate rule).
    """
    assert _detail_paths(detail) == expected


def test_enrich_prompt_states_the_validator_path_contract() -> None:
    """The enrich prompt must state the same path contract as the validator."""
    from amussis.app.commands.plan.triage.prompts.stage_prompts_instruction_blocks import (
        _enrich_instructions,
    )

    prompt = _enrich_instructions()
    assert "slashed path to an extension-bearing file" in prompt
    assert "extensionless" in prompt
    assert "(src/... or supabase/...)" not in prompt


def test_steps_referencing_skipped_issues() -> None:
    """Steps with issue_refs pointing to wontfixed issues should be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import steps_referencing_skipped_issues

    plan = _plan_with_steps([
        {"title": "fix", "detail": "d", "issue_refs": ["review::a::b", "review::skipped::c"]},
    ])
    plan["wontfix"] = {"review::skipped::c": {"reason": "false positive"}}
    result = steps_referencing_skipped_issues(plan)
    assert len(result) == 1
    name, step_num, stale = result[0]
    assert "review::skipped::c" in stale


def test_steps_referencing_skipped_issues_clean() -> None:
    """Steps with no skipped refs should not be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import steps_referencing_skipped_issues

    plan = _plan_with_steps([
        {"title": "fix", "detail": "d", "issue_refs": ["review::a::b"]},
    ])
    plan["wontfix"] = {}
    result = steps_referencing_skipped_issues(plan)
    assert result == []


def test_directory_scatter_detected() -> None:
    """Cluster with steps spanning 5+ directories should be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import clusters_with_directory_scatter

    plan = _plan_with_steps([
        {"title": "s1", "detail": "Fix src/domains/billing/hooks/useAutoTopup.ts"},
        {"title": "s2", "detail": "Fix src/domains/media-lightbox/hooks/useShare.ts"},
        {"title": "s3", "detail": "Fix src/shared/hooks/useTimestamp.ts"},
        {"title": "s4", "detail": "Fix src/tools/travel-between-images/components/Timeline.tsx"},
        {"title": "s5", "detail": "Fix src/tools/edit-images/hooks/useInline.ts"},
        {"title": "s6", "detail": "Fix src/features/tasks/components/TaskPane.tsx"},
    ])
    result = clusters_with_directory_scatter(plan)
    assert len(result) == 1
    name, dir_count, _ = result[0]
    assert name == "test-cluster"
    assert dir_count >= 5


def test_directory_scatter_not_flagged_few_dirs() -> None:
    """Cluster with steps in few directories should not be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import clusters_with_directory_scatter

    plan = _plan_with_steps([
        {"title": "s1", "detail": "Fix src/domains/billing/hooks/useAutoTopup.ts"},
        {"title": "s2", "detail": "Fix src/domains/billing/components/Credits.tsx"},
        {"title": "s3", "detail": "Fix src/domains/billing/types.ts"},
    ])
    result = clusters_with_directory_scatter(plan)
    assert result == []


def test_high_step_ratio_detected() -> None:
    """Cluster with more steps than issues should be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import clusters_with_high_step_ratio

    plan = {
        "clusters": {
            "test-cluster": {
                "issue_ids": ["r1", "r2", "r3"],
                "action_steps": [
                    {"title": "s1"}, {"title": "s2"}, {"title": "s3"}, {"title": "s4"},
                ],
            }
        }
    }
    result = clusters_with_high_step_ratio(plan)
    assert len(result) == 1
    name, steps, issues, ratio = result[0]
    assert name == "test-cluster"
    assert steps == 4
    assert issues == 3
    assert ratio > 1.0


def test_high_step_ratio_ok() -> None:
    """Cluster with fewer steps than issues should not be flagged."""
    from amussis.engine._plan.triage.validation.enrich_checks import clusters_with_high_step_ratio

    plan = {
        "clusters": {
            "test-cluster": {
                "issue_ids": ["r1", "r2", "r3", "r4"],
                "action_steps": [
                    {"title": "s1"}, {"title": "s2"},
                ],
            }
        }
    }
    result = clusters_with_high_step_ratio(plan)
    assert result == []


def test_high_step_ratio_skips_small_clusters() -> None:
    """Small clusters (< 3 issues) should not be checked."""
    from amussis.engine._plan.triage.validation.enrich_checks import clusters_with_high_step_ratio

    plan = {
        "clusters": {
            "test-cluster": {
                "issue_ids": ["r1", "r2"],
                "action_steps": [
                    {"title": "s1"}, {"title": "s2"}, {"title": "s3"},
                ],
            }
        }
    }
    result = clusters_with_high_step_ratio(plan)
    assert result == []


def test_auto_start_preserves_existing_stages(monkeypatch, capsys) -> None:
    """Auto-start in stage commands should NOT clear existing triage_stages."""
    import amussis.app.commands.plan.triage.stages.observe as observe_flow

    existing_stages = {
        "observe": {"report": "analysis", "confirmed_at": "2026-01-01"},
        "reflect": {"report": "strategy", "confirmed_at": "2026-01-01"},
    }
    test_plan = {
        "queue_order": [],
        "epic_triage_meta": {"triage_stages": dict(existing_stages)},
        "clusters": {},
        "execution_log": [],
    }

    saved_plans = []
    monkeypatch.setattr(
        observe_flow, "has_triage_in_queue", lambda p: False,
    )
    monkeypatch.setattr(
        observe_flow, "inject_triage_stages", lambda p: None,
    )

    class FakeRuntime:
        def __init__(self):
            self.state = {"issues": {}}

    class FakeServices:
        def command_runtime(self, args):
            return FakeRuntime()
        def load_plan(self):
            return test_plan
        def save_plan(self, p):
            saved_plans.append(dict(p))
        def collect_triage_input(self, plan, state):
            from types import SimpleNamespace
            return SimpleNamespace(review_issues={}, resolved_issues={})
        def extract_issue_citations(self, report, valid_ids):
            return set()
        def append_log_entry(self, plan, action, **kw):
            pass

    args = argparse.Namespace(report="x" * 200, stage="observe")
    with pytest.raises(PlanGateBlockedError) as excinfo:
        observe_flow._cmd_stage_observe(args, services=FakeServices())

    assert excinfo.value.exit_code == 3
    assert "Cannot observe: strategize stage not complete." in str(excinfo.value)
    assert "Cannot observe" not in capsys.readouterr().out

    meta = test_plan["epic_triage_meta"]
    assert "observe" in meta["triage_stages"]
    assert "reflect" in meta["triage_stages"]
    assert meta["triage_stages"] != {}


