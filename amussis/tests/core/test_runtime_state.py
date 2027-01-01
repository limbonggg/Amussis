"""Tests for scoped runtime state behavior."""

from __future__ import annotations

import amussis.base.runtime_state as runtime_state
import os
import stat
import threading

import pytest

from amussis.base.discovery.source import (
    disable_file_cache,
    enable_file_cache,
    get_exclusions,
    is_file_cache_enabled,
    set_exclusions,
)


def test_runtime_scope_isolates_exclusions():
    original = get_exclusions()
    set_exclusions(["global-only"])
    try:
        with runtime_state.runtime_scope(runtime_state.make_runtime_context()):
            assert get_exclusions() == ()
            set_exclusions(["scoped-only"])
            assert get_exclusions() == ("scoped-only",)

        assert get_exclusions() == ("global-only",)
    finally:
        set_exclusions(list(original))


def test_runtime_scope_restores_file_cache_flag():
    disable_file_cache()
    assert not is_file_cache_enabled()

    with runtime_state.runtime_scope(runtime_state.make_runtime_context()):
        assert not is_file_cache_enabled()
        enable_file_cache()
        assert is_file_cache_enabled()

    assert not is_file_cache_enabled()


def test_source_file_cache_is_scoped():
    key = ("scan", ".py")
    runtime_state.current_runtime_context().source_file_cache.clear()
    runtime_state.current_runtime_context().source_file_cache.put(key, ("global.py",))

    with runtime_state.runtime_scope(runtime_state.make_runtime_context()):
        cache = runtime_state.current_runtime_context().source_file_cache
        assert cache.get(key) is None
        cache.put(key, ("scoped.py",))
        assert cache.get(key) == ("scoped.py",)

    assert runtime_state.current_runtime_context().source_file_cache.get(key) == (
        "global.py",
    )


def test_treesitter_parse_cache_is_scoped():
    from amussis.languages._framework.treesitter.imports.cache import (
        current_parse_tree_cache,
    )

    global_cache = current_parse_tree_cache()
    global_cache.enable()
    global_cache._trees[("global.py", "python")] = (b"src", object())

    with runtime_state.runtime_scope(runtime_state.make_runtime_context()):
        scoped_cache = current_parse_tree_cache()
        assert scoped_cache is not global_cache
        assert scoped_cache._trees == {}

    assert current_parse_tree_cache() is global_cache
    global_cache.disable()


def test_file_text_cache_read_result_success(tmp_path):
    file_path = tmp_path / "ok.py"
    file_path.write_text("print('ok')\n")
    cache = runtime_state.FileTextCache()

    result = cache.read_result(str(file_path))
    assert result.ok is True
    assert result.content == "print('ok')\n"
    assert result.error_kind is None
    assert cache.last_error_kind(str(file_path)) is None


def test_file_text_cache_read_result_tracks_error_kind(tmp_path):
    missing_path = tmp_path / "missing.py"
    cache = runtime_state.FileTextCache()

    result = cache.read_result(str(missing_path))
    assert result.ok is False
    assert result.content is None
    assert result.error_kind == "FileNotFoundError"
    assert cache.last_error_kind(str(missing_path)) == "FileNotFoundError"


def test_file_text_cache_ignores_process_locale_for_utf8_sources(tmp_path, monkeypatch):
    file_path = tmp_path / "café.py"
    file_path.write_text("café = 1\n", encoding="utf-8")
    monkeypatch.setattr("locale.getpreferredencoding", lambda *_args, **_kwargs: "ascii")
    cache = runtime_state.FileTextCache()

    result = cache.read_result(str(file_path))

    assert result.ok is True
    assert result.content == "café = 1\n"


def test_file_text_cache_honors_python_encoding_cookie(tmp_path):
    file_path = tmp_path / "latin.py"
    file_path.write_bytes(b"# -*- coding: latin-1 -*-\ncaf\xe9 = 1\n")
    cache = runtime_state.FileTextCache()

    result = cache.read_result(str(file_path))

    assert result.ok is True
    assert result.content.endswith("café = 1\n")


def test_file_text_cache_reports_undecodable_text_as_unread(tmp_path):
    file_path = tmp_path / "bad.txt"
    file_path.write_bytes(b"\xff\xfe")
    cache = runtime_state.FileTextCache()

    result = cache.read_result(str(file_path))

    assert result.ok is False
    assert result.content is None
    assert result.error_kind == "UnicodeDecodeError"


