"""A single-language scan on a polyglot tree must say what it left out.

``scan`` commits to one language -- the explicit ``--lang`` or the
auto-detected winner -- and scores only that language's files.  On a mixed
repository the headline then reads ``100.0/100`` for a tree whose other
languages were never opened: measured on a corpus holding go, python,
javascript, ruby and rust, ``amussis scan --lang go`` reported
``100.0/100`` over twelve files while nine sat unscanned, and nothing on the
output said so.  ``--by-language`` is the remedy, and it has to be said at the
moment the number is printed -- a note that appears only in a later report, or
only in ``status``, is a note the operator reads about a different scan.

The disclosure is scoped to ``scan`` and suppressed for the ``--by-language``
children, where every present language is scanned in turn and nothing is left
out by construction.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.helpers.by_language as by_language_mod
import amussis.app.commands.scan.cmd as cmd_mod
import amussis.app.commands.scan.language_disclosure as disclosure_mod
from amussis.app.commands.helpers.by_language import detect_present_languages


class _FakeLang:
    """A language whose file finder counts extensions, nothing more."""

    def __init__(self, name: str, extension: str, files: list[str]) -> None:
        self.name = name
        self.extension = extension
        self._files = files

    def file_finder(self, path: Path) -> list[Path]:
        return [path / f for f in self._files if f.endswith(self.extension)]


def _patch_registry(monkeypatch, available_langs, get_lang) -> None:
    """Point the shared probe at one fake registry."""
    monkeypatch.setattr(by_language_mod, "available_langs", available_langs)
    monkeypatch.setattr(by_language_mod, "get_lang", get_lang)


@pytest.fixture
def polyglot(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Five languages present under one path; ``go`` is the scanned one.

    The registry is faked rather than used so the counts below are the corpus's,
    not whichever plugins happen to be installed in the test environment.
    """
    files = {
        "go": ["svc.go", "handler.go", "main.go"],
        "python": ["app.py", "util.py", "test_app.py"],
        "javascript": ["index.js", "app.js", "router.js"],
        "ruby": ["rake.rb", "gem.rb"],
        "rust": ["lib.rs"],
    }
    langs = {
        name: _FakeLang(name, _EXTENSIONS[name], listed)
        for name, listed in files.items()
    }
    _patch_registry(monkeypatch, lambda: sorted(langs), lambda name: langs[name])
    return files


_EXTENSIONS = {
    "go": ".go",
    "python": ".py",
    "javascript": ".js",
    "ruby": ".rb",
    "rust": ".rs",
}


def test_every_present_language_but_the_scanned_one_is_counted(polyglot, tmp_path) -> None:
    rows, errors = disclosure_mod.unscanned_language_counts(tmp_path, "go")

    assert errors == {}

    assert dict(rows) == {
        "python": 3,
        "javascript": 3,
        "ruby": 2,
        "rust": 1,
    }


def test_the_counts_are_ordered_by_size_then_name(polyglot, tmp_path) -> None:
    """A stable order keeps the line diffable between two scans."""
    rows, _errors = disclosure_mod.unscanned_language_counts(tmp_path, "go")

    assert [name for name, _count in rows] == [
        "javascript",
        "python",
        "ruby",
        "rust",
    ]


def test_a_language_with_no_files_under_the_path_is_absent(polyglot, tmp_path) -> None:
    """Present means the finder reports something; an empty finder is not a
    language the scan skipped."""
    polyglot["ruby"].clear()
    rows, _errors = disclosure_mod.unscanned_language_counts(tmp_path, "go")

    assert "ruby" not in dict(rows)


def test_a_broken_plugin_does_not_take_down_the_disclosure(
    monkeypatch, tmp_path
) -> None:
    """One unloadable plugin is not a reason to lose the whole warning.

    Its failure is reported beside the rows rather than raised: a
    half-installed registry must not turn a scan into a traceback, and it
    must not read as "that language is absent" either.
    """
    good = _FakeLang("python", ".py", ["a.py"])
    _patch_registry(
        monkeypatch,
        lambda: ["boom", "good", "python"],
        lambda name: (_ for _ in ()).throw(RuntimeError("no grammar"))
        if name == "boom"
        else good if name == "python" else None,
    )

    rows, errors = disclosure_mod.unscanned_language_counts(tmp_path, "go")

    assert rows == [("python", 1)]
    assert errors == {"boom": "no grammar"}


