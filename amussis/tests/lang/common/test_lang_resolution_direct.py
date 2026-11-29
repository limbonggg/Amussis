"""Direct tests for language resolution helpers."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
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

    # Same registry, one real source file: the count decides, so the refusal
    # above is about absent evidence and not about giving up on ties.
    cfg_by_name["typescript"].file_finder = lambda _root: ["index.ts"]
    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "typescript"

def test_auto_detect_lang_real_registry_acceptance_cases(tmp_path):
    """Cold, the measured cases keep their answers (one interpreter each).

    ``Cargo.toml`` alone must still detect ``rust``: one marker is evidence of
    intent, and the static shortcut answers it after loading exactly one
    plugin.  The refusal this file pins is only about *competing* markers with
    nothing behind them.
    """
    cases = [
        ("package.json + index.ts", {"package.json": "{}\n", "index.ts": "export const x = 1;\n"}, "typescript"),
        ("pyproject.toml + main.py", {"pyproject.toml": "[project]\nname='x'\n", "main.py": "print('x')\n"}, "python"),
        ("Cargo.toml alone", {"Cargo.toml": "[package]\nname='x'\n"}, "rust"),
    ]
    for label, files, expected in cases:
        root = tmp_path / label.replace(" ", "_").replace(".", "_")
        root.mkdir()
        for name, text in files.items():
            (root / name).write_text(text)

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
            # The static shortcut: exactly one plugin imported, not all 31.
            assert payload["keys"] == 1, label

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