@pytest.mark.parametrize(
    ("filename", "raw", "expected"),
    [
        (
            "utf8_crlf.txt",
            b"caf\xc3\xa9 = 1\r\nnext = 2\r\n",
            "café = 1\nnext = 2\n",
        ),
        (
            "utf8_cr.txt",
            b"caf\xc3\xa9 = 1\rnext = 2\r",
            "café = 1\nnext = 2\n",
        ),
        (
            "bom_crlf.py",
            b"\xef\xbb\xbfcaf\xc3\xa9 = 1\r\n",
            "café = 1\n",
        ),
        (
            "bom_cr.py",
            b"\xef\xbb\xbfcaf\xc3\xa9 = 1\r",
            "café = 1\n",
        ),
        (
            "latin_crlf.py",
            b"# -*- coding: latin-1 -*-\r\ncaf\xe9 = 1\r\n",
            "# -*- coding: latin-1 -*-\ncafé = 1\n",
        ),
        (
            "latin_cr.py",
            b"# -*- coding: latin-1 -*-\rcaf\xe9 = 1\r",
            "# -*- coding: latin-1 -*-\ncafé = 1\n",
        ),
        (
            "second_line_cr.py",
            b"#!/usr/bin/env python\r# -*- coding: latin-1 -*-\rcaf\xe9 = 1\r",
            "#!/usr/bin/env python\n# -*- coding: latin-1 -*-\ncafé = 1\n",
        ),
    ],
)
def test_file_text_cache_normalizes_crlf_and_lone_cr(
    tmp_path, filename, raw, expected
):
    file_path = tmp_path / filename
    file_path.write_bytes(raw)
    cache = runtime_state.FileTextCache()
    cache.enable()

    first = cache.read_result(str(file_path))
    file_path.write_bytes(b"changed\r\n")
    second = cache.read_result(str(file_path))
    cache.disable()

    assert first.ok is True
    assert first.content == expected
    assert second.content == expected


@pytest.mark.parametrize(
    ("filename", "raw"),
    [
        ("unknown_cr.py", b"# -*- coding: no-such-codec -*-\rx = 1\r"),
        ("malformed_cr.py", b"# -*- coding: -*-\rx = 1\r"),
        ("malformed_crlf.py", b"# -*- coding: -*-\r\nx = 1\r\n"),
    ],
)
def test_file_text_cache_rejects_unknown_or_malformed_python_cookies(
    tmp_path, filename, raw
):
    file_path = tmp_path / filename
    file_path.write_bytes(raw)
    cache = runtime_state.FileTextCache()

    result = cache.read_result(str(file_path))

    assert result.ok is False
    assert result.content is None
    assert result.error_kind == "SyntaxError"


def test_file_text_cache_read_result_refuses_non_regular_file(tmp_path, monkeypatch):
    """A FIFO/device behind a repo-named path must degrade, not hang the scan."""
    cache = runtime_state.FileTextCache()
    if hasattr(os, "mkfifo"):
        fifo_path = tmp_path / "pipe.py"
        os.mkfifo(fifo_path)

        def _writer():
            # Blocks in open() until a reader arrives; paired with either the
            # helper's own open (unbounded-read regression) or the release fd
            # opened in the finally clause below.
            fd = os.open(fifo_path, os.O_WRONLY)
            os.write(fd, b"payload\n")
            os.close(fd)

        writer = threading.Thread(target=_writer, daemon=True)
        writer.start()
        try:
            result = cache.read_result(str(fifo_path))
        finally:
            # If the helper never opened the FIFO the writer is still blocked;
            # a held nonblocking reader fd pairs with it so the thread exits.
            release_fd = os.open(fifo_path, os.O_RDONLY | os.O_NONBLOCK)
            try:
                writer.join(timeout=2)
            finally:
                os.close(release_fd)
        key = str(fifo_path)
    else:
        stand_in = tmp_path / "stand_in.py"
        stand_in.write_text("payload\n")
        real_stat = os.stat

        def _forged_stat(path, *args, **kwargs):
            resolved = real_stat(path, *args, **kwargs)
            if str(path) == str(stand_in):
                mode = stat.S_IFIFO | 0o644
                return os.stat_result((mode,) + tuple(resolved)[1:])
            return resolved

        monkeypatch.setattr(os, "stat", _forged_stat)
        result = cache.read_result(str(stand_in))
        key = str(stand_in)

    assert result.ok is False
    assert result.content is None
    assert result.error_kind == "OSError"
    assert cache.last_error_kind(key) == "OSError"


