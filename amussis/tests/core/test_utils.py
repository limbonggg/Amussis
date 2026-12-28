"""Tests for core utilities — paths, exclusions, file discovery, grep, hashing."""

import os
import time
from pathlib import Path

import pytest

import amussis.base.text_utils as utils_text_mod
import amussis.base.discovery.paths as paths_api_mod
import amussis.base.tooling as tooling_mod
from amussis.base.discovery.file_paths import (
    matches_exclusion,
    rel,
    resolve_path,
)
from amussis.base.discovery.source import (
    SourceDiscoveryOptions,
    clear_source_file_cache_for_tests,
    find_source_files,
    get_exclusions,
    set_exclusions,
)
from amussis.base.search.grep import grep_count_files, grep_files, grep_files_containing
from amussis.base.discovery.paths import read_code_snippet
from amussis.base.tooling import check_tool_staleness, compute_tool_hash


@pytest.fixture
def patch_project_root(monkeypatch):
    """Patch project root via RuntimeContext so all consumers see the override."""
    from amussis.base.runtime_state import current_runtime_context

    ctx = current_runtime_context()

    def _patch(tmp_path):
        monkeypatch.setattr(ctx, "project_root", tmp_path)
        clear_source_file_cache_for_tests()

    return _patch


def test_rel_absolute_under_project_root(monkeypatch):
    """Absolute path under PROJECT_ROOT is converted to relative."""
    root = paths_api_mod.get_project_root()
    abs_path = str(root / "foo" / "bar.py")
    assert rel(abs_path) == "foo/bar.py"


def test_rel_path_outside_project_root(tmp_path, monkeypatch):
    """Path outside PROJECT_ROOT is returned as a relative path from PROJECT_ROOT."""
    outside = str(tmp_path / "unrelated" / "file.py")
    result = rel(outside)
    try:
        expected = os.path.relpath(outside, str(paths_api_mod.get_project_root())).replace(
            "\\", "/"
        )
    except ValueError:
        expected = str(Path(outside).resolve()).replace("\\", "/")
    assert result == expected


def test_resolve_path_relative():
    """Relative path is resolved to absolute under PROJECT_ROOT."""
    root = paths_api_mod.get_project_root()
    result = resolve_path("src/foo.py")
    assert os.path.isabs(result)
    assert result == str((root / "src" / "foo.py").resolve())


def test_resolve_path_absolute(tmp_path):
    """Absolute path stays absolute and is resolved."""
    abs_path = str(tmp_path / "bar.py")
    result = resolve_path(abs_path)
    assert os.path.isabs(result)
    assert result == str(tmp_path / "bar.py")


def test_matches_exclusion_component_prefix():
    """'test' matches 'test/foo.py' — component at start."""
    assert matches_exclusion("test/foo.py", "test") is True


def test_matches_exclusion_component_middle():
    """'test' matches 'src/test/bar.py' — component in the middle."""
    assert matches_exclusion("src/test/bar.py", "test") is True


def test_matches_exclusion_no_substring():
    """'test' does NOT match 'testimony.py' — not a component boundary."""
    assert matches_exclusion("testimony.py", "test") is False


def test_matches_exclusion_directory_prefix():
    """'src/test' matches 'src/test/bar.py' — multi-segment prefix."""
    assert matches_exclusion("src/test/bar.py", "src/test") is True


def test_matches_exclusion_no_match():
    """'lib' does not match 'src/test/bar.py'."""
    assert matches_exclusion("src/test/bar.py", "lib") is False


def test_matches_exclusion_partial_dir_no_match():
    """'src/tes' should NOT match 'src/test/bar.py' — partial component."""
    assert matches_exclusion("src/test/bar.py", "src/tes") is False


def test_matches_exclusion_dir_doublestar():
    """'Wan2GP/**' matches files under Wan2GP/ (glob-style exclusion)."""
    assert matches_exclusion("Wan2GP/models/rf.py", "Wan2GP/**") is True
    assert matches_exclusion("Wan2GP/sub/deep/file.py", "Wan2GP/**") is True


def test_matches_exclusion_dir_doublestar_no_match():
    """'Wan2GP/**' does not match files outside Wan2GP/."""
    assert matches_exclusion("Other/models/rf.py", "Wan2GP/**") is False
    assert matches_exclusion("Wan2GPx/foo.py", "Wan2GP/**") is False


