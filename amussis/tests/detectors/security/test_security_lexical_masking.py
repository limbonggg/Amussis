"""Lexical masking regressions for the cross-language security detector."""

from __future__ import annotations

import hashlib
import textwrap
from pathlib import Path

from amussis.engine.detectors.security.detector import detect_security_issues
from amussis.engine.detectors.security.filters import _lexical_line_views


def _detect(tmp_path: Path, filename: str, content: str) -> list[dict]:
    filepath = tmp_path / filename
    filepath.write_text(textwrap.dedent(content), encoding="utf-8")
    entries, scanned = detect_security_issues([str(filepath)], None, filename.rsplit(".", 1)[-1])
    assert scanned == 1
    return entries


def _kinds(entries: list[dict]) -> list[str]:
    return [entry["detail"]["kind"] for entry in entries]


def test_python_docstring_and_inline_comments_are_not_flagged(tmp_path: Path) -> None:
    """Code-looking text inside docstrings and comments must not trigger rules."""
    content = '''\
        def configure(requests, logger, token):
            """
            password = "hunter2secret"
            requests.get(url, verify=False)
            token = random.random()
            logger.info(token)
            logger.info("api_key=", token)
            """
            # password = "hunter2secret"
            # verify = False
            value = 1  # token = random.random()
            return value
    '''

    assert _detect(tmp_path, "app.py", content) == []


def test_block_comments_and_multiline_strings_are_not_flagged(
    tmp_path: Path,
) -> None:
    """C-style block comments and template literals cannot trigger rules."""
    content = '''\
        /*
        const password = "hunter2secret";
        requests.get(url, verify=False);
        const token = Math.random();
        console.log(token);
        */
        // password = "hunter2secret"
        const message = "password = 'hunter2secret'";
        const other = `
        verify = False;
        token = Math.random();
        `;
        export const ok = true;
    '''

    assert _detect(tmp_path, "client.ts", content) == []


def test_multiline_template_opening_context_does_not_flag(tmp_path: Path) -> None:
    """Prose inside a multiline template cannot borrow outer-line context."""
    content = '''\
        const token = `prose Math.random() is not a call
        more template text
        `;
        const ok = true;
    '''

    assert _detect(tmp_path, "template.ts", content) == []


def test_node_tls_reject_unauthorized_zero_still_flags(tmp_path: Path) -> None:
    """The quoted ``"0"`` TLS env value remains detectable in code."""
    content = 'NODE_TLS_REJECT_UNAUTHORIZED = "0";\n'

    entries = _detect(tmp_path, "tls.js", content)
    kinds = _kinds(entries)

    assert kinds == ["weak_crypto_tls"]


def test_c_block_comment_and_string_secret_name_not_flagged(tmp_path: Path) -> None:
    """C block comment and embedded prose do not count as hardcoded secret vars."""
    content = '''\
        /* password = "hunter2secret"; verify = False; */
        static const char *description = "password = 'hunter2secret'";
        int main(void) { return 0; }
    '''

    assert _detect(tmp_path, "main.c", content) == []


def test_real_vulnerable_code_still_flags_with_lexical_noise(
    tmp_path: Path,
) -> None:
    """Genuine vulnerable statements still flag alongside masked decoys."""
    content = '''\
        # password = "comment_secret_value"
        def handle(requests, logger, token):
            """requests.get(url, verify=False)"""
            password = "s3cr3tValue123"
            requests.get("https://api.example.com", verify=False)
            token = random.random()
            logger.info("token=%s", token)
            return password
    '''

    entries = _detect(tmp_path, "vulnerable.py", content)
    kinds = _kinds(entries)

    assert kinds.count("hardcoded_secret_name") == 1
    assert kinds.count("weak_crypto_tls") == 1
    assert kinds.count("insecure_random") == 1
    assert kinds.count("log_sensitive") == 1
    by_kind = {entry["detail"]["kind"]: entry for entry in entries}
    assert "password = " in by_kind["hardcoded_secret_name"]["detail"]["content"]
    assert "verify=False" in by_kind["weak_crypto_tls"]["detail"]["content"]


def test_secret_format_in_comment_still_flags_and_keeps_raw_identity(
    tmp_path: Path,
) -> None:
    """Existing comment secret-format contract and raw-line identity stay intact."""
    content = '# AWS key AKIAIOSFODNN7EXAMPLE\n'
    filepath = tmp_path / "creds.py"
    filepath.write_text(content, encoding="utf-8")

    entries, _ = detect_security_issues([str(filepath)], None, "python")

    assert len(entries) == 1
    assert entries[0]["detail"]["kind"] == "hardcoded_secret_value"
    assert "AWS" in entries[0]["summary"]
    assert entries[0]["detail"]["content"] == content.strip()
    expected_digest = hashlib.sha256(
        content.strip()[:200].encode("utf-8")
    ).hexdigest()[:16]
    assert entries[0]["name"] == f"security::hardcoded_secret_value::{expected_digest}"


def test_weak_crypto_in_string_masked_but_real_call_flags(tmp_path: Path) -> None:
    """A weak-crypto decoy in a long literal is dropped while code still flags."""
    content = '''\
        message = "requests.get(url, verify=False)"
        requests.get(url, verify=False)
    '''

    entries = _detect(tmp_path, "tls.py", content)
    weak = [entry for entry in entries if entry["detail"]["kind"] == "weak_crypto_tls"]

    assert len(weak) == 1
    assert "requests.get(url, verify=False)" == weak[0]["detail"]["content"].strip()


def test_log_call_inside_string_does_not_flag(tmp_path: Path) -> None:
    """A logging call spelled inside a string literal is not executable."""
    content = 'message = "logger.info(password)"\n'
    assert _detect(tmp_path, "logs.py", content) == []


def test_lexical_views_preserve_offsets_and_line_counts() -> None:
    """All three line views keep exact lengths and line structure."""
    samples = [
        (
            "a.py",
            'password = "secret"  # token\n"""password = "x"\nverify = False\n"""\n',
        ),
        (
            "a.ts",
            'const url = "https://x"; /* verify = False */\nconst t = `line1\nline2`;\n',
        ),
        (
            "a.c",
            '/* password = "x" */\nconst char *s = "verify=False";\n',
        ),
    ]

    for filename, content in samples:
        code_lines, rule_lines, weak_lines = _lexical_line_views(content, filename)
        expected = content.splitlines()
        assert len(code_lines) == len(expected)
        assert len(rule_lines) == len(expected)
        assert len(weak_lines) == len(expected)
        for code_line, rule_line, weak_line, raw_line in zip(
            code_lines, rule_lines, weak_lines, expected
        ):
            assert len(code_line) == len(raw_line)
            assert len(rule_line) == len(raw_line)
            assert len(weak_line) == len(raw_line)
