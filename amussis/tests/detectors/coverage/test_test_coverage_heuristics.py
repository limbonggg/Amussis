"""Focused unit tests for test_coverage.heuristics helpers."""

from __future__ import annotations

from types import SimpleNamespace

from amussis.engine.detectors.test_coverage import heuristics as heuristics_mod
from amussis.engine.detectors.test_coverage import _lang_loader as lang_loader_mod
from amussis.engine.detectors.test_coverage.degradation import (
    hook_degradation_tracker,
)
from amussis.engine.hook_registry import HookResolution


def test_load_lang_test_coverage_module_returns_none_without_hook(monkeypatch):
    monkeypatch.setattr(
        lang_loader_mod,
        "resolve_lang_hook",
        lambda *_args, **_kwargs: HookResolution(
            None, "absent", "python", "test_coverage"
        ),
    )

    assert heuristics_mod._load_lang_test_coverage_module("python") is None


def test_load_lang_test_coverage_module_reports_unavailable_hook(monkeypatch):
    monkeypatch.setattr(
        lang_loader_mod,
        "resolve_lang_hook",
        lambda *_args, **_kwargs: HookResolution(
            None, "unavailable", "python", "test_coverage", error="boom"
        ),
    )

    with hook_degradation_tracker() as tracker:
        assert heuristics_mod._load_lang_test_coverage_module("python") is None

    assert tracker.load_failures == {"python": "boom"}
    assert tracker.load_failure_counts == {"python": 1}


def test_load_lang_test_coverage_module_absent_hook_is_silent(monkeypatch):
    monkeypatch.setattr(
        lang_loader_mod,
        "resolve_lang_hook",
        lambda *_args, **_kwargs: HookResolution(
            None, "absent", "python", "test_coverage"
        ),
    )

    with hook_degradation_tracker() as tracker:
        heuristics_mod._load_lang_test_coverage_module("python")

    assert tracker.degraded is False


def test_has_testable_logic_uses_language_hook(tmp_path, monkeypatch):
    source = tmp_path / "module.ts"
    source.write_text("export function run() { return 1; }\n")

    def _hook(_filepath: str, content: str) -> bool:
        return "run" in content

    monkeypatch.setattr(
        heuristics_mod,
        "_load_lang_test_coverage_module",
        lambda _lang: SimpleNamespace(has_testable_logic=_hook),
    )

    assert heuristics_mod._has_testable_logic(str(source), "typescript") is True


def test_has_inline_tests_uses_language_hook(tmp_path, monkeypatch):
    source = tmp_path / "module.rs"
    source.write_text(
        "pub fn run() -> i32 { 1 }\n#[cfg(test)]\nmod tests { #[test] fn it_works() {} }\n"
    )

    monkeypatch.setattr(
        heuristics_mod,
        "_load_lang_test_coverage_module",
        lambda _lang: SimpleNamespace(
            has_inline_tests=lambda _filepath, content: "#[cfg(test)]" in content
        ),
    )

    assert heuristics_mod._has_inline_tests(str(source), "rust") is True


def test_has_inline_tests_returns_false_without_hook(tmp_path, monkeypatch):
    source = tmp_path / "module.rs"
    source.write_text("pub fn run() -> i32 { 1 }\n")

    monkeypatch.setattr(
        heuristics_mod,
        "_load_lang_test_coverage_module",
        lambda _lang: object(),
    )

    assert heuristics_mod._has_inline_tests(str(source), "rust") is False


def test_runtime_entrypoint_uses_hook_when_available(tmp_path, monkeypatch):
    source = tmp_path / "entry.ts"
    source.write_text("const app = {};\n")

    monkeypatch.setattr(
        heuristics_mod,
        "_load_lang_test_coverage_module",
        lambda _lang: SimpleNamespace(
            is_runtime_entrypoint=lambda _filepath, _content: True
        ),
    )

    assert heuristics_mod._is_runtime_entrypoint(str(source), "typescript") is True


def test_runtime_entrypoint_uses_typescript_fallback_for_supabase(tmp_path, monkeypatch):
    source = tmp_path / "supabase" / "functions" / "create-user" / "index.ts"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("export const handler = () => {};\n")

    monkeypatch.setattr(
        heuristics_mod,
        "_load_lang_test_coverage_module",
        lambda _lang: object(),
    )

    assert heuristics_mod._is_runtime_entrypoint(str(source), "typescript") is True


def test_runtime_entrypoint_hook_failure_falls_back_without_throwing(
    tmp_path, monkeypatch
):
    source = tmp_path / "src" / "module.ts"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("const value = 1;\n")

    monkeypatch.setattr(
        heuristics_mod,
        "_load_lang_test_coverage_module",
        lambda _lang: SimpleNamespace(
            is_runtime_entrypoint=lambda _filepath, _content: (_ for _ in ()).throw(
                TypeError("bad hook")
            )
        ),
    )

    assert heuristics_mod._is_runtime_entrypoint(str(source), "typescript") is False
