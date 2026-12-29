"""Direct tests for language resolution helpers."""

from __future__ import annotations

import json
import subprocess
import sys
import os
from pathlib import Path

from amussis.tests._hermetic_state import child_sandbox_env
from types import SimpleNamespace

import pytest

import amussis.languages._framework.registry.state as registry_state
import amussis.languages._framework.registry.resolution as lang_resolution_mod

REPO_ROOT = Path(__file__).resolve().parents[4]

def _fresh_interpreter(code: str) -> subprocess.CompletedProcess[str]:
    """Run *code* in a new process: the registry is an import-time side effect.

    ``state.clear()`` plus ``load_all()`` in one process leaves the registry
    partially populated, because a plugin already in ``sys.modules`` cannot
    re-fire its registration.  Only a cold process measures what the CLI sees.
    """
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env={**os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
    )


def test_make_lang_config_wraps_constructor_errors():
    class _BadConfig:
        def __init__(self):
            raise RuntimeError("boom")

    with pytest.raises(
        ValueError, match="Failed to instantiate language config 'bad'"
    ) as exc:
        lang_resolution_mod.make_lang_config("bad", _BadConfig)
    msg = str(exc.value)
    assert "bad" in msg
    assert "boom" in msg


def test_get_lang_uses_registry_and_reports_unknown(monkeypatch):
    sentinel_cls = object()
    monkeypatch.setattr(registry_state._STATE, "registry", {"python": sentinel_cls})
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    monkeypatch.setattr(
        lang_resolution_mod, "make_lang_config", lambda name, cfg_cls: (name, cfg_cls)
    )

    resolved = lang_resolution_mod.get_lang("python")
    assert resolved == ("python", sentinel_cls)
    assert resolved[0] == "python"
    assert resolved[1] is sentinel_cls
    assert registry_state.is_registered("python")

    with pytest.raises(ValueError, match="Unknown language") as exc:
        lang_resolution_mod.get_lang("missing")
    assert "Available: python" in str(exc.value)