def test_matches_exclusion_nested_dir_doublestar():
    """'src/vendor/**' matches nested glob exclusions."""
    assert matches_exclusion("src/vendor/foo.py", "src/vendor/**") is True
    assert matches_exclusion("src/vendor/sub/bar.py", "src/vendor/**") is True
    assert matches_exclusion("src/other/foo.py", "src/vendor/**") is False


def test_matches_exclusion_exact_directory_path():
    """Multi-segment exclusions should match the directory itself, not only children."""
    assert matches_exclusion(".claude/worktrees", ".claude/worktrees") is True


def test_matches_exclusion_hidden_dir_globs_preserve_leading_dot():
    """Hidden directories should not match non-hidden glob prefixes."""
    assert matches_exclusion(".cache/subdir/file.py", "cache/**") is False
    assert matches_exclusion(".cache/subdir/file.py", ".cache/**") is True


def test_find_source_files_extensions(tmp_path, patch_project_root):
    """Only files with matching extensions are returned."""
    patch_project_root(tmp_path)

    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hello')")
    (src / "readme.txt").write_text("docs")
    (src / "lib.py").write_text("x = 1")

    files = find_source_files(str(src), [".py"])
    assert len(files) == 2
    assert all(f.endswith(".py") for f in files)
    assert not any(f.endswith(".txt") for f in files)


def test_find_source_files_excludes_default_dirs(tmp_path, patch_project_root):
    """Directories in DEFAULT_EXCLUSIONS (like __pycache__) are pruned."""
    patch_project_root(tmp_path)

    src = tmp_path / "pkg"
    src.mkdir()
    (src / "main.py").write_text("x = 1")

    cache_dir = src / "__pycache__"
    cache_dir.mkdir()
    (cache_dir / "main.cpython-312.pyc.py").write_text("cached")

    files = find_source_files(str(src), [".py"])
    assert len(files) == 1
    assert any("main.py" in f for f in files)
    assert not any("__pycache__" in f for f in files)


def test_find_source_files_with_explicit_exclusion(tmp_path, patch_project_root):
    """Explicit exclusions filter out matching paths."""
    patch_project_root(tmp_path)

    src = tmp_path / "src"
    src.mkdir()
    (src / "keep.py").write_text("keep")

    gen = src / "generated"
    gen.mkdir()
    (gen / "auto.py").write_text("auto")

    files = find_source_files(
        str(src),
        [".py"],
        SourceDiscoveryOptions(exclusions=("generated",)),
    )
    assert len(files) == 1
    assert any("keep.py" in f for f in files)
    assert not any("generated" in f for f in files)


def test_find_source_files_excludes_prefixed_virtualenv_dirs(tmp_path, patch_project_root):
    """Prefixed virtualenv directories (.venv-*, venv-*) are pruned."""
    patch_project_root(tmp_path)

    src = tmp_path / "src"
    src.mkdir()
    (src / "keep.py").write_text("keep")

    hidden_venv = src / ".venv-custom"
    hidden_venv.mkdir()
    (hidden_venv / "skip_hidden.py").write_text("skip")

    named_venv = src / "venv-project"
    named_venv.mkdir()
    (named_venv / "skip_named.py").write_text("skip")

    files = find_source_files(str(src), [".py"])
    assert files == ["src/keep.py"]


def test_set_exclusions(monkeypatch):
    """set_exclusions() updates the runtime context exclusion config."""
    original = get_exclusions()
    try:
        set_exclusions(["vendor", "third_party"])
        assert get_exclusions() == ("vendor", "third_party")
    finally:
        set_exclusions(list(original))
        clear_source_file_cache_for_tests()


def test_grep_files(tmp_path, patch_project_root):
    """grep_files returns (filepath, lineno, line) tuples for matches."""
    patch_project_root(tmp_path)

    f1 = tmp_path / "a.py"
    f1.write_text("def foo():\n    return 42\n")
    f2 = tmp_path / "b.py"
    f2.write_text("class Bar:\n    pass\n")

    results = grep_files(r"def\s+\w+", [str(f1), str(f2)])
    assert len(results) == 1
    filepath, lineno, line = results[0]
    assert filepath == str(f1)
    assert lineno == 1
    assert "def foo" in line


def test_grep_files_no_match(tmp_path, patch_project_root):
    """grep_files returns empty list when nothing matches."""
    patch_project_root(tmp_path)

    f1 = tmp_path / "c.py"
    f1.write_text("x = 1\ny = 2\n")

    results = grep_files(r"zzz_nonexistent", [str(f1)])
    assert results == []


