"""Codebase treemap visualization with HTML output and LLM-readable tree text."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from amussis.app.output.visualize_data import (
    _build_dep_graph_for_path,
    _build_tree,
    _collect_file_data,
    _issues_by_file,
    _scan_target_parts,
)
from amussis.app.output.tree_text import format_tree_lines
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.enums import Status
from amussis.base.exception_sets import UsageError
from amussis.base.output.contract import OutputResult
from amussis.base.output.write_result import write_text_result
from amussis.base.rounding import display_score
from amussis.state_scoring import measured_score_snapshot

__all__ = [
    "TreeTextOptions",
    "generate_tree_text",
    "generate_visualization",
]


def _write_visualization_output(output: Path, html: str) -> OutputResult:
    """Write visualization HTML to disk using the shared output-result contract."""
    return write_text_result(
        output,
        html,
        error_kind="visualization_write_error",
        write_fn=safe_write_text,
    )


def generate_visualization(
    path: Path, state: dict | None = None, output: Path | None = None, lang=None
) -> tuple[str, OutputResult]:
    """Generate an HTML treemap visualization and explicit output result."""
    try:
        files = _collect_file_data(path, lang)
        dep_graph = _build_dep_graph_for_path(path, lang)
        issues_by_file = _issues_by_file(state)
        tree = _build_tree(files, dep_graph, issues_by_file, path)
        tree_json = json.dumps(tree).replace("</", r"<\/")

        total_files = len(files)
        total_loc = sum(f["loc"] for f in files)
        total_issues = sum(len(v) for v in issues_by_file.values())
        open_issues = sum(
            1 for fs in issues_by_file.values() for f in fs if f.get("status") == Status.OPEN
        )
        if state:
            scores = measured_score_snapshot(state)
            overall_score = scores.overall
            objective_score = scores.objective
            strict_score = scores.strict
        else:
            overall_score = objective_score = strict_score = None

        def _fmt_viz_score(value):
            if isinstance(value, int | float) and not isinstance(value, bool):
                return f"{display_score(float(value)):.1f}"
            return "N/A"

        replacements = {
            "__TREE_DATA__": tree_json,
            "__TOTAL_FILES__": str(total_files),
            "__TOTAL_LOC__": f"{total_loc:,}",
            "__TOTAL_ISSUES__": str(total_issues),
            "__OPEN_ISSUES__": str(open_issues),
            "__OVERALL_SCORE__": _fmt_viz_score(overall_score),
            "__OBJECTIVE_SCORE__": _fmt_viz_score(objective_score),
            "__STRICT_SCORE__": _fmt_viz_score(strict_score),
        }
        html = _get_html_template()
        for placeholder, value in replacements.items():
            html = html.replace(placeholder, value)
    except OSError as exc:
        return "", OutputResult(
            ok=False,
            status="error",
            message=str(exc),
            error_kind="visualization_generation_error",
        )

    if output:
        write_result = _write_visualization_output(output, html)
        return html, write_result

    return html, OutputResult(
        ok=True,
        status="not_requested",
        message="visualization generated in memory only",
    )


@dataclass
class TreeTextOptions:
    """Text tree rendering options."""
    max_depth: int = 2
    focus: str | None = None
    min_loc: int = 0
    sort_by: str = "loc"
    detail: bool = False


def _tree_node_parts(parts: list[str]) -> list[str]:
    """Drop the virtual ``src`` root the tree builder strips from every key."""
    return parts[1:] if parts[:1] == ["src"] else parts


def _focus_candidates(
    focus_parts: list[str], scan_prefix: list[str]
) -> list[list[str]]:
    """Candidate node paths: scan-target-relative first, project-relative after.

    The tree is rendered relative to the scan target (its root is the scan
    target), so the raw scan-relative spelling resolves directly -- including a
    literal ``src`` child of a non-root scan target. The virtual ``src`` root
    the tree builder strips from keys is only tried when the raw spelling does
    not match, so a root scan keeps accepting ``src/pkg``. A focus that starts
    with the scan target's project-relative prefix (``lib/pkg`` while scanning
    ``lib/``) is also tried with that prefix cut, so the caller who already
    knows the project-relative spelling is not refused.

    An empty candidate would match the tree root, so it is only kept when the
    focus names the scan target itself: a bare ``--focus src`` on a root scan
    must not collapse the virtual ``src`` root into the whole project.
    """
    keep_root = bool(scan_prefix) and focus_parts == scan_prefix
    candidates: list[list[str]] = []

    def add(candidate: list[str]) -> None:
        if not candidate and not keep_root:
            return
        if candidate not in candidates:
            candidates.append(candidate)

    for spelling in (list(focus_parts), _tree_node_parts(focus_parts)):
        add(spelling)
        if scan_prefix and spelling[: len(scan_prefix)] == scan_prefix:
            add(spelling[len(scan_prefix) :])
    return candidates


def _resolve_focus(tree: dict, focus: str, path: Path) -> dict:
    """Resolve ``--focus`` to a tree node.

    The focus is documented relative to the scan target, and the tree is
    rendered that way: its root is the scan target. A caller that names the
    project-relative spelling (``lib/pkg`` while scanning ``lib/``) still
    resolves, because the scan target's prefix is cut from the focus before
    matching. A literal ``src`` child under a non-root scan target matches by
    its raw scan-relative path before the virtual ``src`` root is considered.
    """
    focus_parts = [part for part in focus.strip("/").split("/") if part]
    if not focus_parts:
        raise UsageError(
            f"Directory not found: {focus} (use a path relative to {path})"
        )
    for candidate in _focus_candidates(focus_parts, _scan_target_parts(path)):
        node = tree
        for part in candidate:
            match = next(
                (child for child in node.get("children", []) if child["name"] == part),
                None,
            )
            if match is None:
                node = None
                break
            node = match
        if node is not None:
            return node
    raise UsageError(
        f"Directory not found: {focus} (use a path relative to {path})"
    )


def generate_tree_text(
    path: Path,
    state: dict | None = None,
    options: TreeTextOptions | None = None,
    *,
    lang=None,
) -> str:
    """Generate text-based annotated tree of the codebase."""
    resolved_options = options or TreeTextOptions()
    files = _collect_file_data(path, lang)
    dep_graph = _build_dep_graph_for_path(path, lang)
    tree = _build_tree(files, dep_graph, _issues_by_file(state), path)

    root = tree
    if resolved_options.focus:
        root = _resolve_focus(tree, resolved_options.focus, path)

    lines = format_tree_lines(
        root,
        max_depth=resolved_options.max_depth,
        min_loc=resolved_options.min_loc,
        sort_by=resolved_options.sort_by,
        detail=resolved_options.detail,
    )
    return "\n".join(lines)


def _get_html_template() -> str:
    """Read the HTML treemap template from the external file."""
    return (
        resources.files("amussis.app.output")
        .joinpath("_viz_template.html")
        .read_text()
    )
