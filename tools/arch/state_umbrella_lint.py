"""State-shim umbrella ratchet for amussis.

The root ``state*.py`` modules are compatibility facades, not growing APIs.
This tool pins what they re-export so the surface can only shrink:

* each shim's ``__all__`` is pinned exactly: adding a name fails
  ``--check``, and removing one fails until the baseline is updated in the
  same change (the pin always equals the declared surface);
* no runtime module outside the shims may start importing the frozen
  ``amussis.state`` umbrella, and a migrated pair fails until the baseline
  is updated in the same change (new pairs and lost pairs both fail);
* a name removed from the umbrella must still be exported by a canonical
  door (``state_io``, ``state_ops``, ``state_scoring`` or
  ``state_score_snapshot``) so the shrink never orphans a symbol;
* no new root ``state*.py`` module may appear.

Usage:
    python state_umbrella_lint.py --report
    python state_umbrella_lint.py --check
    python state_umbrella_lint.py --write-baseline   # review the diff!

Read-only apart from --write-baseline.  Pure `ast`, never imports amussis.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import cast

from repo_root import repo_root

REPO = repo_root(__file__)
PKG = REPO / "amussis"
BASELINE = Path(__file__).with_name("state_umbrella_baseline.json")
EXCLUDE_DIRS = {"tests", "data", "__pycache__"}

UMBRELLA = "amussis.state"
SHIM_FILES: dict[str, str] = {
    "amussis.state": "state.py",
    "amussis.state_io": "state_io.py",
    "amussis.state_ops": "state_ops.py",
    "amussis.state_scoring": "state_scoring.py",
    "amussis.state_score_snapshot": "state_score_snapshot.py",
}
CANONICAL_DOORS = (
    "amussis.state_io",
    "amussis.state_ops",
    "amussis.state_scoring",
    "amussis.state_score_snapshot",
)

# Public bindings the doors import for the engine's single state adapter, or
# use internally, without declaring them in ``__all__``.  Pinned so a new
# stealth export fails; an entry here is a published exception, not surface
# growth (see the ``state_ops`` module docstring).
STEALTH_EXCEPTIONS: dict[str, frozenset[str]] = {
    "amussis.state_ops": frozenset({"recompute_stats", "work_items_of"}),
}


def iter_source_files(root: Path = PKG) -> list[Path]:
    if not root.is_dir():
        raise SystemExit(f"state_umbrella_lint: package root {root} is missing")
    out = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        out.append(path)
    if not out:
        raise SystemExit(
            f"state_umbrella_lint: no Python files under {root}; refusing an empty scan"
        )
    return sorted(out)


def module_name(path: Path) -> str:
    parts = list(path.relative_to(REPO).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _parse_file(path: Path) -> ast.Module | None:
    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        return ast.parse(src, filename=str(path))
    except SyntaxError:
        return None


def _absolute_base(node: ast.ImportFrom, me: str, is_package: bool) -> str:
    if not node.level:
        return node.module or ""
    parts = me.split(".")
    pkg_parts = parts if is_package else parts[:-1]
    keep = len(pkg_parts) - (node.level - 1)
    if keep <= 0:
        return node.module or ""
    base = ".".join(pkg_parts[:keep])
    return f"{base}.{node.module}" if node.module else base


def _all_assignment_names(node: ast.stmt) -> list[str] | None:
    if not (
        isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        )
    ):
        return None
    return [
        elt.value
        for elt in cast(ast.List | ast.Tuple, node.value).elts
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
    ]


def _bound_import_names(node: ast.ImportFrom) -> list[str]:
    # The bound name (asname when present, else the imported name) is the
    # surface: a public name bound under a private alias is implementation
    # detail, while a private name bound under a public alias is flagged
    # unless declared in __all__.
    return [
        alias.asname or alias.name for alias in node.names if alias.name != "*"
    ]


def parse_shim(path: Path) -> tuple[list[str], list[str]]:
    """(``__all__`` names, public names bound from other amussis modules)."""
    tree = _parse_file(path)
    if tree is None:
        raise SystemExit(f"state_umbrella_lint: cannot parse {path}")
    declared: list[str] = []
    imported: list[str] = []
    for node in tree.body:
        all_names = _all_assignment_names(node)
        if all_names is not None:
            declared = all_names
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "amussis."
        ):
            imported.extend(_bound_import_names(node))
    return declared, imported


def collect_surface(root: Path = PKG) -> dict[str, list[str]]:
    """Per-shim re-export surface: the ``__all__`` of each root state module."""
    surface: dict[str, list[str]] = {}
    for module, filename in SHIM_FILES.items():
        path = root / filename
        if path.is_file():
            declared, _ = parse_shim(path)
            surface[module] = sorted(declared)
    return surface


def shim_consistency_failures(root: Path = PKG) -> list[str]:
    """Public bound names a shim imports but does not declare are stealth exports.

    The bound name is ``alias.asname or alias.name``: a public import bound
    under a private alias is implementation detail, while a private import
    bound under a public alias is surface and must be declared in ``__all__``.
    """
    failures: list[str] = []
    for module, filename in SHIM_FILES.items():
        path = root / filename
        if not path.is_file():
            continue
        declared, imported = parse_shim(path)
        allowed = STEALTH_EXCEPTIONS.get(module, frozenset())
        for name in sorted(set(imported) - set(declared)):
            if name.startswith("_") or name in allowed:
                continue
            failures.append(f"{module} imports {name} without declaring it in __all__")
    return failures


def _is_umbrella_string(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value == UMBRELLA
    )


def _is_dynamic_import(func: ast.expr) -> bool:
    return (isinstance(func, ast.Name) and func.id == "__import__") or (
        isinstance(func, ast.Attribute) and func.attr == "import_module"
    )


def _record_import_from(
    node: ast.ImportFrom,
    me: str,
    is_package: bool,
    pairs: set[str],
    aliases: dict[str, str],
) -> None:
    base = _absolute_base(node, me, is_package)
    if base == UMBRELLA:
        for alias in node.names:
            pairs.add(f"{me} -> {UMBRELLA}.{alias.name}")
    elif base == "amussis":
        for alias in node.names:
            if alias.name == "state":
                aliases[alias.asname or alias.name] = UMBRELLA


def _record_import(node: ast.Import, aliases: dict[str, str]) -> None:
    for alias in node.names:
        if alias.name == UMBRELLA:
            aliases[alias.asname or "amussis"] = UMBRELLA


def _record_dynamic_import(node: ast.Call, me: str, pairs: set[str]) -> None:
    if not node.args:
        return
    if _is_dynamic_import(node.func) and _is_umbrella_string(node.args[0]):
        pairs.add(f"{me} -> {UMBRELLA}.*")


def _import_pairs_and_aliases(
    tree: ast.Module, me: str, is_package: bool
) -> tuple[set[str], dict[str, str]]:
    pairs: set[str] = set()
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            _record_import_from(node, me, is_package, pairs, aliases)
        elif isinstance(node, ast.Import):
            _record_import(node, aliases)
        elif isinstance(node, ast.Call):
            _record_dynamic_import(node, me, pairs)
    return pairs, aliases


def _record_attribute(
    node: ast.Attribute,
    me: str,
    aliases: dict[str, str],
    pairs: set[str],
    attribute_roots: set[int],
) -> None:
    value = node.value
    if isinstance(value, ast.Name):
        attribute_roots.add(id(value))
        if value.id in aliases:
            pairs.add(f"{me} -> {UMBRELLA}.{node.attr}")
        return
    if not isinstance(value, ast.Attribute):
        return
    inner = value.value
    if (
        isinstance(inner, ast.Name)
        and inner.id == "amussis"
        and value.attr == "state"
        and aliases.get("amussis") == UMBRELLA
    ):
        attribute_roots.add(id(inner))
        pairs.add(f"{me} -> {UMBRELLA}.{node.attr}")


def _attribute_pairs(
    tree: ast.Module, me: str, aliases: dict[str, str]
) -> tuple[set[int], set[str]]:
    attribute_roots: set[int] = set()
    pairs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            _record_attribute(node, me, aliases, pairs, attribute_roots)
    return attribute_roots, pairs


def _bare_alias_pairs(
    tree: ast.Module,
    me: str,
    aliases: dict[str, str],
    attribute_roots: set[int],
) -> set[str]:
    pairs: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in aliases
            and id(node) not in attribute_roots
        ):
            pairs.add(f"{me} -> {UMBRELLA}.*")
    return pairs


def _umbrella_pairs(tree: ast.Module, me: str, is_package: bool) -> set[str]:
    pairs, aliases = _import_pairs_and_aliases(tree, me, is_package)
    attribute_roots, attribute_pairs = _attribute_pairs(tree, me, aliases)
    pairs |= attribute_pairs
    pairs |= _bare_alias_pairs(tree, me, aliases, attribute_roots)
    return pairs


def collect_pairs() -> set[str]:
    """Runtime ``importer -> amussis.state.<name>`` pairs (shims excluded)."""
    pairs: set[str] = set()
    for path in iter_source_files():
        me = module_name(path)
        if me in SHIM_FILES:
            continue
        tree = _parse_file(path)
        if tree is None:
            continue
        pairs |= _umbrella_pairs(tree, me, path.name == "__init__.py")
    return pairs


def load_baseline() -> dict[str, object]:
    if not BASELINE.exists():
        return {}
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def _surface_failures(
    surface: dict[str, list[str]],
    pinned_surface: dict[str, list[str]],
) -> list[str]:
    failures: list[str] = []
    for module in sorted(set(surface) | set(pinned_surface)):
        now = set(surface.get(module, []))
        pinned = set(pinned_surface.get(module, []))
        added = sorted(now - pinned)
        if added:
            failures.append(f"{module} gained exports: {added}")
        removed = sorted(pinned - now)
        if removed:
            failures.append(
                f"{module} lost exports without a pin update: {removed} "
                "(update state_umbrella_baseline.json in the same change)"
            )
    return failures


def _pair_failures(pairs: set[str], pinned_pairs: set[str]) -> list[str]:
    failures: list[str] = []
    new_pairs = sorted(pairs - pinned_pairs)
    if new_pairs:
        failures.append(
            "new imports of the frozen umbrella (migrate to a canonical door): "
            + ", ".join(new_pairs)
        )
    lost_pairs = sorted(pinned_pairs - pairs)
    if lost_pairs:
        failures.append(
            "umbrella pairs vanished without a pin update: "
            + ", ".join(lost_pairs)
            + " (update state_umbrella_baseline.json in the same change)"
        )
    return failures


def _orphaned_umbrella_failures(
    surface: dict[str, list[str]],
    pinned_surface: dict[str, list[str]],
) -> list[str]:
    door_names: set[str] = set()
    for door in CANONICAL_DOORS:
        door_names |= set(surface.get(door, []))
    umbrella_now = set(surface.get(UMBRELLA, []))
    failures: list[str] = []
    for name in sorted(set(pinned_surface.get(UMBRELLA, [])) - umbrella_now):
        if name not in door_names:
            failures.append(
                f"{name} left the umbrella without a canonical-door home"
            )
    return failures


def _root_state_failures(root: Path) -> list[str]:
    present = {
        path.name for path in root.glob("state*.py") if path.is_file()
    }
    expected = {Path(name).name for name in SHIM_FILES.values()}
    if present != expected:
        return [
            f"root state modules changed: present={sorted(present)} "
            f"expected={sorted(expected)}"
        ]
    return []


def verdict(
    surface: dict[str, list[str]],
    pairs: set[str],
    baseline: dict[str, object],
    root: Path = PKG,
) -> list[str]:
    """Sorted failure lines; empty means the ratchet holds."""
    pinned_surface = cast(
        dict[str, list[str]], baseline.get("surface") or {}
    )
    pinned_pairs = set(cast(list[str], baseline.get("pairs") or []))
    failures = _surface_failures(surface, pinned_surface)
    failures.extend(_pair_failures(pairs, pinned_pairs))
    failures.extend(shim_consistency_failures(root))
    failures.extend(_orphaned_umbrella_failures(surface, pinned_surface))
    failures.extend(_root_state_failures(root))
    return failures


def _write_baseline(surface: dict[str, list[str]], pairs: set[str]) -> int:
    data = {"surface": surface, "pairs": sorted(pairs)}
    BASELINE.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {BASELINE}")
    for module, names in sorted(surface.items()):
        print(f"  {module}: {len(names)} exports")
    print(f"  umbrella pairs: {len(pairs)}")
    return 0


def _print_report(surface: dict[str, list[str]], pairs: set[str]) -> int:
    for module, names in sorted(surface.items()):
        print(f"[{module}] {len(names)} exports: {', '.join(names)}")
    print(f"umbrella pairs ({len(pairs)}):")
    for pair in sorted(pairs):
        print(f"  {pair}")
    return 0


def _run_check(surface: dict[str, list[str]], pairs: set[str]) -> int:
    failures = verdict(surface, pairs, load_baseline())
    if failures:
        print("state umbrella ratchet FAILED:")
        for failure in failures:
            print(f"  {failure}")
        return 1
    print(
        f"state umbrella ratchet ok: {len(surface.get(UMBRELLA, []))} umbrella "
        f"exports, {len(pairs)} umbrella pairs"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    args = ap.parse_args(argv)

    surface = collect_surface()
    pairs = collect_pairs()

    if args.write_baseline:
        return _write_baseline(surface, pairs)
    if args.report or not args.check:
        return _print_report(surface, pairs)
    return _run_check(surface, pairs)


if __name__ == "__main__":
    raise SystemExit(main())