def test_grep_files_multiple_matches(tmp_path, patch_project_root):
    """grep_files finds multiple matches across lines and files."""
    patch_project_root(tmp_path)

    f1 = tmp_path / "d.py"
    f1.write_text("TODO: fix\nok\nTODO: refactor\n")

    results = grep_files(r"TODO", [str(f1)])
    assert len(results) == 2
    assert results[0][1] == 1
    assert results[1][1] == 3


def test_grep_files_containing(tmp_path, patch_project_root):
    """grep_files_containing maps names to sets of files containing them."""
    patch_project_root(tmp_path)

    f1 = tmp_path / "m1.py"
    f1.write_text("import foo\nfrom bar import baz\n")
    f2 = tmp_path / "m2.py"
    f2.write_text("import baz\nx = foo\n")

    result = grep_files_containing({"foo", "baz"}, [str(f1), str(f2)])

    assert "foo" in result
    assert str(f1) in result["foo"]
    assert str(f2) in result["foo"]

    assert "baz" in result
    assert str(f1) in result["baz"]
    assert str(f2) in result["baz"]


def test_grep_files_containing_word_boundary(tmp_path, patch_project_root):
    """Word boundary prevents partial matches by default."""
    patch_project_root(tmp_path)

    f1 = tmp_path / "wb.py"
    f1.write_text("foobar\n")

    result = grep_files_containing({"foo"}, [str(f1)])
    assert "foo" not in result


def test_grep_files_containing_empty_names(tmp_path, monkeypatch):
    """Empty names set returns empty dict."""
    result = grep_files_containing(set(), [])
    assert result == {}


def test_grep_count_files(tmp_path, patch_project_root):
    """grep_count_files returns list of files containing the name."""
    patch_project_root(tmp_path)

    f1 = tmp_path / "g1.py"
    f1.write_text("alpha = 1\n")
    f2 = tmp_path / "g2.py"
    f2.write_text("beta = 2\n")
    f3 = tmp_path / "g3.py"
    f3.write_text("alpha = 3\n")

    result = grep_count_files("alpha", [str(f1), str(f2), str(f3)])
    assert len(result) == 2
    assert str(f1) in result
    assert str(f3) in result
    assert str(f2) not in result


def test_compute_tool_hash_format():
    """compute_tool_hash returns a 12-char hex string."""
    h = compute_tool_hash()
    assert isinstance(h, str)
    assert len(h) == 12
    int(h, 16)


def test_compute_tool_hash_deterministic():
    """Calling compute_tool_hash twice returns the same value."""
    assert compute_tool_hash() == compute_tool_hash()


def test_check_tool_staleness_matches():
    """Returns None when stored hash matches current."""
    current = compute_tool_hash()
    state = {"tool_hash": current}
    assert check_tool_staleness(state, deep=True) is None


def test_check_tool_staleness_differs():
    """Returns warning string when hash differs."""
    state = {"tool_hash": "aaaaaaaaaaaa"}
    result = check_tool_staleness(state, deep=True)
    assert result is not None
    assert "changed" in result.lower()
    assert "aaaaaaaaaaaa" in result


def test_check_tool_staleness_no_stored_hash():
    """Returns None when no tool_hash in state (first run)."""
    assert check_tool_staleness({}, deep=True) is None
    assert check_tool_staleness({"other_key": "val"}, deep=True) is None


def test_check_tool_staleness_default_ignores_hash_and_never_hashes(monkeypatch):
    """The cheap default must not recompute the hash, even when one is stored."""
    def _explode(**_kwargs):
        raise AssertionError("cheap staleness check must not hash the package")

    monkeypatch.setattr(tooling_mod, "_compute_tool_hash_with_diagnostics", _explode)

    assert check_tool_staleness({"tool_hash": "aaaaaaaaaaaa"}) is None


def test_check_tool_staleness_cheap_reports_version_change(monkeypatch):
    """A version bump is reported from recorded metadata, without hashing."""
    monkeypatch.setattr(tooling_mod, "current_tool_version", lambda: "2.0.0")

    result = check_tool_staleness({"tool_version": "1.0.0"})

    assert result is not None
    assert "1.0.0" in result
    assert "2.0.0" in result


def test_check_tool_staleness_cheap_ignores_matching_version(monkeypatch):
    monkeypatch.setattr(tooling_mod, "current_tool_version", lambda: "1.0.0")

    assert check_tool_staleness({"tool_version": "1.0.0"}) is None


