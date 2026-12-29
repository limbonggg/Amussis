"""Responsibility cohesion detector for dumping-ground modules."""

from __future__ import annotations

import ast
from pathlib import Path

from amussis.base.discovery.source import find_py_files
from amussis.base.discovery.paths import get_project_root
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    parse_python_ast,
    walk_nodes,
)


def _extract_top_level_functions(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        node
        for node in tree.body
        if isinstance(node, FUNCTION_NODES)
    ]


def _record_import_aliases(node: ast.Import, alias_roots: dict[str, str]) -> None:
    for alias in node.names:
        root = alias.name.split(".")[0]
        alias_roots[alias.asname or root] = root


def _record_import_from_aliases(
    node: ast.ImportFrom, alias_roots: dict[str, str]
) -> None:
    module = (node.module or "").split(".")[0]
    for alias in node.names:
        local = alias.asname or alias.name
        alias_roots[local] = module or alias.name.split(".")[0]


def _collect_import_alias_roots(tree: ast.Module) -> dict[str, str]:
    alias_roots: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            _record_import_aliases(node, alias_roots)
        elif isinstance(node, ast.ImportFrom):
            _record_import_from_aliases(node, alias_roots)
    return alias_roots


def _function_calls(fn: ast.FunctionDef | ast.AsyncFunctionDef, function_names: set[str]) -> set[str]:
    calls: set[str] = set()
    for node in walk_nodes(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in function_names and node.func.id != fn.name:
                calls.add(node.func.id)
    return calls


def _function_import_roots(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, alias_roots: dict[str, str]
) -> set[str]:
    roots: set[str] = set()
    for node in walk_nodes(fn):
        if isinstance(node, ast.Name):
            root = alias_roots.get(node.id)
            if root:
                roots.add(root)
    return roots


def _component_from_seed(
    seed: str, adjacency: dict[str, set[str]], unvisited: set[str]
) -> list[str]:
    stack = [seed]
    comp: list[str] = []
    unvisited.remove(seed)
    while stack:
        name = stack.pop()
        comp.append(name)
        for neighbor in adjacency.get(name, set()):
            if neighbor not in unvisited:
                continue
            unvisited.remove(neighbor)
            stack.append(neighbor)
    return sorted(comp)


def _connected_components(function_names: list[str], adjacency: dict[str, set[str]]) -> list[list[str]]:
    unvisited = set(function_names)
    comps: list[list[str]] = []
    while unvisited:
        seed = next(iter(unvisited))
        comps.append(_component_from_seed(seed, adjacency, unvisited))
    comps.sort(key=lambda c: (-len(c), c[0]))
    return comps


def _name_family(name: str) -> str:
    return name.split("_", 1)[0] if "_" in name else name


def _function_graph(
    functions: list[ast.FunctionDef | ast.AsyncFunctionDef],
    alias_roots: dict[str, str],
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, set[str]]]:
    function_names = [fn.name for fn in functions]
    function_name_set = set(function_names)
    adjacency: dict[str, set[str]] = {name: set() for name in function_names}
    import_clusters: dict[str, set[str]] = {}
    families: dict[str, set[str]] = {}
    for fn in functions:
        for callee in _function_calls(fn, function_name_set):
            adjacency[fn.name].add(callee)
            adjacency[callee].add(fn.name)
        import_clusters[fn.name] = _function_import_roots(fn, alias_roots)
        families.setdefault(_name_family(fn.name), set()).add(fn.name)
    return adjacency, import_clusters, families


def _has_disconnected_clusters(
    *, component_count: int, largest: int, function_count: int
) -> bool:
    return component_count >= 3 and largest <= int(function_count * 0.50)


def _significant_component_count(comp_sizes: list[int], function_count: int) -> int:
    min_component_size = max(2, function_count // 10)
    return sum(1 for size in comp_sizes if size >= min_component_size)


def _qualifies_for_cohesion(
    *,
    comp_sizes: list[int],
    largest: int,
    component_count: int,
    function_count: int,
    family_count: int,
    import_cluster_count: int,
) -> bool:
    if _has_disconnected_clusters(
        component_count=component_count,
        largest=largest,
        function_count=function_count,
    ):
        return True
    significant_components = _significant_component_count(comp_sizes, function_count)
    return significant_components >= 3 and (
        family_count >= 5 or import_cluster_count >= 4
    )


def _cohesion_entry(
    filepath: str,
    functions: list[ast.FunctionDef | ast.AsyncFunctionDef],
    *,
    loc: int,
    tree: ast.Module,
) -> dict | None:
    alias_roots = _collect_import_alias_roots(tree)
    adjacency, import_clusters, families = _function_graph(functions, alias_roots)
    function_names = [fn.name for fn in functions]
    components = _connected_components(function_names, adjacency)
    comp_sizes = [len(comp) for comp in components]
    largest = max(comp_sizes) if comp_sizes else 0
    family_count = len(families)
    import_cluster_count = len(
        {tuple(sorted(roots)) for roots in import_clusters.values() if roots}
    )
    if not _qualifies_for_cohesion(
        comp_sizes=comp_sizes,
        largest=largest,
        component_count=len(components),
        function_count=len(functions),
        family_count=family_count,
        import_cluster_count=import_cluster_count,
    ):
        return None
    return {
        "file": filepath,
        "loc": loc,
        "function_count": len(functions),
        "component_count": len(components),
        "component_sizes": comp_sizes,
        "family_count": family_count,
        "import_cluster_count": import_cluster_count,
        "families": sorted(families.keys())[:8],
    }


def _analyze_cohesion_file(
    filepath: str,
    *,
    min_loc: int,
    min_functions: int,
) -> dict | None:
    full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
    source = read_python_source(str(full))
    if source is None:
        return None
    try:
        tree = parse_python_ast(source, filename=str(full))
    except SyntaxError:
        return None
    loc = len(source.splitlines())
    if loc < min_loc:
        return None
    functions = _extract_top_level_functions(tree)
    if len(functions) < min_functions:
        return None
    return _cohesion_entry(filepath, functions, loc=loc, tree=tree)


def detect_responsibility_cohesion(
    path: Path,
    *,
    min_loc: int = 300,
    min_functions: int = 10,
) -> tuple[list[dict], int]:
    """Detect large modules that split into disconnected responsibility clusters.

    Returns ``(entries, total_files_checked)`` — the denominator is every file
    the detector evaluated, not only the threshold-eligible subset, matching
    the detector-count contract the scoring potentials assume.
    """
    entries: list[dict] = []
    files = find_py_files(path)
    for filepath in files:
        entry = _analyze_cohesion_file(
            filepath, min_loc=min_loc, min_functions=min_functions
        )
        if entry is not None:
            entries.append(entry)
    entries.sort(
        key=lambda item: (
            -item["component_count"],
            -item["family_count"],
            -item["function_count"],
            item["file"],
        )
    )
    return entries, len(files)


__all__ = ["detect_responsibility_cohesion"]
