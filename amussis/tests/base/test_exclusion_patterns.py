"""Exclusion-pattern grammar: which paths a configured pattern actually hides.

``matches_exclusion`` is the single choke point for every exclusion in the
product -- file discovery, each detector's own skip list, queue pruning after
``amussis exclude``, and stale-issue cleanup. It had no tests, and its
grammar was undefined, which is how ``vendor/`` came to mean something
different from ``vendor`` and ``./vendor`` came to mean nothing at all while
``amussis exclude`` printed success for all three.

The grammar these tests pin:

- a pattern **with** a ``/`` is root-relative: ``src/vendor`` matches that
  directory and everything beneath it, and nothing else;
- a pattern **without** one is a directory-or-file *name*, matching at any
  depth: ``vendor`` matches ``src/vendor/lib.py``;
- ``/``, ``./``, and a trailing ``/`` are all normalised away first, so the
  three spellings of a directory are one pattern;
- ``*`` globs per component, and per whole path when the pattern has a
  separator (``Wan2GP/**``);
- nothing matches as a bare substring: ``vendored`` is not ``vendor``.
"""

from __future__ import annotations

import pytest

from amussis.base.discovery.file_paths import matches_exclusion


@pytest.mark.parametrize(
    ("rel_path", "pattern"),
    [
        # Trailing slash names the directory, not the top-level one only.
        ("src/vendor/lib.py", "vendor/"),
        ("src/build/out.js", "build/"),
        # A leading "./" is not a different directory.
        ("src/vendor/lib.py", "./vendor"),
        ("vendor/lib.py", "./vendor/"),
        ("src/vendor/lib.py", "./vendor/"),
        # Discovery hands back paths that may already carry "./".
        ("./src/vendor/lib.py", "vendor/"),
        ("./vendor/lib.py", "vendor"),
    ],
)
def test_spellings_of_one_directory_are_equivalent(rel_path: str, pattern: str) -> None:
    assert matches_exclusion(rel_path, pattern) is True


@pytest.mark.parametrize(
    ("rel_path", "pattern"),
    [
        ("src/vendor/lib.py", "vendor"),
        ("vendor/lib.py", "vendor"),
        ("vendor", "vendor"),
        ("vendor", "vendor/"),
        ("a/b/__pycache__/c.pyc", "__pycache__"),
        ("src/vendor/lib.py", "src/vendor/"),
        ("vendor/lib.py", "vendor/lib.py"),
    ],
)
def test_name_patterns_match_at_any_depth(rel_path: str, pattern: str) -> None:
    assert matches_exclusion(rel_path, pattern) is True


@pytest.mark.parametrize(
    ("rel_path", "pattern"),
    [
        # A pattern containing "/" is root-relative, not name-anywhere.
        ("src/vendor/lib.py", "vendor/lib.py"),
        ("lib/src/vendor/x.py", "src/vendor"),
        # A name pattern matches a whole component, never a substring.
        ("src/vendored/x.py", "vendor"),
        ("src/vendorx", "vendor/"),
    ],
)
def test_non_matches(rel_path: str, pattern: str) -> None:
    assert matches_exclusion(rel_path, pattern) is False


@pytest.mark.parametrize(
    ("rel_path", "pattern"),
    [
        ("Wan2GP/models/rf.py", "Wan2GP/**"),
        ("vendor/lib.py", "vendor/*"),
        ("a/b/__pycache__/c.pyc", "__pycache__"),
        ("build/out/x.js", "build/*"),
    ],
)
def test_globs_still_work(rel_path: str, pattern: str) -> None:
    assert matches_exclusion(rel_path, pattern) is True


@pytest.mark.parametrize("pattern", ["", "/", "./", ".//"])
def test_empty_pattern_matches_nothing(pattern: str) -> None:
    """A blank exclusion must hide nothing rather than everything.

    An empty string is a plausible result of a user typing ``exclude ""`` or
    of a config edit; matching everything would silently blind the whole scan.
    """
    assert matches_exclusion("src/app.py", pattern) is False

@pytest.mark.parametrize(
    ("rel_path", "pattern"),
    [
        ("vendor/lib.py", "/vendor"),
        ("src/vendor/lib.py", "/vendor"),
        ("src/vendor/lib.py", "/src/vendor"),
        ("src/vendor/lib.py", "/src/vendor/"),
        ("vendor/lib.py", "//vendor"),
    ],
)
def test_leading_slash_is_equivalent_to_the_bare_pattern(
    rel_path: str, pattern: str
) -> None:
    """``/vendor`` is exactly ``vendor``; ``/src/vendor`` is ``src/vendor``.

    A leading ``/`` used to survive normalisation, so the pattern could never
    match a project-relative path — while ``collect_exclude_dirs`` forwarded
    it to bandit/jscpd as a filesystem-absolute path. The pattern hid files
    from the external tools and from nothing else. It is not a root-anchor
    marker: stripping it leaves the same name-or-path pattern as without it.
    """
    assert matches_exclusion(rel_path, pattern) is True

def test_leading_slash_pattern_still_root_relative_when_multicomponent() -> None:
    """Stripping the ``/`` must not turn a path pattern into a name pattern."""
    assert matches_exclusion("lib/src/vendor/x.py", "/src/vendor") is False

def test_absolute_pattern_inside_project_root_is_reanchored(
    tmp_path, monkeypatch
) -> None:
    """An absolute path under the project root becomes project-relative.

    ``amussis exclude`` accepts a shell-completed absolute path; it named
    the right directory for the external tools and nothing at all internally.
    """
    monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)

    assert matches_exclusion("vendor/lib.py", str(tmp_path / "vendor")) is True