def test_check_tool_staleness_cheap_tolerates_unknown_version(monkeypatch):
    """No recorded or no discoverable version means no claim either way."""
    monkeypatch.setattr(tooling_mod, "current_tool_version", lambda: "")

    assert check_tool_staleness({"tool_version": "1.0.0"}) is None
    assert check_tool_staleness({}) is None


def test_current_tool_version_is_non_raising(monkeypatch):
    """The version lookup feeds status; it must never raise."""
    monkeypatch.setattr(
        tooling_mod.importlib.metadata, "version", lambda _name: "1.2.3"
    )
    tooling_mod.current_tool_version.cache_clear()
    try:
        version = tooling_mod.current_tool_version()
    finally:
        tooling_mod.current_tool_version.cache_clear()

    assert version == "1.2.3"
    assert isinstance(version, str)


def test_current_tool_version_falls_back_when_metadata_is_unavailable(monkeypatch):
    """A source checkout has no distribution metadata, so read pyproject.toml."""
    tooling_mod.current_tool_version.cache_clear()

    def _missing(_name: str) -> str:
        raise tooling_mod.importlib.metadata.PackageNotFoundError("amussis")

    monkeypatch.setattr(tooling_mod.importlib.metadata, "version", _missing)
    monkeypatch.setattr(tooling_mod, "_version_from_pyproject", lambda: "9.9.9")
    try:
        assert tooling_mod.current_tool_version() == "9.9.9"
    finally:
        tooling_mod.current_tool_version.cache_clear()


def test_check_tool_staleness_reports_unreadable_files(tmp_path, monkeypatch):
    """Staleness warning includes unreadable-file diagnostics."""
    tool_dir = tmp_path / "tool"
    tool_dir.mkdir()
    readable = tool_dir / "ok.py"
    readable.write_text("x = 1\n")
    unreadable = tool_dir / "broken.py"
    unreadable.write_text("x = 2\n")

    original_read_bytes = Path.read_bytes

    def _patched_read_bytes(path_obj: Path):
        if path_obj == unreadable:
            raise OSError("permission denied")
        return original_read_bytes(path_obj)

    monkeypatch.setattr(Path, "read_bytes", _patched_read_bytes, raising=True)
    monkeypatch.setattr(tooling_mod, "TOOL_DIR", tool_dir)

    result = check_tool_staleness({"tool_hash": "aaaaaaaaaaaa"}, deep=True)
    assert result is not None
    assert "unreadable file" in result


def test_read_code_snippet_basic(tmp_path, patch_project_root):
    """Returns lines around target with arrow marker."""
    f = tmp_path / "test.py"
    f.write_text("line1\nline2\nline3\nline4\nline5\n")
    patch_project_root(tmp_path)
    result = read_code_snippet("test.py", 3, context=1)
    assert result is not None
    assert "→" in result
    assert "line3" in result
    assert "line2" in result
    assert "line4" in result


def test_read_code_snippet_first_line(tmp_path, patch_project_root):
    """First line should work without negative indices."""
    f = tmp_path / "test.py"
    f.write_text("first\nsecond\nthird\n")
    patch_project_root(tmp_path)
    result = read_code_snippet("test.py", 1, context=1)
    assert result is not None
    assert "first" in result
    assert "→" in result


def test_read_code_snippet_out_of_range(tmp_path, patch_project_root):
    """Line out of range returns None."""
    f = tmp_path / "test.py"
    f.write_text("only line\n")
    patch_project_root(tmp_path)
    assert read_code_snippet("test.py", 99) is None
    assert read_code_snippet("test.py", 0) is None


def test_read_code_snippet_nonexistent_file(tmp_path, patch_project_root):
    """Missing file returns None."""
    patch_project_root(tmp_path)
    assert read_code_snippet("no_such_file.py", 1) is None


def test_read_code_snippet_long_line_truncated(tmp_path, patch_project_root):
    """Lines longer than 120 chars are truncated."""
    f = tmp_path / "test.py"
    f.write_text("x" * 200 + "\n")
    patch_project_root(tmp_path)
    result = read_code_snippet("test.py", 1, context=0)
    assert result is not None
    assert "..." in result
    assert len(result.split("│")[1].strip()) <= 120


