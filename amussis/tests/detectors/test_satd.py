"""Tests for amussis.engine.detectors.satd — SATD marker detection."""

from __future__ import annotations

from pathlib import Path

from amussis.engine.detectors.satd import detect_satd


def _finder(files):
    return lambda _p: [str(f) for f in files]


class TestDetectSatd:
    def test_counts_markers_per_file(self, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("# TODO: fix this\n# FIXME later\nx = 1  # HACK\n")

        entries, examined = detect_satd(tmp_path, _finder([f]))

        assert examined == 1
        assert len(entries) == 1
        assert entries[0]["file"] == str(f)
        assert entries[0]["markers"] == {"TODO": 1, "FIXME": 1, "HACK": 1}
        assert entries[0]["count"] == 3
        assert entries[0]["line"] == 1

    def test_one_finding_per_file_with_multiple_markers(self, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("# TODO one\n# TODO two\n// FIXME three\n")

        entries, _ = detect_satd(tmp_path, _finder([f]))

        assert len(entries) == 1
        assert entries[0]["markers"] == {"TODO": 2, "FIXME": 1}
        assert entries[0]["count"] == 3

    def test_marker_at_line_start_without_introducer(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("TODO: write the docs\nplain text\n")

        entries, _ = detect_satd(tmp_path, _finder([f]))

        assert len(entries) == 1
        assert entries[0]["markers"] == {"TODO": 1}
        assert entries[0]["line"] == 1

    def test_bare_marker_in_string_literal_not_counted(self, tmp_path):
        """A code line with no comment introducer is not a comment context."""
        f = tmp_path / "a.py"
        f.write_text('label = "TODO"\nvalue = 1\n')

        entries, examined = detect_satd(tmp_path, _finder([f]))

        assert entries == []
        assert examined == 1

    def test_string_literal_with_comment_introducer_counted(self, tmp_path):
        """Pinned accepted cost of text-level matching: '#' opens a context."""
        f = tmp_path / "a.py"
        f.write_text('print("# TODO")\n')

        entries, _ = detect_satd(tmp_path, _finder([f]))

        assert len(entries) == 1
        assert entries[0]["markers"] == {"TODO": 1}

    def test_lowercase_and_embedded_words_not_counted(self, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("# todos are listed\n# TODOs galore\ntodo = 1\n")

        entries, _ = detect_satd(tmp_path, _finder([f]))

        assert entries == []

    def test_comment_introducer_variants(self, tmp_path):
        f = tmp_path / "a.c"
        f.write_text("// TODO a\n/* FIXME b */\n * HACK c\n-- XXX d\n; TODO e\n")

        entries, _ = detect_satd(tmp_path, _finder([f]))

        assert len(entries) == 1
        assert entries[0]["markers"] == {
            "TODO": 2,
            "FIXME": 1,
            "HACK": 1,
            "XXX": 1,
        }
        assert entries[0]["count"] == 5

    def test_first_marker_line(self, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("x = 1\ny = 2\n# FIXME here\n# TODO later\n")

        entries, _ = detect_satd(tmp_path, _finder([f]))

        assert entries[0]["line"] == 3

    def test_binary_file_skipped(self, tmp_path):
        f = tmp_path / "blob.bin"
        f.write_bytes(b"# TODO\x00binary payload\n")

        entries, examined = detect_satd(tmp_path, _finder([f]))

        assert entries == []
        assert examined == 1

    def test_nonexistent_file_skipped(self, tmp_path):
        entries, examined = detect_satd(
            tmp_path, _finder([tmp_path / "ghost.py"])
        )

        assert entries == []
        assert examined == 1

    def test_empty_file_list(self, tmp_path):
        entries, examined = detect_satd(tmp_path, _finder([]))

        assert entries == []
        assert examined == 0

    def test_scope_respect_and_max_files(self, tmp_path):
        a = tmp_path / "a.py"
        b = tmp_path / "b.py"
        c = tmp_path / "c.py"
        a.write_text("# TODO a\n")
        b.write_text("# TODO b\n")
        c.write_text("# TODO c\n")

        # Finder order is deliberately reversed; the cap takes sorted order.
        entries, examined = detect_satd(
            tmp_path, _finder([c, b, a]), max_files=2
        )

        assert examined == 2
        assert [e["file"] for e in entries] == [str(a), str(b)]

    def test_deterministic_order(self, tmp_path):
        b = tmp_path / "b.py"
        a = tmp_path / "a.py"
        b.write_text("# TODO b\n")
        a.write_text("# TODO a\n")

        entries, _ = detect_satd(tmp_path, _finder([b, a]))

        assert [e["file"] for e in entries] == [str(a), str(b)]

    def test_relative_paths_resolve_against_scan_root(self, tmp_path):
        scan_root = tmp_path / "workspace"
        target = scan_root / "src" / "mod.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# TODO in module\n")

        entries, examined = detect_satd(
            scan_root, lambda _p: ["src/mod.py"]
        )

        assert examined == 1
        assert entries[0]["file"] == "src/mod.py"

    def test_custom_markers(self, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("# BUG here\n# TODO not counted\n")

        entries, _ = detect_satd(tmp_path, _finder([f]), markers=("BUG",))

        assert entries[0]["markers"] == {"BUG": 1}

    def test_huge_file_read_is_bounded(self, tmp_path):
        f = tmp_path / "big.py"
        filler = "# filler\n" * 200_000
        f.write_text(filler + "# TODO tail\n")

        entries, _ = detect_satd(tmp_path, _finder([f]))

        # The marker past the bounded prefix is not seen, and the scan
        # returns promptly instead of reading the whole file.
        assert entries == []

    def test_entry_structure(self, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("# XXX broken\n")

        entries, _ = detect_satd(tmp_path, _finder([f]))
        entry = entries[0]

        assert set(entry) == {"file", "markers", "count", "line"}
        assert isinstance(entry["count"], int)
        assert isinstance(entry["line"], int)
        assert entry["count"] == sum(entry["markers"].values())


def test_detector_module_imports_no_languages():
    """L1 purity: the detector must never import language knowledge."""
    from amussis.engine.detectors import satd as satd_mod

    source = Path(satd_mod.__file__).read_text(encoding="utf-8")
    assert "amussis.languages" not in source
