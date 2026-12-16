"""TypeScript review guidance and module patterns through the public plugin config."""

from __future__ import annotations

from amussis.languages import get_lang


def test_typescript_review_guidance_has_expected_sections():
    guidance = get_lang("typescript").review_guidance
    assert "patterns" in guidance
    assert "auth" in guidance
    assert isinstance(guidance["patterns"], list)
    assert isinstance(guidance["auth"], list)


def test_module_patterns_detects_default_and_named_exports():
    content = "export default function A() {}\nexport const B = 1\n"
    patterns_fn = get_lang("typescript").review_module_patterns_fn
    assert patterns_fn is not None
    patterns = patterns_fn(content)
    assert "default_export" in patterns
    assert "named_export" in patterns