def test_utils_text_read_code_snippet_project_root_override(tmp_path):
    """utils_text helper supports explicit project_root override."""
    f = tmp_path / "sample.py"
    f.write_text("one\ntwo\nthree\n")

    result = utils_text_mod.read_code_snippet("sample.py", 2, project_root=tmp_path)
    assert result is not None
    assert "two" in result
    assert "→" in result


def test_utils_text_read_code_snippet_absolute_path(tmp_path):
    """Absolute paths are read directly, regardless of project_root."""
    f = tmp_path / "absolute.py"
    f.write_text("alpha\nbeta\n")

    result = utils_text_mod.read_code_snippet(
        str(f), 1, project_root=tmp_path / "does-not-matter"
    )
    assert result is not None
    assert "alpha" in result

def test_strip_c_style_comments_preserves_length_and_line_structure():
    """Comments are blanked in place: same length, same newline positions."""
    source = "a/*x*/b\nkeep(); // tail\nc\n"
    stripped = utils_text_mod.strip_c_style_comments(source)
    assert len(stripped) == len(source)
    assert stripped.count("\n") == source.count("\n")
    assert "/*" not in stripped and "*/" not in stripped and "//" not in stripped
    assert stripped.splitlines()[0].strip() == "a     b"

def test_strip_c_style_comments_preserves_string_literals():
    source = 'x = "a /* not a comment */ b"; // real\n'
    stripped = utils_text_mod.strip_c_style_comments(source)
    assert '"a /* not a comment */ b"' in stripped
    assert len(stripped) == len(source)

def test_strip_c_style_comments_unterminated_block_preserves_line_count():
    """An unterminated /* blanks to end of text instead of truncating it."""
    source = "keep();\n/* dangling\nmore\n"
    stripped = utils_text_mod.strip_c_style_comments(source)
    assert len(stripped) == len(source)
    assert stripped.count("\n") == source.count("\n")
    assert stripped.startswith("keep();\n")

def test_strip_c_style_comments_skips_raw_and_verbatim_strings():
    """Raw/verbatim string contents cannot open or close comments."""
    source = (
        'p = R"(he said "hi" /* nope */ end)";\n'
        'q = @"say ""hi"" // nope";\n'
        "real_strcpy(a, b);\n"
    )
    stripped = utils_text_mod.strip_c_style_comments(source)
    assert stripped.splitlines()[2].strip() == "real_strcpy(a, b);"
    assert len(stripped) == len(source)

def test_strip_c_style_comments_multiline_verbatim_keeps_line_alignment():
    source = 'var q = @"first\nsecond ""x"" /* nope */";\nreal_strcpy(a, b);\n'
    stripped = utils_text_mod.strip_c_style_comments(source)
    assert stripped.splitlines()[2].strip() == "real_strcpy(a, b);"
    assert stripped.count("\n") == source.count("\n")

def test_raw_string_end_matcher_shape_rules():
    assert utils_text_mod._raw_string_end('R"(x)"', 1) == 6
    assert utils_text_mod._raw_string_end('R"d(x)d"', 1) == 8
    assert utils_text_mod._raw_string_end('"plain"', 0) is None
    assert utils_text_mod._raw_string_end('R " (x)"', 2) is None
    assert utils_text_mod._raw_string_end('R"x"', 1) is None
    assert utils_text_mod._raw_string_end('R"a b(x)a b"', 1) is None
    assert utils_text_mod._raw_string_end('R"' + "a" * 17 + "(x)" + "a" * 17 + '"', 1) is None
    assert utils_text_mod._raw_string_end('R"delim(x)"', 1) is None

def test_verbatim_string_end_matcher_shape_rules():
    assert utils_text_mod._verbatim_string_end('@"a""b"', 1) == 7
    assert utils_text_mod._verbatim_string_end('$@"x"', 2) == 5
    assert utils_text_mod._verbatim_string_end('@$"x"', 2) == 5
    assert utils_text_mod._verbatim_string_end('"plain"', 0) is None
    assert utils_text_mod._verbatim_string_end('@" unterminated', 1) is None
    assert utils_text_mod._verbatim_string_end('$"not verbatim"', 2) is None


_REFERENCE_INTERPOLATED_PREFIXES = {"$", "$@", "@$", "f", "fr", "rf"}


def _reference_prefix(text: str, index: int) -> str:
    prefix_start = index - 1
    while prefix_start >= 0 and (
        text[prefix_start].isalpha() or text[prefix_start] in ("$", "@")
    ):
        prefix_start -= 1
    return text[prefix_start + 1 : index].lower()


