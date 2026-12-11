"""Direct tests for Python review guidance helpers."""

from __future__ import annotations

import amussis.languages.python.review as py_review_mod


def test_python_review_module_patterns():
    content = """
__all__ = ["run"]

def run():
    return 1
"""
    patterns = py_review_mod.module_patterns(content)
    assert "functions" in patterns
    assert "explicit_api" in patterns


def test_python_review_api_surface_reports_public_definitions(tmp_path, set_project_root):
    module = tmp_path / "pkg" / "mod.py"
    empty = tmp_path / "pkg" / "empty.py"
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text(
        "def run():\n    return 1\n\n"
        "async def fetch():\n    return 2\n\n"
        "class Client:\n    pass\n\n"
        "def _private():\n    return 3\n"
    )
    empty.write_text("VALUE = 1\n")

    surface = py_review_mod.api_surface(
        {str(module): module.read_text(), str(empty): empty.read_text()}
    )

    assert surface["definition_files"] == ["pkg/mod.py"]
    assert surface["public_functions"] == ["fetch", "run"]
    assert surface["public_classes"] == ["Client"]
    assert py_review_mod.api_surface({}) == {}


def test_python_auth_guidance_has_matching_dimension():
    assert py_review_mod.REVIEW_GUIDANCE["auth"]
    assert "authorization_consistency" in py_review_mod.HOLISTIC_REVIEW_DIMENSIONS

def test_python_review_api_surface_recognizes_annotated_all(tmp_path, set_project_root):
    """``__all__: list[str] = [...]`` re-export modules define public API too.

    Reviewer finding: the annotated assignment spelling -- increasingly the
    standard typed form -- was invisible to the surface extraction, erasing
    re-export-only modules from definition_files.
    """
    target = tmp_path / "pkg" / "api.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('__all__: list[str] = ["run"]\n')

    surface = py_review_mod.api_surface({str(target): target.read_text()})

    assert surface.get("definition_files") == ["pkg/api.py"]

