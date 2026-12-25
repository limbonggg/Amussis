"""Tests for amussis.languages.typescript — TypeScriptConfig instantiation and fields."""

from amussis.languages import auto_detect_lang
from amussis.languages.typescript import TypeScriptConfig


def test_config_name():
    """TypeScriptConfig.name is 'typescript'."""
    cfg = TypeScriptConfig()
    assert cfg.name == "typescript"


def test_config_extensions():
    """TypeScriptConfig.extensions contains .ts and .tsx."""
    cfg = TypeScriptConfig()
    assert cfg.extensions == [".ts", ".tsx"]


def test_config_exclusions():
    """TypeScriptConfig.exclusions includes node_modules and .d.ts."""
    cfg = TypeScriptConfig()
    assert "node_modules" in cfg.exclusions
    assert ".d.ts" in cfg.exclusions


def test_config_default_src():
    """TypeScriptConfig.default_src is 'src'."""
    cfg = TypeScriptConfig()
    assert cfg.default_src == "src"


def test_config_phases_non_empty():
    """TypeScriptConfig.phases is a non-empty list."""
    cfg = TypeScriptConfig()
    assert len(cfg.phases) > 0


def test_config_phases_have_names():
    """Each phase has a non-empty label/name."""
    cfg = TypeScriptConfig()
    for phase in cfg.phases:
        assert phase.label, f"Phase missing label: {phase}"


def test_config_barrel_names():
    """TypeScriptConfig.barrel_names includes index.ts and index.tsx."""
    cfg = TypeScriptConfig()
    assert "index.ts" in cfg.barrel_names
    assert "index.tsx" in cfg.barrel_names


def test_config_fixers_dict():
    """TypeScriptConfig.fixers is a dict with at least 'unused-imports'."""
    cfg = TypeScriptConfig()
    assert isinstance(cfg.fixers, dict)
    assert "unused-imports" in cfg.fixers


def test_config_detect_commands_dict():
    """TypeScriptConfig.detect_commands is a dict with string keys."""
    cfg = TypeScriptConfig()
    assert isinstance(cfg.detect_commands, dict)
    assert len(cfg.detect_commands) > 0
    for key in cfg.detect_commands:
        assert isinstance(key, str)


def test_config_zone_rules():
    """TypeScriptConfig.zone_rules is a non-empty list."""
    cfg = TypeScriptConfig()
    assert len(cfg.zone_rules) > 0


def test_config_large_threshold():
    """TypeScriptConfig.large_threshold is 500."""
    cfg = TypeScriptConfig()
    assert cfg.large_threshold == 500


def test_config_extract_and_dep_graph_are_wired_to_the_real_typescript_helpers(
    tmp_path,
):
    """The config must point at the helpers the scan pipeline actually uses.

    A `callable()` check passes for any stub; this drives the real pipeline so a
    mis-wired hook (which would silently report zero functions and zero imports)
    fails instead.
    """
    (tmp_path / "a.ts").write_text(
        'import { b } from "./b";\n'
        "\n"
        "export function alpha(x: number, y: number): number {\n"
        "  const total = x + y;\n"
        "  return total;\n"
        "}\n"
    )
    (tmp_path / "b.ts").write_text("export const b = 1;\n")
    cfg = TypeScriptConfig()

    functions = cfg.extract_functions(tmp_path)
    assert [(f.name, f.line, f.end_line) for f in functions] == [("alpha", 3, 6)]

    graph = cfg.build_dep_graph(tmp_path)
    a_key = str((tmp_path / "a.ts").resolve())
    b_key = str((tmp_path / "b.ts").resolve())
    assert graph[a_key]["imports"] == {b_key}
    assert graph[b_key]["importers"] == {a_key}


def test_detect_markers_keep_package_json_and_add_tsconfig():
    """tsconfig is TypeScript's own marker; package.json stays shared with JS."""
    cfg = TypeScriptConfig()
    assert "package.json" in cfg.detect_markers
    assert "tsconfig.json" in cfg.detect_markers


def test_auto_detect_tsconfig_breaks_a_js_ts_tie(tmp_path):
    """1 .ts + 1 .js: the marker only TypeScript claims decides the tie."""
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (tmp_path / "app.js").write_text("const x = 1;\n", encoding="utf-8")

    assert auto_detect_lang(tmp_path) == "typescript"


def test_auto_detect_does_not_pick_tsconfig_without_ts_sources(tmp_path):
    """2 .js and no .ts: a zero-source TypeScript must lose to JavaScript."""
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "app.js").write_text("const x = 1;\n", encoding="utf-8")
    (tmp_path / "util.js").write_text("export const y = 2;\n", encoding="utf-8")

    assert auto_detect_lang(tmp_path) == "javascript"

def test_auto_detect_tsconfig_without_package_json_prefers_js_sources(tmp_path):
    """tsconfig alone must not select TypeScript over actual JS sources."""
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "app.js").write_text("const x = 1;\n", encoding="utf-8")

    assert auto_detect_lang(tmp_path) == "javascript"


def test_auto_detect_tsconfig_alone_with_no_sources_returns_none(tmp_path):
    """A compiler config that proves no sources is not a TypeScript project.

    A source-bearing candidate still outranks it
    (``test_auto_detect_tsconfig_without_package_json_prefers_js_sources``);
    a source-independent marker alone (pyproject.toml) keeps its language so
    the scan refusal can name it.
    """
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")

    assert auto_detect_lang(tmp_path) is None


def test_auto_detect_plain_package_json_project_is_javascript(tmp_path):
    """No tsconfig: a JavaScript package stays JavaScript."""
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "index.js").write_text("module.exports = {};\n", encoding="utf-8")

    assert auto_detect_lang(tmp_path) == "javascript"


def test_auto_detect_marker_rich_language_without_sources_loses(tmp_path):
    """pyproject.toml is Python-only, but zero .py files must not win the scan."""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'x'\n", encoding="utf-8"
    )
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "index.js").write_text("module.exports = {};\n", encoding="utf-8")

    assert auto_detect_lang(tmp_path) == "javascript"