def _reference_is_verbatim_interpolated(prefix: str) -> bool:
    return prefix in {"$", "$@", "@$"} or prefix.rstrip("@") in {"f", "fr", "rf"}


def _reference_prefixed_quote_end(
    text: str, masked: list, index: int
) -> int | None:
    raw_end = utils_text_mod._raw_string_end(text, index)
    if raw_end is not None:
        utils_text_mod._mask_range(masked, index, raw_end)
        return raw_end
    verbatim_end = utils_text_mod._verbatim_string_end(text, index)
    if verbatim_end is None:
        return None
    utils_text_mod._mask_range(masked, index, verbatim_end)
    prefix = _reference_prefix(text, index)
    if _reference_is_verbatim_interpolated(prefix):
        _reference_restore_interpolations(text, masked, index, verbatim_end, "{")
    return verbatim_end


def _reference_line_limit(text: str, start: int) -> tuple[int, int]:
    boundary = text.find("\n", start)
    if boundary == -1:
        return -1, len(text)
    limit = boundary
    while limit != -1:
        run = 0
        scan = limit - 1
        while scan >= start and text[scan] == "\\":
            run += 1
            scan -= 1
        if run % 2 == 1:
            limit = text.find("\n", limit + 1)
        else:
            break
    if limit == -1:
        limit = len(text)
    return boundary, limit


def _reference_scan_quote_end(
    text: str, cursor: int, limit: int, delimiter: str
) -> int | None:
    length = len(text)
    while cursor < limit:
        if text[cursor] == "\\":
            cursor += 1
            if cursor < length and text[cursor] == "\n":
                cursor += 1
                continue
            cursor += 1
            continue
        if text.startswith(delimiter, cursor):
            return cursor + len(delimiter)
        cursor += 1
    return None


def _reference_restore_if_interpolated(
    text: str, masked: list, index: int, end: int, quote: str
) -> None:
    prefix = _reference_prefix(text, index)
    interpolated = quote == "`" or prefix in _REFERENCE_INTERPOLATED_PREFIXES
    if interpolated:
        _reference_restore_interpolations(
            text, masked, index, end, "${" if quote == "`" else "{"
        )


def _reference_scan_quote(
    text: str, masked: list, index: int, quote: str
) -> int:
    triple = text.startswith(quote * 3, index)
    delimiter = quote * 3 if triple else quote
    cursor = index + len(delimiter)
    if triple:
        boundary, limit = -1, len(text)
    else:
        boundary, limit = _reference_line_limit(text, cursor)
    end = _reference_scan_quote_end(text, cursor, limit, delimiter)
    if end is None:
        return boundary + 1 if boundary != -1 else len(text)
    utils_text_mod._mask_range(masked, index, end)
    _reference_restore_if_interpolated(text, masked, index, end, quote)
    return end


def _reference_mask_string_literals(text: str) -> str:
    """Pre-optimization character-walking implementation, kept as the oracle.

    The optimized ``mask_string_literals`` must reproduce this output exactly
    for every input, including unterminated strings, escaped quotes, and
    interpolation restores, because security detectors key off the positions
    it blanks.
    """
    masked = list(text)
    length = len(text)
    index = 0
    while index < length:
        quote = text[index]
        if quote not in ("'", '"', "`"):
            index += 1
            continue

        if quote == '"':
            prefixed_end = _reference_prefixed_quote_end(text, masked, index)
            if prefixed_end is not None:
                index = prefixed_end
                continue

        index = _reference_scan_quote(text, masked, index, quote)
    return "".join(masked)


def _opens_interpolation(source: str, cursor: int) -> bool:
    return source[cursor] == "{" and not source.startswith("{{", cursor)


def _closes_interpolation(source: str, cursor: int) -> bool:
    return source[cursor] == "}" and not source.startswith("}}", cursor)


def _reference_balanced_end(source: str, start: int, end: int) -> int | None:
    depth = 1
    cursor = start
    while cursor < end and depth:
        if _opens_interpolation(source, cursor):
            depth += 1
        elif _closes_interpolation(source, cursor):
            depth -= 1
        cursor += 1
    if depth == 0:
        return cursor
    return None


