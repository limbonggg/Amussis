"""Tests for amussis.languages.typescript.detectors.logs — tagged console.log detection."""

import locale

from amussis.languages.typescript.detectors.logs import (
    TAG_EXTRACT_RE,
    _fix_logs,
    detect_logs_result,
)
from amussis.languages.typescript.tests._detector_support import (
    _root as _root,
    detect_entries,
    write_source as _write,
)


def _detect(path):
    return detect_entries(detect_logs_result, path)


class TestDetectLogs:
    def test_detects_tagged_console_log(self, tmp_path):
        """Finds console.log with [Tag] prefix."""

        _write(tmp_path, "debug.ts", "console.log('[Debug] something happened');\n")
        entries, total = _detect(tmp_path)
        assert len(entries) == 1
        assert entries[0]["tag"] == "Debug"
        assert total == 1

    def test_detects_console_warn_tagged(self, tmp_path):
        """Finds console.warn with [Tag] prefix."""

        _write(tmp_path, "warn.ts", "console.warn('[Warning] something');\n")
        entries, _ = _detect(tmp_path)
        assert len(entries) == 1
        assert entries[0]["tag"] == "Warning"

    def test_detects_console_info_tagged(self, tmp_path):
        """Finds console.info with [Tag] prefix."""

        _write(tmp_path, "info.ts", "console.info('[Perf] timing data');\n")
        entries, _ = _detect(tmp_path)
        assert len(entries) == 1

    def test_detects_console_debug_tagged(self, tmp_path):
        """Finds console.debug with [Tag] prefix."""

        _write(tmp_path, "dbg.ts", "console.debug('[Trace] step 1');\n")
        entries, _ = _detect(tmp_path)
        assert len(entries) == 1

    def test_no_tag_not_detected(self, tmp_path):
        """console.log without a [Tag] is not detected."""

        _write(tmp_path, "clean.ts", "console.log('normal message');\n")
        entries, _ = _detect(tmp_path)
        assert len(entries) == 0

    def test_multiple_tags_in_one_file(self, tmp_path):
        """Multiple tagged logs in the same file are all detected."""

        _write(
            tmp_path,
            "multi.ts",
            (
                "console.log('[Auth] login attempt');\n"
                "console.log('[Auth] login success');\n"
                "console.log('[Perf] render time');\n"
            ),
        )
        entries, _ = _detect(tmp_path)
        assert len(entries) == 3

    def test_deduplicates_same_line(self, tmp_path):
        """Same file+line is deduplicated (from pattern overlap)."""

        _write(tmp_path, "one.ts", "console.log('[Tag] message');\n")
        entries, _ = _detect(tmp_path)
        assert len(entries) == 1

    def test_returns_file_count(self, tmp_path):
        """detect_logs_result returns total file count."""

        _write(tmp_path, "a.ts", "const x = 1;\n")
        _write(tmp_path, "b.tsx", "const y = 2;\n")
        _, total = _detect(tmp_path)
        assert total == 2

    def test_empty_directory(self, tmp_path):
        """Empty directory returns no entries."""

        entries, total = _detect(tmp_path)
        assert entries == []
        assert total == 0

    def test_emoji_prefixed_tag(self, tmp_path):
        """Detects tags with emoji prefix like console.log('emoji [Tag] ...')."""

        _write(tmp_path, "emoji.ts", "console.log('>> [Tag] message');\n")
        entries, _ = _detect(tmp_path)
        assert len(entries) == 1

    def test_tsx_files_included(self, tmp_path):
        """Both .ts and .tsx files are scanned."""

        _write(tmp_path, "comp.tsx", "console.log('[Render] component');\n")
        entries, total = _detect(tmp_path)
        assert len(entries) == 1
        assert total >= 1


class TestFixLogsLocale:
    def test_fixes_utf8_under_ascii_default_encoding(self, tmp_path, monkeypatch, capsys):
        source = tmp_path / "demo.ts"
        source.write_text(
            'const greeting = "café";\nconsole.log("[Demo] debug");\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(locale, "getpreferredencoding", lambda *_args, **_kwargs: "ascii")

        _fix_logs({str(source): [{"file": str(source), "line": 2, "tag": "Demo"}]})

        assert source.read_text(encoding="utf-8") == 'const greeting = "café";\n'
        assert "Removed 1 lines" in capsys.readouterr().out

    def test_undecodable_file_is_reported_without_rolling_back_other_files(
        self, tmp_path, monkeypatch, capsys
    ):
        bad = tmp_path / "bad.ts"
        bad.write_bytes(b"const x = \xff;\nconsole.log('[Bad] debug');\n")
        good = tmp_path / "good.ts"
        good.write_text('console.log("[Good] debug");\n', encoding="utf-8")
        monkeypatch.setattr(locale, "getpreferredencoding", lambda *_args, **_kwargs: "ascii")

        _fix_logs(
            {
                str(bad): [{"file": str(bad), "line": 2, "tag": "Bad"}],
                str(good): [{"file": str(good), "line": 1, "tag": "Good"}],
            }
        )

        captured = capsys.readouterr()
        assert good.read_text(encoding="utf-8") == ""
        assert "Failed to fix" in captured.err
        assert "1 files failed" in captured.out


class TestTagExtractRe:
    def test_extracts_tag(self):
        m = TAG_EXTRACT_RE.search("[MyTag] some text")
        assert m is not None
        assert m.group(1) == "MyTag"

    def test_extracts_first_tag(self):
        m = TAG_EXTRACT_RE.search("[First] and [Second]")
        assert m is not None
        assert m.group(1) == "First"

    def test_no_tag(self):
        m = TAG_EXTRACT_RE.search("no tags here")
        assert m is None