def test_each_finder_is_probed_once_for_counts(
    monkeypatch, tmp_path
) -> None:
    """Presence and counts come from one probe, not a second tree walk.

    A finder that only fails on the second probe used to abort the whole
    scan before scanning; probing once keeps the count authoritative and
    every failure inside the finder_errors lane.
    """
    calls: list[str] = []

    class _CountingLang:
        def file_finder(self, path: Path) -> list[Path]:
            calls.append("python")
            if len(calls) > 1:
                raise RuntimeError("second probe")
            return [path / "a.py", path / "b.py"]

    lang = _CountingLang()
    _patch_registry(monkeypatch, lambda: ["python"], lambda _name: lang)

    rows, errors = disclosure_mod.unscanned_language_counts(tmp_path, "go")

    assert rows == [("python", 2)]
    assert errors == {}
    assert calls == ["python"]


def test_a_raising_finder_is_reported_not_raised(
    monkeypatch, tmp_path
) -> None:
    def broken_finder(path: Path) -> list[Path]:
        raise OSError("permission denied")

    broken = SimpleNamespace(file_finder=broken_finder)
    good = _FakeLang("python", ".py", ["a.py"])
    _patch_registry(
        monkeypatch,
        lambda: ["broken", "python"],
        lambda name: broken if name == "broken" else good,
    )

    rows, errors = disclosure_mod.unscanned_language_counts(tmp_path, "go")

    assert rows == [("python", 1)]
    assert errors == {"broken": "permission denied"}


def test_a_scanned_languages_failed_probe_is_still_disclosed(
    monkeypatch, tmp_path
) -> None:
    """Every failing finder is disclosed, even the scanned language's own.

    The scanned language is left out of the rows, but its probe failing proves
    nothing about its files; dropping that error would hide a broken finder
    behind the scan's own target.
    """
    broken_go = SimpleNamespace(
        file_finder=lambda path: (_ for _ in ()).throw(OSError("permission denied"))
    )
    good_python = _FakeLang("python", ".py", ["a.py"])
    _patch_registry(
        monkeypatch,
        lambda: ["go", "python"],
        lambda name: broken_go if name == "go" else good_python,
    )

    rows, errors = disclosure_mod.unscanned_language_counts(tmp_path, "go")

    assert rows == [("python", 1)]
    assert errors == {"go": "permission denied"}


def test_the_predicate_agrees_with_detect_present_languages(tmp_path, monkeypatch) -> None:
    """The two must never disagree about which languages are present.

    ``_unscanned_language_counts`` reuses ``detect_present_languages``'s
    predicate on purpose; a monolingual tree has to produce an empty list from
    both, and a mixed one has to name the same set.
    """
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setenv("NO_COLOR", "1")

    real_rows, errors = disclosure_mod.unscanned_language_counts(tmp_path, "python")
    present = detect_present_languages(tmp_path)

    assert errors == {}

    assert [name for name, _count in real_rows] == [
        name for name in present if name != "python"
    ]
    assert present == ["python"], present


def _args(tmp_path: Path, **overrides) -> SimpleNamespace:
    base: dict = {"path": str(tmp_path), "_by_language_child": False}
    base.update(overrides)
    return SimpleNamespace(**base)


