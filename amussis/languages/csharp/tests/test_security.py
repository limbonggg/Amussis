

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


def test_security_scan_requires_identifier_subword_security_contexts(tmp_path):
    import amussis.languages.csharp.detectors.security as sec

    source = tmp_path / "x.cs"
    source.write_text(
        "var monkey = new Random();\n"
        "var MONKEY = new Random();\n"
        "var keyboard = new Random();\n"
        "var KeyBoard = new Random();\n"
        "var KeyValue = new Random();\n"
        "var token = new Random().Next();\n"
        "var api_key = new Random().Next();\n"
        "var secret_token = new Random().Next();\n"
        "var apiKey = new Random().Next();\n"
        "var authToken = new Random().Next();\n"
        "var APIKey = new Random().Next();\n"
        "var JWTToken = new Random().Next();\n"
        "var RSAKey = new Random().Next();\n"
    )
    entries, _ = sec.detect_csharp_security([str(source)], None)
    assert [
        e["detail"]["line"] for e in entries
        if e.get("detail", {}).get("kind") == "insecure_random"
    ] == [6, 7, 8, 9, 10, 11, 12, 13]
