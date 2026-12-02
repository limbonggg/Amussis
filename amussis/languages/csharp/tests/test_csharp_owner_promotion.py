"""Tests for C# owner-boundary coverage promotion."""

from __future__ import annotations

from pathlib import Path

from amussis.languages.csharp.test_coverage import promote_owner_covered_files

_OWNER = (
    "namespace App.Services;\n\n"
    "public class Deps\n{\n"
    "    public int Run() => DepsHelper.Do(\"1\");\n"
    "}\n"
)

_HELPER = (
    "namespace App.Services;\n\n"
    "public static class DepsHelper\n{\n"
    "    public static int Do(string s) => int.Parse(s);\n"
    "}\n"
)

_PARTIAL = (
    "namespace App.Services;\n\n"
    "public partial class Deps\n{\n"
    "    private int Parse(string s) => int.Parse(s);\n"
    "}\n"
)

_UNRELATED = (
    "namespace App.Services;\n\n"
    "public class Unrelated\n{\n"
    "    public int Noop() => 9;\n"
    "}\n"
)

_OTHER_NAMESPACE = (
    "namespace App.Other;\n\n"
    "public class Deps_External\n{\n"
    "    public int Noop() => 9;\n"
    "}\n"
)

_FORMATTER = (
    "namespace App.Services;\n\n"
    "public static class Deps_Formatter\n{\n"
    "    public static string Format(int value) => value.ToString();\n"
    "}\n"
)

_HELPER_CACHE = (
    "namespace App.Services;\n\n"
    "public static class DepsHelperCache\n{\n"
    "    public static int Get(string key) => 0;\n"
    "}\n"
)


def _write(root: Path, relative_path: str, content: str) -> str:
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return str(path)


def test_sibling_helper_of_directly_tested_owner_promotes(tmp_path) -> None:
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    helper = _write(tmp_path, "src/DepsHelper.cs", _HELPER)

    promoted = promote_owner_covered_files({owner}, {helper}, {owner, helper})

    assert promoted == {helper}


def test_owner_part_partial_sibling_promotes(tmp_path) -> None:
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    part = _write(tmp_path, "src/Deps_Parsing.cs", _PARTIAL)

    promoted = promote_owner_covered_files({owner}, {part}, {owner, part})

    assert promoted == {part}


def test_dot_form_partial_sibling_promotes(tmp_path) -> None:
    """Idiomatic partial spelling ``Deps.Parsing.cs`` promotes like ``Deps_Parsing.cs``."""
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    part = _write(tmp_path, "src/Deps.Parsing.cs", _PARTIAL)

    promoted = promote_owner_covered_files({owner}, {part}, {owner, part})

    assert promoted == {part}


def test_sibling_outside_transitive_set_never_promotes(tmp_path) -> None:
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    helper = _write(tmp_path, "src/DepsHelper.cs", _HELPER)

    promoted = promote_owner_covered_files({owner}, set(), {owner, helper})

    assert promoted == set()


def test_unrelated_sibling_stays_gap(tmp_path) -> None:
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    unrelated = _write(tmp_path, "src/Unrelated.cs", _UNRELATED)

    promoted = promote_owner_covered_files({owner}, {unrelated}, {owner, unrelated})

    assert promoted == set()


def test_same_prefix_but_other_namespace_stays_gap(tmp_path) -> None:
    """A true stem match in another namespace stays a gap: the namespace gate excludes it."""
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    external = _write(tmp_path, "src/Deps_External.cs", _OTHER_NAMESPACE)

    promoted = promote_owner_covered_files({owner}, {external}, {owner, external})

    assert promoted == set()


def test_helper_without_declared_type_stays_gap(tmp_path) -> None:
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    helper = _write(tmp_path, "src/DepsHelper.cs", "namespace App.Services;\n// no type here\n")

    promoted = promote_owner_covered_files({owner}, {helper}, {owner, helper})

    assert promoted == set()


def test_unreferenced_stem_matching_sibling_stays_gap(tmp_path) -> None:
    """A same-namespace stem-matching sibling the owner never references stays a gap."""
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    formatter = _write(tmp_path, "src/Deps_Formatter.cs", _FORMATTER)

    promoted = promote_owner_covered_files({owner}, {formatter}, {owner, formatter})

    assert promoted == set()


def test_owner_mention_of_prefix_stem_does_not_promote_sibling(tmp_path) -> None:
    """An owner mention of ``DepsHelper`` is not a reference to the longer stem ``DepsHelperCache``."""
    owner = _write(tmp_path, "src/Deps.cs", _OWNER)
    cache = _write(tmp_path, "src/DepsHelperCache.cs", _HELPER_CACHE)

    promoted = promote_owner_covered_files({owner}, {cache}, {owner, cache})

    assert promoted == set()