def _reference_restore_interpolations(
    source: str, masked: list, start: int, end: int, opener: str
) -> None:
    """Absolute-coordinate interpolation restore of the reference oracle."""
    index = start
    limit = end - len(opener) + 1
    while index < limit:
        if not source.startswith(opener, index):
            index += 1
            continue
        balanced_end = _reference_balanced_end(
            source, index + len(opener), end
        )
        if balanced_end is None:
            index += len(opener)
            continue
        masked[index:balanced_end] = source[index:balanced_end]
        index = balanced_end


_MASK_EQUIVALENCE_CORPUS = [
    "",
    "no quotes at all\njust prose 123\n",
    "x = 'a'\n",
    'x = "a"\n',
    "x = `a`\n",
    'x = "a\\"b"\n',
    'x = "a\\\\"\n',
    'x = "a\\\nb"\n',
    'x = "a\\n"\n',
    'x = "unterminated\nnext()\n',
    "x = 'unterminated\n",
    'x = """triple\nline rand()\nend"""\n',
    "x = '''triple\nline'''\n",
    'x = R"(raw rand() "q" )" ; rand(x)\n',
    'x = R"d(a)d";\n',
    'x = R"unterminated(abc\nnext()\n',
    's = @"verbatim ""x"" rand()"; rand(y)\n',
    's = $@"v {new Rand()} rand()"; rand(y)\n',
    's = @$"v {new Rand()} rand()"; rand(y)\n',
    'msg = f"@{rand(secret)}"\n',
    'msg = f"{a{b}c} rand()"\n',
    'msg = f"{{literal}} {code()}"\n',
    'msg = rf"x {code()} rand()"\n',
    'msg = fr"x {code()}"\n',
    'msg = F"x {code()}"\n',
    "// don't use \"x\" here; rand()\n",
    "// don't mask me; rand() for secrets\n",
    "a = 'it''s' ; b = \"x\"\n",
    "a = '\\\\' ; b = \"x\"\n",
    "x = 'abc' + \"def\" + `ghi`\n",
    "x = \"✓ unicode ünïcode \"\n",
    "x = '✓' ; y = \"rand()\"\n",
    "x = \"a\" # trailing ' quote\n",
    "x = \"\"\n",
    "x = ''\n",
    "x = \"\"\"\"\"\"\n",
    "x = ''''''\n",
    "x = \"\"\"\"\"\n",
    "x = 'a\\\n",
    'x = "a\\\r\nb"\n',
    "prefix_\"not a prefix\"\n",
    "$ 'x'\n",
    "@ 'x'\n",
    "R \"x\"\n",
    'x = "a" ; y = R"(b)" ; z = @"c"\n',
]


@pytest.mark.parametrize("case", _MASK_EQUIVALENCE_CORPUS)
def test_mask_string_literals_matches_reference_oracle(case):
    """Every literal shape the security detector meets masks identically."""
    assert utils_text_mod.mask_string_literals(case) == (
        _reference_mask_string_literals(case)
    )


def test_mask_string_literals_matches_reference_oracle_generated():
    """Generated combinatorial sources mask identically for both scanners."""
    import random

    alphabet = [
        '"', "'", "`", "\\", "\n", "\r", "{", "}", "$", "@", "R", "f", "r",
        "a", " ", "(", ")", "✓", "", "1",
    ]
    rng = random.Random(1234)
    for _ in range(1500):
        n = rng.randrange(0, 40)
        case = "".join(rng.choice(alphabet) for _ in range(n))
        assert utils_text_mod.mask_string_literals(case) == (
            _reference_mask_string_literals(case)
        )


def _mask_benchmark_source(size: int = 1_000_000) -> str:
    """Deterministic quote-dense source blob used for the throughput pin."""
    chunk = (
        'def f_@(x):\n'
        '    """Docstring with rand() and unicode ✓ and do not prose."""\n'
        '    s = "literal @ with \\"escaped\\" quotes and rand()"\n'
        "    t = 'single @ text'\n"
        '    u = f"value {x + @} and rand(secret)"\n'
        '    # comment with // and /* markers */ and rand()\n'
        '    return system(f"cmd @")  # tail comment\n'
    )
    parts = []
    total = 0
    i = 0
    while total < size:
        part = chunk.replace("@", str(i))
        parts.append(part)
        total += len(part)
        i += 1
    return "".join(parts)