def test_file_text_cache_read_result_refuses_oversized_file(tmp_path, monkeypatch):
    """A regular file beyond the read budget must degrade, not exhaust memory."""
    big_path = tmp_path / "big.py"
    big_path.write_text("x" * 128)
    monkeypatch.setattr(runtime_state, "_MAX_READ_BYTES", 16, raising=True)
    cache = runtime_state.FileTextCache()

    result = cache.read_result(str(big_path))
    assert result.ok is False
    assert result.content is None
    assert result.error_kind == "OSError"
    assert cache.last_error_kind(str(big_path)) == "OSError"


def test_file_text_cache_resolves_relative_key_against_runtime_root(
    tmp_path, monkeypatch
):
    """A relative key must anchor at the runtime's project root, not the CWD."""
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    runtime = runtime_state.make_runtime_context()
    runtime.project_root = root
    with runtime_state.runtime_scope(runtime):
        cache = runtime.file_text_cache
        result = cache.read_result("a.py")
        assert result.ok is True
        assert result.content == "x = 1\n"
        assert cache.last_error_kind("a.py") is None


def test_file_text_cache_anchors_at_owning_runtime_not_ambient(tmp_path, monkeypatch):
    """A cache owned by an explicit runtime must not borrow the ambient root."""
    owner_root = tmp_path / "owner"
    owner_root.mkdir()
    (owner_root / "a.py").write_text("owner = 1\n")
    ambient_root = tmp_path / "ambient"
    ambient_root.mkdir()
    (ambient_root / "a.py").write_text("ambient = 1\n")
    monkeypatch.chdir(tmp_path)

    owner = runtime_state.make_runtime_context()
    owner.project_root = owner_root
    ambient = runtime_state.make_runtime_context()
    ambient.project_root = ambient_root
    with runtime_state.runtime_scope(ambient):
        result = owner.file_text_cache.read_result("a.py")
    assert result.content == "owner = 1\n"


def test_raw_key_callers_read_content_when_cwd_is_not_project_root(
    tmp_path, monkeypatch
):
    """Kotlin deps and the two python detectors consume raw discovery keys.

    They pass project-root-relative paths straight to ``read_file_text``;
    with CWD != project_root every read used to miss silently, and the two
    python detectors additionally emitted ``..``-escaped ``file`` paths.
    """
    from amussis.languages.kotlin.deps import build_kotlin_dep_graph
    from amussis.languages.python.detectors.private_imports import (
        detect_private_imports,
    )
    from amussis.languages.python.detectors.uncalled import (
        detect_uncalled_functions,
    )

    root = tmp_path / "root"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "_helper.py").write_text(
        "def _secret_util():\n    x = 1\n    y = 2\n    z = 3\n    return x + y + z\n"
        "\n"
        "def _orphan_helper():\n    a = 1\n    b = 2\n    c = 3\n    return a + b + c\n"
    )
    (root / "pkg" / "user.py").write_text(
        "from pkg._helper import _secret_util\nprint(_secret_util())\n"
    )
    (root / "other").mkdir()
    (root / "other" / "consumer.py").write_text(
        "from pkg._helper import _secret_util\nuse = _secret_util\n"
    )
    (root / "src").mkdir()
    (root / "src" / "Foo.kt").write_text("package com.example\nclass Foo\n")
    (root / "src" / "Bar.kt").write_text(
        "package com.example\nimport com.example.Foo\nval f = Foo()\n"
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    py_graph = {
        "pkg/_helper.py": {},
        "pkg/user.py": {"imports": {"pkg/_helper.py"}},
        "other/consumer.py": {"imports": {"pkg/_helper.py"}},
    }

    runtime = runtime_state.make_runtime_context()
    runtime.project_root = root
    with runtime_state.runtime_scope(runtime):
        graph = build_kotlin_dep_graph(root, ["src/Foo.kt", "src/Bar.kt"])
        assert graph["src/Foo.kt"]["importers"] == {"src/Bar.kt"}
        assert graph["src/Bar.kt"]["imports"] == {"src/Foo.kt"}

        entries, total_checked = detect_uncalled_functions(root, py_graph)
        assert total_checked == 3  # every file in the graph was checked
        assert entries == [
            {
                "file": "pkg/_helper.py",
                "name": "_orphan_helper",
                "line": 7,
                "loc": 5,
            }
        ]

        entries2, files_checked = detect_private_imports(py_graph)
        assert files_checked == 3
        assert [e["file"] for e in entries2] == ["other/consumer.py"]
        assert entries2[0]["detail"]["target_file"] == "pkg/_helper.py"
