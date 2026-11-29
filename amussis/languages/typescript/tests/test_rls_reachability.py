"""Reachability proof for the SQL security phase through the real scan feed.

The RLS-bypass check sat behind ``if filepath.endswith(".sql")`` in the
TypeScript security detector while no production feed could ever hand it a
``.sql`` file: ``.sql`` is in no language plugin's ``extensions``, so
``file_finder`` never yields one. The only callers that passed SQL text were
unit tests constructing the file list by hand — a check its own harness has to
force-feed is not coverage, and a project could ship an unguarded
``CREATE VIEW`` under ``supabase/migrations/`` while the scan reported the
security dimension clean.

These tests drive the production feed only: the phase is looked up from
``TypeScriptConfig().phases`` and invoked exactly as ``_run_phases`` does, and
discovery happens inside the phase. None of them call ``_check_rls_bypass`` or
hand-build a file list for ``detect_ts_security`` — that is the same trap that
hid the gap.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis.base.discovery.source import find_sql_files
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages.typescript import TypeScriptConfig
from amussis.languages.typescript.detectors.io import iter_typescript_sources

UNGUARDED_VIEW = "CREATE VIEW public.users_public AS SELECT * FROM users;\n"


def _write_project(root: Path) -> None:
    (root / "src" / "app").mkdir(parents=True)
    (root / "supabase" / "migrations").mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"name": "app"}), encoding="utf-8")
    (root / "src" / "app" / "page.tsx").write_text(
        "export default function Page() {\n  return <div>ok</div>;\n}\n",
        encoding="utf-8",
    )
    (root / "supabase" / "migrations" / "0001_init.sql").write_text(
        UNGUARDED_VIEW, encoding="utf-8"
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A TypeScript project with a Supabase migration the feed must reach."""
    root = tmp_path / "proj"
    _write_project(root)
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return root


def _sql_phase(cfg: TypeScriptConfig):
    phases = [p for p in cfg.phases if p.label == "SQL security"]
    assert len(phases) == 1, "the SQL security phase must be registered exactly once"
    return phases[0]


def _rls_issues(issues: list[dict]) -> list[dict]:
    return [i for i in issues if i["detail"].get("kind") == "rls_bypass_views"]


def test_sql_phase_reaches_migrations_through_the_real_feed(project):
    """A migration the TS feed cannot see is still reported, as a security issue."""
    cfg = TypeScriptConfig()
    phase = _sql_phase(cfg)

    issues, potentials = phase.run(project, make_lang_run(cfg))

    rls = _rls_issues(issues)
    assert rls, "an unguarded CREATE VIEW in supabase/migrations must be reported"
    issue = rls[0]
    assert issue["detector"] == "security"
    assert issue["file"] == "supabase/migrations/0001_init.sql"
    assert issue["detail"]["line"] == 1
    assert issue["zone"] == "production"
    # The phase charges nothing: _run_phases merges potentials with dict.update,
    # so any {"security": n} here would overwrite the shared phase's denominator.
    assert potentials == {}

    kinds = {i["detail"]["kind"] for i in issues}
    assert "scan_read_error" not in kinds
    # SQL text must only trigger SQL-grammar checks, never TypeScript rules.
    leaked = kinds - {"rls_bypass_views"}
    assert not leaked, f"SQL content reached TypeScript-only rules: {leaked}"


def test_second_scan_finds_new_migration_and_never_touches_the_shared_cache(
    project,
):
    """Fresh discovery each run; the shared security cache is neither read nor written."""
    cfg = TypeScriptConfig()
    lang_run = make_lang_run(cfg)
    phase = _sql_phase(cfg)

    # A stale shared-security payload. The SQL phase must neither consult nor
    # mutate the shared detector cache: if it did, this seeded payload could
    # suppress the finding.
    lang_run.review_cache["detectors"] = {
        "typescript": {
            "security": {
                "files": {
                    "supabase/migrations/0001_init.sql": {
                        "fingerprint": "stale-clean",
                        "results": [],
                    }
                }
            }
        }
    }
    cache_snapshot = repr(lang_run.review_cache)

    issues, potentials = phase.run(project, lang_run)
    assert _rls_issues(issues), (
        "the seeded shared-cache payload must not suppress the SQL finding"
    )

    (project / "supabase" / "migrations" / "0002_view.sql").write_text(
        "CREATE VIEW public.orders_public AS SELECT * FROM orders;\n",
        encoding="utf-8",
    )

    issues_late, potentials_late = phase.run(project, lang_run)
    reported = {i["file"] for i in _rls_issues(issues_late)}
    assert reported == {
        "supabase/migrations/0001_init.sql",
        "supabase/migrations/0002_view.sql",
    }
    assert potentials == potentials_late == {}
    assert repr(lang_run.review_cache) == cache_snapshot, (
        "the SQL phase must neither read nor write the shared detector cache"
    )


def test_subdirectory_scan_from_foreign_cwd_still_reads_and_reports(
    project, tmp_path, monkeypatch
):
    """`--path supabase` from another CWD reports the finding under its project key."""
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)

    cfg = TypeScriptConfig()
    phase = _sql_phase(cfg)
    issues, _potentials = phase.run(project / "supabase", make_lang_run(cfg))

    rls = _rls_issues(issues)
    assert rls, "a sub-directory scan must still read and report the migration"
    assert rls[0]["file"] == "supabase/migrations/0001_init.sql"
    assert all(
        "../" not in i["file"] and not i["file"].startswith("/") for i in issues
    )
    unreadable = [i for i in issues if i["detail"].get("kind") == "scan_read_error"]
    assert not unreadable, (
        "discovery keys are project-root-anchored: reading them at the CWD "
        f"failed for {len(unreadable)} file(s)"
    )


def test_sql_files_are_outside_the_typescript_feed(project):
    """Documents why a supplementary feed exists at all."""
    assert find_sql_files(project) == ["supabase/migrations/0001_init.sql"]

    ts_feed = iter_typescript_sources(project)
    assert "src/app/page.tsx" in ts_feed
    assert "supabase/migrations/0001_init.sql" not in ts_feed