def test_mask_string_literals_throughput_beats_reference():
    """The span-jumping scanner is measurably faster than the char walker.

    The pre-optimization scanner walked every character and materialised the
    input as a list (~11 MB/s on this blob). The replacement jumps between
    quote characters; the pin requires a conservative 2x improvement measured
    on the same input in the same process.
    """
    text = _mask_benchmark_source()
    for _ in range(2):
        utils_text_mod.mask_string_literals(text)
        _reference_mask_string_literals(text)

    def _best(fn, runs=3):
        times = []
        for _ in range(runs):
            start = time.perf_counter()
            fn(text)
            times.append(time.perf_counter() - start)
        return min(times)

    reference = _best(_reference_mask_string_literals)
    optimized = _best(utils_text_mod.mask_string_literals)
    assert utils_text_mod.mask_string_literals(text) == (
        _reference_mask_string_literals(text)
    )
    assert optimized < reference / 2, (
        f"mask regression: optimized={optimized:.4f}s reference={reference:.4f}s"
    )


def test_mask_string_literals_no_quote_input_returns_input():
    """Files without a single quote skip masking entirely."""
    text = "x = 1\nreturn x\n"
    assert utils_text_mod.mask_string_literals(text) == text


def test_strip_c_style_comments_cache_never_retains_input_text():
    """The digest-keyed cache stores only stripped results, not the input."""
    utils_text_mod.clear_text_caches()
    body = "int x = 1; // comment\n" * 40
    utils_text_mod.strip_c_style_comments(body)

    digest = utils_text_mod.hashlib.blake2b(
        body.encode("utf-8", "surrogatepass"), digest_size=16
    ).digest()
    assert digest in utils_text_mod._strip_cache
    assert utils_text_mod._strip_cache[digest] == (
        utils_text_mod._strip_c_style_comments_uncached(body)
    )
    for key in utils_text_mod._strip_cache:
        assert isinstance(key, bytes)
        assert len(key) == 16


def test_strip_c_style_comments_cache_bounds_retained_bytes():
    """Eviction keeps retained bytes within the documented budget."""
    utils_text_mod.clear_text_caches()
    body = "int x = 1; // comment\n" * 900
    texts = [f"/* file {i} */\n" + body for i in range(2000)]
    for text in texts:
        utils_text_mod.strip_c_style_comments(text)

    assert utils_text_mod._strip_cache_bytes <= utils_text_mod._STRIP_CACHE_BYTES
    assert len(utils_text_mod._strip_cache) < len(texts)
    # Every digest still produced a correct stripped result, evicted or not.
    sample = texts[0]
    assert utils_text_mod.strip_c_style_comments(sample) == (
        utils_text_mod._strip_c_style_comments_uncached(sample)
    )
    utils_text_mod.clear_text_caches()


def test_strip_c_style_comments_cache_hit_is_identical_to_uncached():
    """A warm hit returns the same string object the miss computed."""
    utils_text_mod.clear_text_caches()
    text = "keep(); /* drop */ // gone\n"
    first = utils_text_mod.strip_c_style_comments(text)
    second = utils_text_mod.strip_c_style_comments(text)
    assert first is second
    assert first == utils_text_mod._strip_c_style_comments_uncached(text)
    utils_text_mod.clear_text_caches()


def test_strip_c_style_comments_cache_clear_empties_entries():
    """``clear_text_caches`` frees the stripped-text cache for scan boundaries."""
    utils_text_mod.clear_text_caches()
    utils_text_mod.strip_c_style_comments("a // b\n")
    assert utils_text_mod._strip_cache_bytes > 0
    utils_text_mod.clear_text_caches()
    assert len(utils_text_mod._strip_cache) == 0
    assert utils_text_mod._strip_cache_bytes == 0


def test_scan_cache_boundaries_clear_text_caches(tmp_path):
    """``enable_file_cache``/``disable_file_cache`` drop stripped text too."""
    from amussis.base.discovery.source import disable_file_cache, enable_file_cache

    utils_text_mod.clear_text_caches()
    enable_file_cache()
    utils_text_mod.strip_c_style_comments("int a; // c\n")
    assert utils_text_mod._strip_cache_bytes > 0
    disable_file_cache()
    assert len(utils_text_mod._strip_cache) == 0
    assert utils_text_mod._strip_cache_bytes == 0
    # Enabling a fresh pass also starts clean even if a previous pass leaked.
    utils_text_mod.strip_c_style_comments("int a; // c\n")
    assert utils_text_mod._strip_cache_bytes > 0
    enable_file_cache()
    assert len(utils_text_mod._strip_cache) == 0
    disable_file_cache()
