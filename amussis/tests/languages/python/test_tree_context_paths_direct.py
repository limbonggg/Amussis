"""Direct tests for the hardcoded-path-separator tree-context detector."""

from __future__ import annotations

import ast

from amussis.languages.python.detectors.smells_ast._tree_context_paths import (
    _detect_hardcoded_path_sep,
)

def _detect(source: str, filename: str = "src/mod.py") -> list[dict]:
    return _detect_hardcoded_path_sep(filename, ast.parse(source))

def test_detects_path_variable_split_on_slash_with_location():
    findings = _detect(
        """
def load(filepath):
    parts = filepath.split("/")
    return parts[0]
"""
    )

    assert len(findings) == 1
    assert findings[0]["file"] == "src/mod.py"
    assert findings[0]["line"] == 3
    assert findings[0]["content"] == 'filepath.split("/")'

def test_split_on_slash_requires_single_slash_arg_on_path_like_variable():
    findings = _detect(
        """
def render(config, filepath):
    fields = config.split("/")
    safe = filepath.split("-")
    capped = config.split("/", 2)
    return fields, safe, capped
"""
    )

    assert findings == []

def test_detects_relpath_and_relative_to_calls_split_on_slash():
    findings = _detect(
        """
def normalize(path, base):
    flat = os.path.relpath(path).split("/")
    nested = path.relative_to(base).split("/")
    return flat, nested
"""
    )

    assert [f["line"] for f in findings] == [3, 4]
    assert findings[0]["content"].endswith('.split("/")')
    assert findings[1]["content"].endswith('.split("/")')

def test_detects_startswith_with_hardcoded_separator():
    findings = _detect(
        """
def check(full_path):
    return full_path.startswith("/etc/amussis")
"""
    )

    assert len(findings) == 1
    assert findings[0]["line"] == 3
    assert findings[0]["content"] == 'full_path.startswith("/etc/amussis")'

def test_startswith_ignores_urls_mentions_and_slash_free_prefixes():
    findings = _detect(
        """
def route(filepath):
    if filepath.startswith("http://api"):
        return "remote"
    if filepath.startswith("//cdn"):
        return "asset"
    if filepath.startswith("@pytest.fixture"):
        return "marker"
    if filepath.startswith("localhost"):
        return "local"
    return "unknown"
"""
    )

    assert findings == []

def test_detector_flags_only_path_separator_checks_in_mixed_module():
    findings = _detect(
        """
import os

def split_relative(filepath):
    return os.path.relpath(filepath).split("/")

def check_prefix(dir_path):
    return dir_path.startswith("/var/log")

def unrelated(data):
    chunks = data.split(",")
    stripped = [chunk.strip() for chunk in chunks]
    return stripped
"""
    )

    assert [f["line"] for f in findings] == [5, 8]
    assert findings[0]["content"].endswith('.split("/")')
    assert findings[1]["content"] == 'dir_path.startswith("/var/log")'
