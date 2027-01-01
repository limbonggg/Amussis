"""Tests for Next.js framework spec integration (TypeScript)."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.engine import scan as plan_scan_mod
from amussis.languages._framework.frameworks.detection import (
    detect_ecosystem_frameworks,
)
from amussis.languages._framework.node.frameworks.nextjs.info import (
    nextjs_info_from_evidence,
)
from amussis.languages._framework.node.frameworks.nextjs.scanners import (
    scan_mixed_router_layout,
    scan_nextjs_app_router_exports_in_pages_router,
    scan_nextjs_async_client_components,
    scan_nextjs_browser_globals_missing_use_client,
    scan_nextjs_client_layouts,
    scan_nextjs_env_leaks_in_client,
    scan_nextjs_navigation_hooks_missing_use_client,
    scan_nextjs_next_document_misuse,
    scan_nextjs_next_head_in_app_router,
    scan_nextjs_pages_api_route_handlers,
    scan_nextjs_pages_router_apis_in_app_router,
    scan_nextjs_pages_router_artifacts_in_app_router,
    scan_nextjs_route_handlers_and_middleware_misuse,
    scan_nextjs_server_exports_in_client,
    scan_nextjs_server_modules_in_pages_router,
    scan_nextjs_server_navigation_apis_in_client,
    scan_nextjs_use_client_not_first,
    scan_nextjs_use_server_in_client,
    scan_nextjs_use_server_not_first,
    scan_rsc_missing_use_client,
)
from amussis.languages.framework import make_lang_run
from amussis.languages.typescript import TypeScriptConfig
from amussis.state_ops import MergeScanOptions, merge_scan
from amussis.state_io import empty_state
from amussis.state_score_snapshot import measured_score_snapshot


@pytest.fixture(autouse=True)
def _root(tmp_path, set_project_root):
    """Point PROJECT_ROOT at the tmp directory via RuntimeContext."""


def _write(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


class _FakeLang(SimpleNamespace):
    zone_map = None
    dep_graph = None
    file_finder = None

    def __init__(self):
        super().__init__(review_cache={}, detector_coverage={}, coverage_warnings=[])


def test_detect_nextjs_present_when_next_dependency_and_app_present(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    _write(tmp_path, "app/page.tsx", "export default function Page() { return <div/> }\n")

    detection = detect_ecosystem_frameworks(tmp_path, None, "node")
    assert detection.package_root == tmp_path.resolve()
    assert detection.package_json_relpath == "package.json"
    assert "nextjs" in detection.present
    assert "app" in (detection.present["nextjs"].get("marker_dir_hits") or [])


def test_detect_nextjs_absent_when_only_app_tree_exists(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"react": "18.3.0"}}\n')
    _write(tmp_path, "app/page.tsx", "export default function Page() { return <div/> }\n")

    detection = detect_ecosystem_frameworks(tmp_path, None, "node")
    assert "nextjs" not in detection.present


def test_detect_nextjs_package_root_for_external_scan_path(tmp_path: Path):
    external = tmp_path.parent / f"{tmp_path.name}-external-next"
    external.mkdir(parents=True, exist_ok=True)
    (external / "package.json").write_text('{"dependencies": {"next": "14.0.0"}}\n')
    (external / "app").mkdir(parents=True, exist_ok=True)
    (external / "app" / "page.tsx").write_text("export default function Page(){return <div/>}\n")

    detection = detect_ecosystem_frameworks(external, None, "node")
    assert detection.package_root == external.resolve()
    assert detection.package_json_relpath is not None
    assert detection.package_json_relpath.endswith("package.json")
    assert "nextjs" in detection.present


def test_use_server_not_first_ignores_nested_inline_actions(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    _write(
        tmp_path,
        "app/inline-action.tsx",
        (
            "export default async function Page() {\n"
            "  async function doAction() {\n"
            "    'use server'\n"
            "    return 1\n"
            "  }\n"
            "  return <div>{String(!!doAction)}</div>\n"
            "}\n"
        ),
    )
    _write(
        tmp_path,
        "app/misplaced.ts",
        "export const x = 1\n'use server'\nexport async function action(){ return 1 }\n",
    )

    info = nextjs_info_from_evidence(
        {"marker_dir_hits": ["app"]},
        package_root=tmp_path.resolve(),
        package_json_relpath="package.json",
    )
    entries, _ = scan_nextjs_use_server_not_first(tmp_path, info)
    files = {entry["file"] for entry in entries}
    assert "app/misplaced.ts" in files
    assert "app/inline-action.tsx" not in files


def test_use_server_in_client_ignores_comments_and_string_literals(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    _write(
        tmp_path,
        "app/page.tsx",
        (
            "'use client'\n"
            'console.log("use server")\n'
            "// 'use server'\n"
            "export default function X(){return null}\n"
        ),
    )

    info = nextjs_info_from_evidence(
        {"marker_dir_hits": ["app"]},
        package_root=tmp_path.resolve(),
        package_json_relpath="package.json",
    )
    entries, _ = scan_nextjs_use_server_in_client(tmp_path, info)
    assert not entries


def test_use_server_not_first_reports_true_line_after_block_comment(tmp_path: Path):
    """Comment lines must not shift the reported directive line."""
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    _write(
        tmp_path,
        "app/misplaced-after-comment.ts",
        (
            "/*\n"
            " * Module docs spanning\n"
            " * three comment lines.\n"
            " */\n"
            "import fs from 'node:fs'\n"
            "'use server'\n"
            "export async function action(){ return 1 }\n"
        ),
    )

    info = nextjs_info_from_evidence(
        {"marker_dir_hits": ["app"]},
        package_root=tmp_path.resolve(),
        package_json_relpath="package.json",
    )
    entries, _ = scan_nextjs_use_server_not_first(tmp_path, info)
    assert [(Path(e["file"]).name, e["line"]) for e in entries] == [
        ("misplaced-after-comment.ts", 6)
    ]

def test_server_navigation_apis_in_client_only_flags_not_found(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    _write(
        tmp_path,
        "app/client-redirect.tsx",
        (
            "'use client'\n"
            "import { redirect } from 'next/navigation'\n"
            "export default function X(){ redirect('/'); return null }\n"
        ),
    )
    _write(
        tmp_path,
        "app/client-notfound.tsx",
        (
            "'use client'\n"
            "import { notFound } from 'next/navigation'\n"
            "export default function X(){ notFound(); return null }\n"
        ),
    )

    info = nextjs_info_from_evidence(
        {"marker_dir_hits": ["app"]},
        package_root=tmp_path.resolve(),
        package_json_relpath="package.json",
    )
    entries, _ = scan_nextjs_server_navigation_apis_in_client(tmp_path, info)
    files = {entry["file"] for entry in entries}
    assert "app/client-notfound.tsx" in files
    assert "app/client-redirect.tsx" not in files


def test_server_modules_in_pages_router_skips_pages_api_routes(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    _write(
        tmp_path,
        "pages/api/edge.ts",
        (
            "import { NextResponse } from 'next/server'\n"
            "export const config = { runtime: 'edge' }\n"
            "export default function handler(){ return NextResponse.json({ ok: true }) }\n"
        ),
    )

    info = nextjs_info_from_evidence(
        {"marker_dir_hits": ["pages"]},
        package_root=tmp_path.resolve(),
        package_json_relpath="package.json",
    )
    entries, _ = scan_nextjs_server_modules_in_pages_router(tmp_path, info)
    assert not entries


def test_typescript_config_includes_nextjs_framework_phases_and_next_lint_is_slow():
    cfg = TypeScriptConfig()
    labels = [getattr(p, "label", "") for p in cfg.phases]
    assert "Next.js framework smells" in labels
    lint = next(p for p in cfg.phases if getattr(p, "label", "") == "Next.js lint")
    assert lint.slow is True


@pytest.mark.parametrize(
    ("prefix", "import_line"),
    [("", 2), ("\ufeff", 2), ("\ufeff// license\n", 3)],
)
def test_nextjs_phase_recognizes_utf8_bom_in_directives(
    tmp_path: Path, prefix: str, import_line: int
):
    """A UTF-8 BOM preserves the meaning and line numbers of module directives."""
    _write(tmp_path, "package.json", '{"dependencies":{"next":"16.0.0"}}')
    _write(
        tmp_path,
        "app/bom-client.tsx",
        (
            prefix
            + "'use client'\n"
            "import fs from 'node:fs'\n"
            "export default function Page(){return window.location.pathname}\n"
        ),
    )
    _write(
        tmp_path,
        "app/server-action.ts",
        prefix + "'use server'\nexport async function ping(){return 1}\n",
    )
    cfg = TypeScriptConfig()
    phase = next(
        p for p in cfg.phases if getattr(p, "label", "") == "Next.js framework smells"
    )
    issues, potentials = phase.run(tmp_path, _FakeLang())
    server_ids = [
        i["id"] for i in issues if "::app/server-action.ts::" in i["id"]
    ]
    assert server_ids == []
    own_ids = [i["id"] for i in issues if "::app/bom-client.tsx::" in i["id"]]
    assert own_ids == ["nextjs::app/bom-client.tsx::server_import_in_client"]
    issue = next(i for i in issues if i["id"] == own_ids[0])
    assert issue["detector"] == "nextjs"
    assert issue["tier"] == 2
    assert issue["confidence"] == "high"
    assert issue["detail"] == {
        "line": import_line,
        "modules": ["node:fs"],
        "imports": [{"module": "node:fs", "line": import_line}],
    }
    assert potentials == {"nextjs": 2}
    state = empty_state()
    merge_scan(
        state,
        issues,
        MergeScanOptions(
            lang="typescript",
            scan_path=".",
            project_root=str(tmp_path),
            potentials=potentials,
        ),
    )
    assert state["work_items"][own_ids[0]]["status"] == "open"
    assert state["stats"]["open"] == 1
    snapshot = measured_score_snapshot(state)
    assert snapshot.strict is not None and snapshot.strict < 100.0


@pytest.fixture
def windows_default_encoding(monkeypatch: pytest.MonkeyPatch):
    """Simulate a host whose default text codec is Windows cp1252."""
    original = Path.read_text

    def read_text_with_locale_default(self, *args, **kwargs):
        if not args and "encoding" not in kwargs:
            kwargs["encoding"] = "cp1252"
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text_with_locale_default)


def test_nextjs_bom_directives_survive_windows_default_encoding(
    tmp_path: Path, windows_default_encoding
):
    _write(tmp_path, "package.json", '{"dependencies":{"next":"16.0.0"}}')
    prefix = "\ufeff// license\n"
    _write(
        tmp_path,
        "app/bom-client.tsx",
        prefix
        + "'use client'\nimport fs from 'node:fs'\n"
        "export default function Page(){return window.location.pathname}\n",
    )
    _write(
        tmp_path,
        "app/server-action.ts",
        prefix + "'use server'\nexport async function ping(){return 1}\n",
    )
    cfg = TypeScriptConfig()
    phase = next(
        p for p in cfg.phases if getattr(p, "label", "") == "Next.js framework smells"
    )
    issues, potentials = phase.run(tmp_path, _FakeLang())
    server_ids = [
        i["id"] for i in issues if "::app/server-action.ts::" in i["id"]
    ]
    assert server_ids == []
    own_ids = [i["id"] for i in issues if "::app/bom-client.tsx::" in i["id"]]
    assert own_ids == ["nextjs::app/bom-client.tsx::server_import_in_client"]
    issue = next(i for i in issues if i["id"] == own_ids[0])
    assert issue["tier"] == 2
    assert issue["confidence"] == "high"
    assert issue["detail"]["line"] == 3
    assert issue["detail"]["modules"] == ["node:fs"]
    state = empty_state()
    merge_scan(
        state,
        issues,
        MergeScanOptions(
            lang="typescript",
            scan_path=".",
            project_root=str(tmp_path),
            potentials=potentials,
        ),
    )
    assert state["stats"]["open"] == 1
    assert state["stats"]["by_tier"]["2"]["open"] == 1
    snapshot = measured_score_snapshot(state)
    assert snapshot.strict is not None and snapshot.strict < 100.0


@pytest.mark.parametrize("prefix", ["// license\n", "\ufeff// license\n"])
def test_nextjs_bom_comment_preserves_later_indented_server_directives(
    tmp_path: Path, windows_default_encoding, prefix: str
):
    _write(tmp_path, "package.json", '{"dependencies":{"next":"16.0.0"}}')
    _write(
        tmp_path,
        "app/bom-conflict.ts",
        (
            prefix
            + "'use client'\n"
            "  'use server'\n"
            "export function helper(){return 1}\n"
        ),
    )
    cfg = TypeScriptConfig()
    phase = next(
        p for p in cfg.phases if getattr(p, "label", "") == "Next.js framework smells"
    )
    issues, potentials = phase.run(tmp_path, _FakeLang())
    assert {(issue["id"], issue["detail"]["line"]) for issue in issues} == {
        ("nextjs::app/bom-conflict.ts::use_server_not_first", 3),
        ("nextjs::app/bom-conflict.ts::use_server_in_client", 3),
    }
    assert potentials == {"nextjs": 1}


def test_nextjs_bom_inside_template_is_not_a_module_directive(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies":{"next":"16.0.0"}}')
    _write(
        tmp_path,
        "app/template.tsx",
        (
            "const template = `\n"
            "\ufeff'use client'\n"
            "`\n"
            "export default function Page(){return null}\n"
        ),
    )
    cfg = TypeScriptConfig()
    phase = next(
        p for p in cfg.phases if getattr(p, "label", "") == "Next.js framework smells"
    )
    issues, potentials = phase.run(tmp_path, _FakeLang())
    assert issues == []
    assert potentials == {"nextjs": 1}


def test_nextjs_smells_phase_emits_issues_when_next_present(tmp_path: Path):
    _write(
        tmp_path,
        "package.json",
        '{"dependencies": {"next": "14.0.0", "react": "18.3.0"}}\n',
    )
    _write(
        tmp_path,
        "app/legacy.tsx",
        "import { useRouter } from 'next/router'\nexport default function X(){return null}\n",
    )
    _write(
        tmp_path,
        "app/server-in-client.tsx",
        (
            "'use client'\n"
            "import { cookies } from 'next/headers'\n"
            "import fs from 'node:fs'\n"
            "export default function X(){return null}\n"
        ),
    )

    cfg = TypeScriptConfig()
    phase = next(p for p in cfg.phases if getattr(p, "label", "") == "Next.js framework smells")
    issues, potentials = phase.run(tmp_path, _FakeLang())
    assert potentials.get("nextjs", 0) >= 1
    assert any(issue.get("detector") == "nextjs" for issue in issues)
    assert any("next_router_in_app_router" in str(issue.get("id", "")) for issue in issues)


def test_next_lint_phase_is_skipped_when_include_slow_false():
    run = make_lang_run(TypeScriptConfig())
    selected = plan_scan_mod._select_phases(run, include_slow=False, profile="full")
    labels = [getattr(p, "label", "") for p in selected]
    assert "Next.js framework smells" in labels
    assert "next lint" not in labels


@pytest.mark.parametrize("version,eslint", [("15.5.0", False), ("16.0.0", True), ("17.0.0-canary.1", True), ("v16.0.0", True)])
def test_next_lint_uses_installed_version(tmp_path, monkeypatch, version, eslint):
    import json
    from amussis.languages._framework.frameworks import phases
    from amussis.languages._framework.frameworks.specs.nextjs import NEXTJS_SPEC

    _write(tmp_path, "package.json", '{"dependencies":{"next":"*"}}')
    _write(tmp_path, "app/page.tsx", "export default function Page(){return null}")
    _write(tmp_path, "node_modules/next/package.json", json.dumps({"version": version}))
    calls = []

    capabilities_seen = []

    def fake_phase(
        label, cmd, _fmt, tool_id, _tier, *, confidence="medium", capabilities=None
    ):
        capabilities_seen.append(capabilities)

        def run(root, lang):
            calls.append((cmd, root))
            return [], {"next_lint": 1}

        return SimpleNamespace(
            label=label,
            run=run,
            slow=False,
            detector_ids=(tool_id,),
            tool_capabilities=(
                tuple(capabilities)
                if isinstance(capabilities, (list, tuple, set, frozenset))
                else None
            ),
        )

    monkeypatch.setattr(phases, "make_tool_phase", fake_phase)
    phase = phases._framework_tool_phase(NEXTJS_SPEC, NEXTJS_SPEC.tools[0])
    assert phase.tool_capabilities == NEXTJS_SPEC.tools[0].capabilities
    assert capabilities_seen and all(
        seen == NEXTJS_SPEC.tools[0].capabilities for seen in capabilities_seen
    )
    assert phase.run(tmp_path, _FakeLang()) == ([], {"next_lint": 1})
    expected = (
        'npx --no-install eslint "**/*.{js,jsx,ts,tsx}" --format json'
        if eslint
        else "npx --no-install next lint --format json"
    )
    assert calls == [(expected, tmp_path.resolve())]


@pytest.mark.parametrize("content", [None, "invalid", "[]", '{"version": null}', '{"version":"unknown"}'])
def test_next_lint_unknown_installation_keeps_legacy_command(tmp_path, content):
    from amussis.languages._framework.frameworks.specs.nextjs import _next_lint_command
    if content is not None:
        _write(tmp_path, "node_modules/next/package.json", content)
    assert _next_lint_command(tmp_path) is None


def test_early_custom_registration_does_not_suppress_builtin_framework_specs():
    """A spec registered before the first builtin load must not suppress builtins.

    ``register_framework_spec`` is public and dynamic registration is a
    documented pattern; the builtin specs (.astro/.svelte/.vue importer
    detection) must survive registration order.
    """
    from amussis.languages._framework.frameworks.registry import (
        FRAMEWORK_SPECS,
        _invalidate_extensions_cache,
        framework_source_extensions,
        register_framework_spec,
    )
    from amussis.languages._framework.frameworks.types import (
        DetectionConfig,
        FrameworkSpec,
    )

    snapshot = dict(FRAMEWORK_SPECS)
    try:
        FRAMEWORK_SPECS.clear()
        _invalidate_extensions_cache()
        register_framework_spec(
            FrameworkSpec(
                id="custom-first",
                label="Custom first",
                ecosystem="node",
                detection=DetectionConfig(dependencies=("custom-first",)),
                source_extensions=(".customfirst",),
            )
        )
        exts = framework_source_extensions(ecosystem="node")
        assert ".customfirst" in exts
        assert ".astro" in exts
        assert ".svelte" in exts
        assert ".vue" in exts
    finally:
        FRAMEWORK_SPECS.clear()
        FRAMEWORK_SPECS.update(snapshot)
        _invalidate_extensions_cache()

def _rule(rule_id: str):
    from amussis.languages._framework.frameworks.specs.nextjs import NEXTJS_SCANNERS

    return next(rule for rule in NEXTJS_SCANNERS if rule.id == rule_id)


def _rule_issue(rule_id: str, entry: dict):
    issue_factory = _rule(rule_id).issue_factory
    assert issue_factory is not None
    return issue_factory(entry)


def _info_for(tmp_path: Path, dirs: list[str]):
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    return nextjs_info_from_evidence(
        {"marker_dir_hits": dirs},
        package_root=tmp_path.resolve(),
        package_json_relpath="package.json",
    )


def test_rule_use_client_not_first_reports_directive_line(tmp_path: Path):
    _write(
        tmp_path,
        "app/page.tsx",
        "import Link from 'next/link'\n'use client'\nexport default function Page(){return null}\n",
    )
    entries, _ = scan_nextjs_use_client_not_first(tmp_path, _info_for(tmp_path, ["app"]))
    assert [(Path(e["file"]).name, e["line"]) for e in entries] == [("page.tsx", 2)]
    issue = _rule_issue("use_client_not_first", entries[0])
    assert issue["id"].endswith("::use_client_not_first")
    assert issue["detail"] == {"line": 2}


def test_rule_pages_router_artifact_in_app_router_reports_name(tmp_path: Path):
    _write(tmp_path, "app/_app.tsx", "export default function App(){return null}\n")
    entries, _ = scan_nextjs_pages_router_artifacts_in_app_router(
        tmp_path, _info_for(tmp_path, ["app"])
    )
    assert [(Path(e["file"]).name, e["name"]) for e in entries] == [("_app.tsx", "_app.tsx")]
    issue = _rule_issue("pages_router_artifact_in_app_router", entries[0])
    assert issue["id"].endswith("::pages_router_artifact_in_app_router::_app.tsx")


def test_rule_missing_use_client_reports_hook(tmp_path: Path):
    _write(
        tmp_path,
        "app/page.tsx",
        "import { useState } from 'react'\n"
        "export default function Page(){ const [x] = useState(0); return null }\n",
    )
    entries, _ = scan_rsc_missing_use_client(tmp_path, _info_for(tmp_path, ["app"]))
    assert [(e["hook"], e["line"]) for e in entries] == [("useState", 2)]
    issue = _rule_issue("missing_use_client", entries[0])
    assert issue["id"].endswith("::missing_use_client::useState")
    assert issue["detail"] == {"line": 2, "hook": "useState"}


def test_rule_nav_hook_missing_use_client_reports_hook(tmp_path: Path):
    _write(
        tmp_path,
        "app/nav.tsx",
        "import { useRouter } from 'next/navigation'\n"
        "export default function X(){ const r = useRouter(); return null }\n",
    )
    entries, _ = scan_nextjs_navigation_hooks_missing_use_client(
        tmp_path, _info_for(tmp_path, ["app"])
    )
    assert [(e["hook"], e["line"]) for e in entries] == [("useRouter", 2)]
    assert _rule_issue("nav_hook_missing_use_client", entries[0])["id"].endswith(
        "::nav_hook_missing_use_client::useRouter"
    )


def test_rule_server_export_in_client_names_export(tmp_path: Path):
    _write(
        tmp_path,
        "app/client.tsx",
        "'use client'\nexport const metadata = { title: 'x' }\n"
        "export default function X(){return null}\n",
    )
    entries, _ = scan_nextjs_server_exports_in_client(tmp_path, _info_for(tmp_path, ["app"]))
    assert entries[0]["names"] == ["metadata"]
    issue = _rule_issue("server_export_in_client", entries[0])
    assert issue["id"].endswith("::server_export_in_client::metadata")
    assert issue["detail"] == {"line": 2, "export": "metadata"}


def test_rule_pages_router_api_in_app_router_names_api(tmp_path: Path):
    _write(
        tmp_path,
        "app/page.tsx",
        "export async function getServerSideProps(){ return { props: {} } }\n"
        "export default function P(){return null}\n",
    )
    entries, _ = scan_nextjs_pages_router_apis_in_app_router(
        tmp_path, _info_for(tmp_path, ["app"])
    )
    assert entries[0]["names"] == ["getServerSideProps"]
    issue = _rule_issue("pages_router_api_in_app_router", entries[0])
    assert issue["id"].endswith("::pages_router_api_in_app_router::getServerSideProps")
    assert issue["detail"] == {"line": 1, "api": "getServerSideProps"}


def test_rule_next_head_in_app_router_reports_import_line(tmp_path: Path):
    _write(
        tmp_path,
        "app/page.tsx",
        "import Head from 'next/head'\nexport default function P(){return null}\n",
    )
    entries, _ = scan_nextjs_next_head_in_app_router(tmp_path, _info_for(tmp_path, ["app"]))
    assert [(Path(e["file"]).name, e["line"]) for e in entries] == [("page.tsx", 1)]
    assert _rule_issue("next_head_in_app_router", entries[0])["id"].endswith(
        "::next_head_in_app_router"
    )


def test_rule_next_document_misuse_outside_document_file(tmp_path: Path):
    _write(tmp_path, "app/page.tsx", "import Document from 'next/document'\n")
    _write(
        tmp_path,
        "pages/_document.tsx",
        "import Document from 'next/document'\nexport default Document\n",
    )
    entries, _ = scan_nextjs_next_document_misuse(
        tmp_path, _info_for(tmp_path, ["app", "pages"])
    )
    assert [Path(e["file"]).name for e in entries] == ["page.tsx"]
    assert _rule_issue("next_document_misuse", entries[0])["id"].endswith(
        "::app/page.tsx::next_document_misuse"
    )


def test_rule_browser_global_missing_use_client_reports_global(tmp_path: Path):
    _write(
        tmp_path,
        "app/page.tsx",
        "export default function P(){ return window.location.pathname }\n",
    )
    entries, _ = scan_nextjs_browser_globals_missing_use_client(
        tmp_path, _info_for(tmp_path, ["app"])
    )
    assert [(e["global"], e["line"]) for e in entries] == [("window", 1)]
    assert _rule_issue("browser_global_missing_use_client", entries[0])["id"].endswith(
        "::browser_global_missing_use_client::window"
    )


def test_rule_client_layout_smell_flags_use_client_layout(tmp_path: Path):
    _write(
        tmp_path,
        "app/layout.tsx",
        "'use client'\nexport default function Layout({children}){ return children }\n",
    )
    entries, _ = scan_nextjs_client_layouts(tmp_path, _info_for(tmp_path, ["app"]))
    assert [(Path(e["file"]).name, e["line"]) for e in entries] == [("layout.tsx", 1)]
    assert _rule_issue("client_layout_smell", entries[0])["id"].endswith(
        "::client_layout_smell"
    )


def test_rule_async_client_component_flags_async_default(tmp_path: Path):
    _write(
        tmp_path,
        "app/page.tsx",
        "'use client'\nexport default async function Page(){ return null }\n",
    )
    entries, _ = scan_nextjs_async_client_components(tmp_path, _info_for(tmp_path, ["app"]))
    assert [(Path(e["file"]).name, e["line"]) for e in entries] == [("page.tsx", 2)]
    assert _rule_issue("async_client_component", entries[0])["id"].endswith(
        "::async_client_component"
    )


def test_rule_env_leak_in_client_names_var_and_allows_public(tmp_path: Path):
    _write(
        tmp_path,
        "app/leak.tsx",
        "'use client'\nconst token = process.env.SECRET_TOKEN\n",
    )
    _write(
        tmp_path,
        "app/public.tsx",
        "'use client'\nconst url = process.env.NEXT_PUBLIC_API_URL\n",
    )
    entries, _ = scan_nextjs_env_leaks_in_client(tmp_path, _info_for(tmp_path, ["app"]))
    assert [(Path(e["file"]).name, e["vars"]) for e in entries] == [
        ("leak.tsx", ["SECRET_TOKEN"])
    ]
    issue = _rule_issue("env_leak_in_client", entries[0])
    assert issue["id"].endswith("::env_leak_in_client::SECRET_TOKEN")
    assert issue["detail"]["vars"] == ["SECRET_TOKEN"]


def test_rule_pages_api_route_handlers_reports_method(tmp_path: Path):
    _write(
        tmp_path,
        "pages/api/hello.ts",
        "export async function GET(){ return new Response('ok') }\n",
    )
    entries, _ = scan_nextjs_pages_api_route_handlers(
        tmp_path, _info_for(tmp_path, ["pages"])
    )
    assert [(e["method"], e["line"]) for e in entries] == [("GET", 1)]
    issue = _rule_issue("pages_api_route_handlers", entries[0])
    assert issue["detail"] == {"line": 1, "method": "GET"}


def test_rule_app_router_exports_in_pages_router_names_export(tmp_path: Path):
    _write(
        tmp_path,
        "pages/index.tsx",
        "export const metadata = { title: 'x' }\nexport default function P(){return null}\n",
    )
    entries, _ = scan_nextjs_app_router_exports_in_pages_router(
        tmp_path, _info_for(tmp_path, ["pages"])
    )
    assert entries[0]["names"] == ["metadata"]
    issue = _rule_issue("app_router_exports_in_pages_router", entries[0])
    assert issue["id"].endswith("::app_router_exports_in_pages_router::metadata")
    assert issue["detail"] == {"line": 1, "export": "metadata"}


def test_rule_mixed_routers_reports_both_trees(tmp_path: Path):
    info = _info_for(tmp_path, ["app", "pages"])
    entries = scan_mixed_router_layout(info)
    assert [e["file"] for e in entries] == ["package.json"]
    issue = _rule_issue("mixed_routers", entries[0])
    assert issue["id"].endswith("::package.json::mixed_routers")
    assert issue["detail"]["app_roots"] == ["app"]
    assert issue["detail"]["pages_roots"] == ["pages"]


def test_rule_middleware_misuse_skipped_without_app_router(tmp_path: Path):
    _write(
        tmp_path,
        "middleware.ts",
        "'use client'\nimport React from 'react'\nexport function middleware(){ return null }\n",
    )
    info = _info_for(tmp_path, ["pages"])
    entries, scanned = scan_nextjs_route_handlers_and_middleware_misuse(tmp_path, info)
    assert (entries, scanned) == ([], 0)


def test_rule_middleware_misuse_scans_only_conventional_middleware_paths(tmp_path: Path):
    _write(
        tmp_path,
        "src/lib/middleware.ts",
        "'use client'\nimport React from 'react'\nexport function nested(){ return null }\n",
    )
    _write(
        tmp_path,
        "middleware.ts",
        "'use client'\nimport React from 'react'\nexport function middleware(){ return null }\n",
    )
    _write(
        tmp_path,
        "src/middleware.js",
        "import fs from 'node:fs'\nexport function middleware(){ return fs }\n",
    )
    info = _info_for(tmp_path, ["app"])
    entries, scanned = scan_nextjs_route_handlers_and_middleware_misuse(tmp_path, info)
    assert sorted(e["file"] for e in entries) == ["middleware.ts", "src/middleware.js"]
    assert scanned == 2


def test_rule_edge_runtime_route_handler_reports_node_builtin_import(tmp_path: Path):
    _write(
        tmp_path,
        "app/api/route.ts",
        "export const runtime = 'edge'\n"
        "import fs from 'node:fs'\n"
        "export async function GET() { return new Response('ok') }\n",
    )
    info = _info_for(tmp_path, ["app"])
    entries, scanned = scan_nextjs_route_handlers_and_middleware_misuse(tmp_path, info)
    assert scanned == 1
    assert len(entries) == 1
    kinds = [finding["kind"] for finding in entries[0]["findings"]]
    assert "edge_runtime_node_builtin_import::node:fs" in kinds


def test_rule_middleware_misuse_summary_and_detail_reason_are_concrete(
    tmp_path: Path,
):
    _write(
        tmp_path,
        "app/api/route.ts",
        "'use client'\nimport React from 'react'\n"
        "export async function GET(){ return null }\n",
    )
    _write(
        tmp_path,
        "middleware.ts",
        "'use client'\nimport React from 'react'\n"
        "export function middleware(){ return null }\n",
    )
    info = _info_for(tmp_path, ["app"])
    entries, scanned = scan_nextjs_route_handlers_and_middleware_misuse(tmp_path, info)
    assert scanned == 2
    assert len(entries) == 2

    issues = [_rule_issue("middleware_misuse", entry) for entry in entries]
    assert {issue["summary"] for issue in issues} == {
        "Next.js route_handler misuses route context (use_client, react_import).",
        "Next.js middleware misuses route context (use_client, react_import).",
    }
    assert all(issue["detail"]["reason"] == "use_client, react_import" for issue in issues)
    assert all("(None)" not in issue["summary"] for issue in issues)


def test_rule_middleware_misuse_matches_nested_package_root(tmp_path: Path):
    _write(
        tmp_path,
        "packages/web/package.json",
        '{"dependencies": {"next": "14.0.0"}}\n',
    )
    _write(
        tmp_path,
        "packages/web/app/api/route.ts",
        "'use client'\nimport React from 'react'\n"
        "export async function GET(){ return null }\n",
    )
    _write(
        tmp_path,
        "packages/web/middleware.ts",
        "'use client'\nimport React from 'react'\n"
        "export function middleware(){ return null }\n",
    )
    package_path = tmp_path / "packages" / "web"
    detection = detect_ecosystem_frameworks(package_path, None, "node")
    info = nextjs_info_from_evidence(
        detection.present["nextjs"],
        package_root=detection.package_root,
        package_json_relpath=detection.package_json_relpath,
    )

    entries, scanned = scan_nextjs_route_handlers_and_middleware_misuse(
        package_path, info
    )

    assert scanned == 2
    assert sorted(entry["file"] for entry in entries) == [
        "packages/web/app/api/route.ts",
        "packages/web/middleware.ts",
    ]


def _monorepo_fixture(root: Path) -> Path:
    _write(root, "package.json", '{"name": "root", "dependencies": {"left-pad": "1.0.0"}}\n')
    _write(
        root,
        "packages/web/package.json",
        '{"dependencies": {"next": "14.0.0"}}\n',
    )
    _write(
        root,
        "packages/web/app/api/route.ts",
        "'use client'\nimport React from 'react'\n"
        "export async function GET(){ return null }\n",
    )
    _write(
        root,
        "packages/web/middleware.ts",
        "'use client'\nimport React from 'react'\n"
        "export function middleware(){ return null }\n",
    )
    return root / "packages" / "web"


def _nextjs_info_from_detection(detection):
    return nextjs_info_from_evidence(
        detection.present.get("nextjs", {}),
        package_root=detection.package_root,
        package_json_relpath=detection.package_json_relpath,
        package_roots=tuple(
            package.package_root
            for package in detection.packages
            if "nextjs" in package.present
        ),
    )


def test_root_scan_discovers_nested_nextjs_package_and_middleware(tmp_path: Path):
    package_path = _monorepo_fixture(tmp_path)
    detection = detect_ecosystem_frameworks(tmp_path, None, "node")

    assert detection.package_root == tmp_path.resolve()
    assert detection.package_json_relpath == "package.json"
    assert "nextjs" in detection.present
    assert [(package.package_json_relpath, sorted(package.present)) for package in detection.packages] == [
        ("package.json", []),
        ("packages/web/package.json", ["nextjs"]),
    ]
    assert detection.packages[1].present["nextjs"]["dep_hits"] == ["next"]
    assert detection.packages[1].present["nextjs"]["marker_dir_hits"] == ["packages/web/app"]

    root_entries, root_scanned = scan_nextjs_route_handlers_and_middleware_misuse(
        tmp_path, _nextjs_info_from_detection(detection)
    )
    nested_detection = detect_ecosystem_frameworks(package_path, None, "node")
    nested_entries, nested_scanned = scan_nextjs_route_handlers_and_middleware_misuse(
        package_path, _nextjs_info_from_detection(nested_detection)
    )

    expected_files = ["packages/web/app/api/route.ts", "packages/web/middleware.ts"]
    assert root_scanned == nested_scanned == 2
    assert sorted(entry["file"] for entry in root_entries) == expected_files
    assert sorted(entry["file"] for entry in nested_entries) == expected_files

    phase = next(
        phase
        for phase in TypeScriptConfig().phases
        if getattr(phase, "label", "") == "Next.js framework smells"
    )
    root_issues, root_potentials = phase.run(tmp_path, _FakeLang())
    nested_issues, nested_potentials = phase.run(package_path, _FakeLang())
    expected_ids = {
        "nextjs::packages/web/app/api/route.ts::middleware_misuse::route_handler",
        "nextjs::packages/web/middleware.ts::middleware_misuse::middleware",
    }
    assert root_potentials == nested_potentials == {"nextjs": 2}
    assert {issue["id"] for issue in root_issues} == expected_ids
    assert {issue["id"] for issue in nested_issues} == expected_ids


def test_root_level_nextjs_package_keeps_route_and_middleware_scan(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"next": "14.0.0"}}\n')
    _write(
        tmp_path,
        "app/api/route.ts",
        "'use client'\nimport React from 'react'\n"
        "export async function GET(){ return null }\n",
    )
    _write(
        tmp_path,
        "middleware.ts",
        "'use client'\nimport React from 'react'\n"
        "export function middleware(){ return null }\n",
    )
    detection = detect_ecosystem_frameworks(tmp_path, None, "node")
    entries, scanned = scan_nextjs_route_handlers_and_middleware_misuse(
        tmp_path, _nextjs_info_from_detection(detection)
    )

    assert detection.package_root == tmp_path.resolve()
    assert "nextjs" in detection.present
    assert scanned == 2
    assert sorted(entry["file"] for entry in entries) == [
        "app/api/route.ts",
        "middleware.ts",
    ]


@pytest.mark.parametrize("excluded", ["node_modules", ".git", "dist", "build", "vendor"])
def test_nested_package_discovery_skips_excluded_directories(
    tmp_path: Path, excluded: str
):
    _write(tmp_path, "package.json", '{"dependencies": {"left-pad": "1.0.0"}}\n')
    _write(
        tmp_path,
        f"{excluded}/package.json",
        '{"dependencies": {"next": "14.0.0"}}\n',
    )
    _write(
        tmp_path,
        f"{excluded}/app/api/route.ts",
        "export async function GET(){ return null }\n",
    )
    _write(
        tmp_path,
        f"{excluded}/middleware.ts",
        "export function middleware(){ return null }\n",
    )

    detection = detect_ecosystem_frameworks(tmp_path, None, "node")

    assert "nextjs" not in detection.present
    assert len(detection.packages) == 1


def test_nested_package_discovery_rejects_symlink_escape(tmp_path: Path):
    _write(tmp_path, "package.json", '{"dependencies": {"left-pad": "1.0.0"}}\n')
    outside = tmp_path.parent / f"{tmp_path.name}-next-outside"
    shutil.rmtree(outside, ignore_errors=True)
    outside.mkdir(parents=True)
    try:
        _write(
            outside,
            "package.json",
            '{"dependencies": {"next": "14.0.0"}}\n',
        )
        _write(outside, "app/api/route.ts", "export async function GET(){ return null }\n")
        _write(outside, "middleware.ts", "export function middleware(){ return null }\n")
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        try:
            (packages_dir / "web").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlinks unavailable: {exc}")

        detection = detect_ecosystem_frameworks(tmp_path, None, "node")

        assert "nextjs" not in detection.present
        assert len(detection.packages) == 1
    finally:
        shutil.rmtree(outside, ignore_errors=True)


def test_framework_detection_cache_key_keeps_resolved_scan_path_contract(tmp_path: Path):
    _monorepo_fixture(tmp_path)
    lang = SimpleNamespace(runtime_cache={})
    detection = detect_ecosystem_frameworks(tmp_path, lang, "node")

    key = f"frameworks.ecosystem.present:node:{tmp_path.resolve().as_posix()}"
    assert lang.runtime_cache[key] is detection

