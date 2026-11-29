"""Tests for amussis.languages.typescript — TypeScriptConfig instantiation and fields."""

from amussis.languages.typescript import TypeScriptConfig

# ── TypeScriptConfig basic fields ─────────────────────────────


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