def test_auto_detect_lang_prefers_marker_candidates_with_most_sources(
    monkeypatch, tmp_path
):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    (tmp_path / "package.json").write_text("{}\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"python": object(), "typescript": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)

    cfg_by_name = {
        "python": SimpleNamespace(
            detect_markers=["pyproject.toml"],
            file_finder=lambda _root: ["a.py", "b.py", "c.py"],
        ),
        "typescript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: ["a.ts"],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    detected = lang_resolution_mod.auto_detect_lang(tmp_path)
    assert detected == "python"
    assert "python" in cfg_by_name
    assert "typescript" in cfg_by_name
    assert (tmp_path / "pyproject.toml").exists()
    assert (tmp_path / "package.json").exists()


def test_auto_detect_lang_refuses_a_tie_with_no_source_files(monkeypatch, tmp_path):
    """Two markers, no sources anywhere: no language, not the alphabet.

    ``package.json`` is claimed by both javascript and typescript, so a bare
    ``package.json`` puts two candidates in front of the count.  Counting zero
    files for both is not a tie to break — neither candidate has evidence, and
    answering ``javascript`` reports a project as a javascript project that
    holds no javascript.  A scan of it then finds nothing and scores clean.
    """
    (tmp_path / "package.json").write_text("{}\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"javascript": object(), "typescript": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)

    cfg_by_name = {
        "javascript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: [],
        ),
        "typescript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: [],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    assert lang_resolution_mod.auto_detect_lang(tmp_path) is None

    cfg_by_name["typescript"].file_finder = lambda _root: ["index.ts"]
    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "typescript"


def test_auto_detect_lang_single_marker_candidate_defers_to_markerless_majority(
    monkeypatch, tmp_path
):
    """tsconfig + one TS file must not outvote a markerless JS tree."""
    (tmp_path / "tsconfig.json").write_text("{}\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"javascript": object(), "typescript": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    cfg_by_name = {
        "javascript": SimpleNamespace(
            detect_markers=[],
            file_finder=lambda _root: ["a.js"] * 1000,
        ),
        "typescript": SimpleNamespace(
            detect_markers=["tsconfig.json"],
            file_finder=lambda _root: ["a.ts"],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "javascript"


def test_auto_detect_lang_source_independent_marker_keeps_immediate_answer(
    monkeypatch, tmp_path
):
    """pyproject.toml + one .py stays Python even with more markerless JS."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"javascript": object(), "python": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    cfg_by_name = {
        "javascript": SimpleNamespace(
            detect_markers=[],
            file_finder=lambda _root: ["a.js"] * 2,
        ),
        "python": SimpleNamespace(
            detect_markers=["pyproject.toml"],
            file_finder=lambda _root: ["main.py"],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "python"


def test_auto_detect_lang_pyproject_with_python_and_js_sources_is_cold_warm_stable(
    tmp_path,
):
    root = tmp_path / "mixed"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='x'\n")
    (root / "main.py").write_text("print('x')\n")
    (root / "app.js").write_text("const x = 1;\n")
    (root / "util.js").write_text("const y = 2;\n")
    code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "os.environ.pop('AMUSSIS_ROOT', None);"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import resolution;"
        "root = Path(os.environ['TARGET_ROOT']);"
        "print(json.dumps({'first': resolution.auto_detect_lang(root),"
        " 'second': resolution.auto_detect_lang(root)}))"
    )
    cold = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env={**os.environ, **child_sandbox_env(), "TARGET_ROOT": str(root)},
        capture_output=True,
        text=True,
    )
    assert cold.returncode == 0, cold.stderr[:2000]
    first_payload = json.loads(cold.stdout)
    assert first_payload == {"first": "python", "second": "python"}

    dynamic_code = code.replace(
        "from amussis.languages._framework.registry import resolution;",
        "from amussis.languages._framework.registry import discovery, resolution;"
        "discovery.load_all();",
    )
    dynamic = subprocess.run(
        [sys.executable, "-c", dynamic_code],
        cwd=REPO_ROOT,
        env={**os.environ, **child_sandbox_env(), "TARGET_ROOT": str(root)},
        capture_output=True,
        text=True,
    )
    assert dynamic.returncode == 0, dynamic.stderr[:2000]
    assert json.loads(dynamic.stdout) == first_payload


def test_auto_detect_lang_tsconfig_bonus_breaks_equal_count_tie(
    monkeypatch, tmp_path
):
    (tmp_path / "package.json").write_text("{}\n")
    (tmp_path / "tsconfig.json").write_text("{}\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"javascript": object(), "typescript": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    cfg_by_name = {
        "javascript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: ["a.js"],
        ),
        "typescript": SimpleNamespace(
            detect_markers=["package.json", "tsconfig.json"],
            file_finder=lambda _root: ["a.ts"],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "typescript"


def test_auto_detect_lang_tsconfig_bonus_does_not_outvote_source_majority(
    monkeypatch, tmp_path
):
    (tmp_path / "package.json").write_text("{}\n")
    (tmp_path / "tsconfig.json").write_text("{}\n")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"javascript": object(), "typescript": object(), "python": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    cfg_by_name = {
        "javascript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: [],
        ),
        "typescript": SimpleNamespace(
            detect_markers=["package.json", "tsconfig.json"],
            file_finder=lambda _root: ["app.ts"],
        ),
        "python": SimpleNamespace(
            detect_markers=["pyproject.toml"],
            file_finder=lambda _root: ["main.py"] * 100,
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "python"


def test_auto_detect_lang_tsconfig_bonus_cannot_outvote_js_majority(
    monkeypatch, tmp_path
):
    (tmp_path / "package.json").write_text("{}\n")
    (tmp_path / "tsconfig.json").write_text("{}\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"javascript": object(), "typescript": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    cfg_by_name = {
        "javascript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: ["a.js", "b.js", "c.js"],
        ),
        "typescript": SimpleNamespace(
            detect_markers=["package.json", "tsconfig.json"],
            file_finder=lambda _root: ["app.ts"],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "javascript"


def test_auto_detect_lang_restricts_marker_bonus_to_source_dependent_markers(
    monkeypatch, tmp_path
):
    """A unique pyproject.toml must not outvote hundreds of JS source files."""
    (tmp_path / "package.json").write_text("{}\n")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"javascript": object(), "typescript": object(), "python": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    (tmp_path / "tsconfig.json").write_text("{}\n")
    cfg_by_name = {
        "javascript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: ["a.js"] * 500,
        ),
        "typescript": SimpleNamespace(
            detect_markers=["package.json", "tsconfig.json"],
            file_finder=lambda _root: [],
        ),
        "python": SimpleNamespace(
            detect_markers=["pyproject.toml"],
            file_finder=lambda _root: ["main.py"],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "javascript"


def test_auto_detect_lang_cold_with_tsconfig_matches_warm_answer(tmp_path):
    """The cold shortcut must defer when a source-dependent marker is present."""
    root = tmp_path / "mixed"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='x'\n")
    (root / "tsconfig.json").write_text("{}\n")
    (root / "app.ts").write_text("export const x = 1;\n")

    code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "os.environ.pop('AMUSSIS_ROOT', None);"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import resolution, state;"
        f"d = resolution.auto_detect_lang(Path({str(root)!r}));"
        "print(json.dumps({'detected': d, 'keys': len(state.all_keys())}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, proc.stderr[:2000]
    payload = json.loads(proc.stdout)
    assert payload["detected"] == "typescript"
    assert payload["keys"] > 1


@pytest.mark.parametrize(
    ("label", "files", "expected"),
    [
        (
            "package.json + index.ts",
            (("package.json", "{}\n"), ("index.ts", "export const x = 1;\n")),
            "typescript",
        ),
        (
            "pyproject.toml + main.py",
            (
                ("pyproject.toml", "[project]\nname='x'\n"),
                ("main.py", "print('x')\n"),
            ),
            "python",
        ),
        ("Cargo.toml alone", (("Cargo.toml", "[package]\nname='x'\n"),), "rust"),
    ],
)
def test_auto_detect_lang_real_registry_acceptance_cases(
    tmp_path, label, files, expected
):
    """Cold, the measured cases keep their answers (one interpreter each).

    ``Cargo.toml`` alone must still detect ``rust``: one marker is evidence of
    intent, but no source file carries it, so the static shortcut declines and
    the dynamic path keeps the answer.  A single marker with sources behind it
    (``pyproject.toml + main.py``) still takes the one-plugin shortcut.
    """
    root = tmp_path / label.replace(" ", "_").replace(".", "_")
    root.mkdir()
    (root / files[0][0]).write_text(files[0][1])
    if len(files) > 1:
        (root / files[1][0]).write_text(files[1][1])

    code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "os.environ.pop('AMUSSIS_ROOT', None);"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import resolution, state;"
        f"d = resolution.auto_detect_lang(Path({str(root)!r}));"
        "print(json.dumps({'detected': d, 'keys': len(state.all_keys())}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, f"{label}: {proc.stderr[:2000]}"
    payload = json.loads(proc.stdout)
    assert payload["detected"] == expected, label

    if label == "Cargo.toml alone":
        assert payload["keys"] > 1, label
    if label == "pyproject.toml + main.py":
        assert payload["keys"] == 1, label


def test_auto_detect_lang_cold_pyproject_with_js_sources_matches_warm_answer(tmp_path):
    """Zero-source Python must not answer before the dynamic path can see JS.

    A directory with ``pyproject.toml`` + ``app.js`` has no Python sources.
    The static shortcut used to answer ``python`` cold, while a second call in
    the same process (registry populated -> dynamic path) answered
    ``javascript``.  Cold, warm, and a preloaded dynamic path must agree.
    """
    root = tmp_path / "mixed_py_js"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='x'\n")
    (root / "app.js").write_text("const x = 1;\n")

    cold_code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "os.environ.pop('AMUSSIS_ROOT', None);"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import resolution, state;"
        "root = Path(os.environ['TARGET_ROOT']);"
        "cold = resolution.auto_detect_lang(root);"
        "second = resolution.auto_detect_lang(root);"
        "print(json.dumps({'cold': cold, 'second': second,"
        " 'keys': len(state.all_keys())}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", cold_code],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            **child_sandbox_env(),
            "TARGET_ROOT": str(root),
        },
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr[:2000]
    cold_payload = json.loads(proc.stdout)
    assert cold_payload["cold"] == "javascript"
    assert cold_payload["second"] == "javascript"
    assert cold_payload["keys"] > 1, "the zero-source static shortcut declined"

    dynamic_code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "os.environ.pop('AMUSSIS_ROOT', None);"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import discovery, resolution;"
        "discovery.load_all();"
        "root = Path(os.environ['TARGET_ROOT']);"
        "print(json.dumps({'dynamic': resolution.auto_detect_lang(root)}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", dynamic_code],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            **child_sandbox_env(),
            "TARGET_ROOT": str(root),
        },
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr[:2000]
    dynamic_payload = json.loads(proc.stdout)
    assert dynamic_payload["dynamic"] == cold_payload["cold"] == "javascript"


def test_auto_detect_lang_markerless_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"python": object(), "typescript": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)

    cfg_by_name = {
        "python": SimpleNamespace(
            detect_markers=[], file_finder=lambda _root: ["a.py"]
        ),
        "typescript": SimpleNamespace(
            detect_markers=[], file_finder=lambda _root: ["a.ts", "b.ts"]
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    detected = lang_resolution_mod.auto_detect_lang(tmp_path)
    assert detected == "typescript"
    assert len(cfg_by_name["python"].file_finder(tmp_path)) == 1
    assert len(cfg_by_name["typescript"].file_finder(tmp_path)) == 2


def test_auto_detect_lang_supports_glob_markers(monkeypatch, tmp_path):
    (tmp_path / "sample.fsproj").write_text("<Project></Project>\n")
    (tmp_path / "package.json").write_text("{}\n")

    monkeypatch.setattr(
        registry_state._STATE,
        "registry",
        {"fsharp": object(), "typescript": object()},
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)

    cfg_by_name = {
        "fsharp": SimpleNamespace(
            detect_markers=["*.fsproj"],
            file_finder=lambda _root: ["Program.fs", "Helpers.fs"],
        ),
        "typescript": SimpleNamespace(
            detect_markers=["package.json"],
            file_finder=lambda _root: ["index.ts"],
        ),
    }
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda name, _cfg_cls: cfg_by_name[name],
    )

    detected = lang_resolution_mod.auto_detect_lang(tmp_path)
    assert detected == "fsharp"


def test_available_langs_returns_sorted_list(monkeypatch):
    monkeypatch.setattr(
        registry_state._STATE, "registry", {"zeta": object(), "alpha": object()}
    )
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)

    langs = lang_resolution_mod.available_langs()
    assert langs == ["alpha", "zeta"]
    assert langs[0] < langs[1]


def test_php_psr4_resolves_empty_prefix_and_all_composer_directories(tmp_path):
    import amussis.languages._framework.treesitter.imports.resolvers_scripts as scripts_mod

    scripts_mod.reset_script_import_caches()
    try:
        backup_file = tmp_path / "backup" / "Foo" / "Bar.php"
        backup_file.parent.mkdir(parents=True)
        backup_file.write_text("<?php\n", encoding="utf-8")
        dev_file = tmp_path / "dev" / "Model.php"
        dev_file.parent.mkdir(parents=True)
        dev_file.write_text("<?php\n", encoding="utf-8")
        (tmp_path / "composer.json").write_text(
            json.dumps(
                {
                    "autoload": {
                        "psr-4": {"": ["src/"], "App\\": "app/"},
                    },
                    "autoload-dev": {
                        "psr-4": {"": ["backup/"], "App\\": ["dev/"]},
                    },
                }
            ),
            encoding="utf-8",
        )

        assert scripts_mod.resolve_php_import("Foo\\Bar", "", str(tmp_path)) == str(
            backup_file
        )
        assert scripts_mod.resolve_php_import("App\\Model", "", str(tmp_path)) == str(
            dev_file
        )
    finally:
        scripts_mod.reset_script_import_caches()