def test_a_polyglot_scan_names_what_it_skipped(
    polyglot, tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    runtime = SimpleNamespace(lang=SimpleNamespace(name="go"))

    cmd_mod._disclose_unscanned_languages(_args(tmp_path), runtime)

    out = capsys.readouterr().out
    assert (
        "* Scanned go only: 9 files in other languages were not scanned"
        in out
    )
    assert "javascript (3)" in out
    assert "python (3)" in out
    assert "ruby (2)" in out
    assert "rust (1)" in out
    assert "amussis scan --by-language" in out
    assert "The score below covers those files alone, not the project." in out


def test_a_monolingual_scan_stays_silent(polyglot, tmp_path, capsys, monkeypatch) -> None:
    """Nothing was left out, so nothing may be claimed."""
    monkeypatch.setenv("NO_COLOR", "1")
    for name in ("go", "javascript", "ruby", "rust"):
        polyglot[name].clear()
    runtime = SimpleNamespace(lang=SimpleNamespace(name="python"))

    cmd_mod._disclose_unscanned_languages(_args(tmp_path), runtime)

    assert capsys.readouterr().out == ""


def test_the_by_language_children_are_exempt(polyglot, tmp_path, capsys, monkeypatch) -> None:
    """The sweep scans every present language in turn; each child would
    otherwise warn about the languages the siblings cover."""
    monkeypatch.setenv("NO_COLOR", "1")
    runtime = SimpleNamespace(lang=SimpleNamespace(name="go"))

    cmd_mod._disclose_unscanned_languages(
        _args(tmp_path, _by_language_child=True), runtime
    )

    assert capsys.readouterr().out == ""


def test_an_undetectable_language_stays_silent(
    polyglot, tmp_path, capsys, monkeypatch
) -> None:
    """No language means no scan happened at all; the scan refuses elsewhere,
    and a disclosure here would name a language that was never chosen."""
    monkeypatch.setenv("NO_COLOR", "1")

    cmd_mod._disclose_unscanned_languages(_args(tmp_path), SimpleNamespace(lang=None))
    cmd_mod._disclose_unscanned_languages(_args(tmp_path), SimpleNamespace(lang=SimpleNamespace(name="")))

    assert capsys.readouterr().out == ""


def test_a_single_unscanned_file_agrees_with_itself(
    monkeypatch, tmp_path, capsys
) -> None:
    """``1 file ... was not scanned``, not ``1 file ... were not scanned``.

    The count drives three agreements at once -- the noun, the collective noun
    and the verb -- and the first draft of the line got the verb wrong for the
    singular because only the first noun carried the ``'s'`` conditional.
    """
    monkeypatch.setenv("NO_COLOR", "1")
    rust = _FakeLang("rust", ".rs", ["lib.rs"])
    _patch_registry(monkeypatch, lambda: ["rust"], lambda name: rust)
    runtime = SimpleNamespace(lang=SimpleNamespace(name="go"))

    cmd_mod._disclose_unscanned_languages(_args(tmp_path), runtime)

    out = capsys.readouterr().out
    assert "* Scanned go only: 1 file in other language was not scanned -- rust (1)." in out
    assert "were not scanned" not in out
    assert "1 files" not in out


def test_the_disclosure_prints_before_the_score(polyglot, tmp_path, monkeypatch) -> None:
    """Order is the point: the caveat has to arrive before the number it
    qualifies, or the operator reads ``100.0/100`` as a verdict.

    Pinned structurally because the two prints live in different functions --
    ``cmd_scan`` calls the disclosure and then, after the merge, the score
    renderers. A regression that moves the disclosure below the score would be
    invisible to every test of the helper itself.
    """
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(cmd_mod.cmd_scan))
    lines: dict[str, int] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id not in lines
        ):
            lines[node.func.id] = node.lineno

    disclosed = lines["_disclose_unscanned_languages"]
    for renderer in ("show_diff_summary", "show_score_delta"):
        assert disclosed < lines[renderer], (
            f"the disclosure (line {disclosed}) must print before "
            f"{renderer} (line {lines[renderer]})"
        )


def test_the_by_language_sweep_marks_its_children(monkeypatch, tmp_path) -> None:
    """The exemption only holds if the sweep actually flags its children.

    ``_cmd_scan_by_language`` builds one args namespace per language and hands
    it to ``cmd_scan``; without the marker each child would print the same
    "other languages were not scanned" warning for the languages its siblings
    cover -- once per language, on a tree the sweep scanned completely.
    """
    seen: list[bool] = []

    monkeypatch.setattr(
        cmd_mod, "detect_present_languages_detailed", lambda path: (["go", "python"], {})
    )

    def fake_cmd_scan(lang_args):
        seen.append(bool(getattr(lang_args, "_by_language_child", False)))

    monkeypatch.setattr(cmd_mod, "cmd_scan", fake_cmd_scan)
    monkeypatch.setenv("NO_COLOR", "1")

    args = _args(tmp_path, by_language=True, lang=None, state=None, json=False)
    cmd_mod._cmd_scan_by_language(args)

    assert seen == [True, True], "every child must carry the marker"
    assert args._by_language_child is False, "the parent's own args must stay unmarked"
