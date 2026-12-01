

def test_security_scan_ignores_calls_inside_strings_and_comments(tmp_path):
    import amussis.languages.csharp.detectors.security as sec

    source = tmp_path / "x.cs"
    source.write_text(
        'var s = "use new Random() for secrets or tokens";\n'
        "/* never use new Random() for tokens */\n"
        'var x = "BinaryFormatter is dangerous";\n'
    )
    entries, _ = sec.detect_csharp_security([str(source)], None)
    kinds = {e.get("detail", {}).get("kind") for e in entries}
    assert "insecure_random" not in kinds
    assert "unsafe_deserialization" not in kinds


def test_security_scan_still_flags_real_calls_with_comment_context(tmp_path):
    import amussis.languages.csharp.detectors.security as sec

    source = tmp_path / "x.cs"
    source.write_text(
        "var token = new Random().Next(); // secret nonce\n"
        'var c = new SqlCommand($"SELECT * FROM u WHERE id={id}");\n'
        "var f = new BinaryFormatter();\n"
    )
    entries, _ = sec.detect_csharp_security([str(source)], None)
    kinds = {e.get("detail", {}).get("kind") for e in entries}
    assert "insecure_random" in kinds
    assert "sql_injection" in kinds
    assert "unsafe_deserialization" in kinds
