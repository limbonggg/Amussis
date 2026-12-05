"""Tests for Next.js framework spec integration (TypeScript)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.engine.planning import scan as plan_scan_mod
from amussis.languages._framework.frameworks.detection import (
    detect_ecosystem_frameworks,
)
from amussis.languages._framework.node.frameworks.nextjs.info import (
    nextjs_info_from_evidence,
)
from amussis.languages._framework.node.frameworks.nextjs.scanners import (
    scan_nextjs_server_modules_in_pages_router,
    scan_nextjs_server_navigation_apis_in_client,
    scan_nextjs_use_server_in_client,
    scan_nextjs_use_server_not_first,
)
from amussis.languages.framework import make_lang_run
from amussis.languages.typescript import TypeScriptConfig
from amussis.state_compat import MergeScanOptions, merge_scan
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
            scan_path="app",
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
            scan_path="app",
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

    def fake_phase(label, cmd, *args, **kwargs):
        def run(root, lang):
            calls.append((cmd, root))
            return [], {"next_lint": 1}
        return SimpleNamespace(
            label=label,
            run=run,
            slow=False,
            detector_ids=("next_lint",),
        )

    monkeypatch.setattr(phases, "make_tool_phase", fake_phase)
    phase = phases._framework_tool_phase(NEXTJS_SPEC, NEXTJS_SPEC.tools[0])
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
