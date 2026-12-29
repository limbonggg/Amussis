"""C# dependency graph builder + coupling display commands."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess  # nosec B404
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, NamedTuple

from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import run_bounded
from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.languages.csharp.detectors.deps_helpers import (
    build_static_dep_graph as _build_static_dep_graph_impl,
)
from amussis.languages.csharp.detectors.deps_support_render import (
    build_graph_from_edge_map as _build_graph_from_edge_map,
    render_cycles_for_graph as _render_cycles_for_graph,
    render_deps_for_graph as _render_deps_for_graph,
    safe_resolve_graph_path as _safe_resolve_graph_path,
)

logger = logging.getLogger(__name__)

# The Roslyn command is a configured CLI wrapper: its argv comes from the
# operator's ``roslyn_cmd`` template (env / --lang-opt), not a fixed
# built-in descriptor, so ``cli`` is the consent an untrusted scan needs.
ROSLYN_CAPABILITIES = ("cli",)
ROSLYN_ANALYSIS_FAILED_REASON = "roslyn_analysis_failed"
ROSLYN_EDGE_LIMIT_REASON = "roslyn_edge_limit"
ROSLYN_EDGE_LIMIT_PREFIX = "the Roslyn report exceeded the edge budget"
_ROSLYN_MAX_EDGES_ENV = "AMUSSIS_CSHARP_ROSLYN_MAX_EDGES"
_DEFAULT_ROSLYN_TIMEOUT_SECONDS = 20
_MIB_BYTES = 1 << 20
_DEFAULT_ROSLYN_MAX_OUTPUT_BYTES = 5 * _MIB_BYTES
_DEFAULT_ROSLYN_MAX_EDGES = 200000


def _resolve_env_int(name: str, default: int, *, min_value: int = 1) -> int:
    """Read an integer env var with lower-bound clamping."""
    raw_value = os.environ.get(name)
    if raw_value is None:
        return default
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return default
    return max(min_value, parsed)


def _graph_path(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _edge_limit_detail(max_edges: int) -> str:
    return f"{ROSLYN_EDGE_LIMIT_PREFIX} ({_ROSLYN_MAX_EDGES_ENV}={max_edges})"


def _edge_limit_failure(count: int, max_edges: int) -> str | None:
    if count > max_edges:
        return _edge_limit_detail(max_edges)
    return None


class _EdgeBudget(NamedTuple):
    """Maximum edge count and the count already added before this file."""

    max_edges: int
    edge_count: int


def _add_import_edges(
    imports: list,
    source_resolved: str,
    edge_map: dict[str, set[str]],
    budget: _EdgeBudget,
) -> tuple[int, str | None]:
    added = 0
    for target in imports:
        target_path = _graph_path(target)
        if target_path is None:
            continue
        edge_map[source_resolved].add(_safe_resolve_graph_path(target_path))
        added += 1
        failure = _edge_limit_failure(budget.edge_count + added, budget.max_edges)
        if failure is not None:
            return added, failure
    return added, None


def _parse_file_edges(
    files: list, edge_map: dict[str, set[str]], max_edges: int
) -> str | None:
    edge_count = 0
    for entry in files:
        if not isinstance(entry, dict):
            continue
        source = _graph_path(entry.get("file"))
        if source is None:
            continue
        source_resolved = _safe_resolve_graph_path(source)
        edge_map[source_resolved]
        imports = entry.get("imports", [])
        if not isinstance(imports, list):
            imports = []
        added, failure = _add_import_edges(
            imports, source_resolved, edge_map, _EdgeBudget(max_edges, edge_count)
        )
        edge_count += added
        if failure is not None:
            return failure
    return None


def _parse_edge_entries(
    edges: list, edge_map: dict[str, set[str]], max_edges: int
) -> str | None:
    edge_count = 0
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        source = _graph_path(edge.get("source") or edge.get("from"))
        target = _graph_path(edge.get("target") or edge.get("to"))
        if source is None or target is None:
            continue
        edge_map[_safe_resolve_graph_path(source)].add(
            _safe_resolve_graph_path(target)
        )
        edge_count += 1
        failure = _edge_limit_failure(edge_count, max_edges)
        if failure is not None:
            return failure
    return None


def _parse_roslyn_graph_payload(
    payload: dict,
) -> tuple[dict[str, dict] | None, str | None]:
    """Parse Roslyn JSON payload into the shared graph format."""
    edge_map: dict[str, set[str]] = defaultdict(set)
    max_edges = _resolve_env_int(_ROSLYN_MAX_EDGES_ENV, _DEFAULT_ROSLYN_MAX_EDGES)

    files = payload.get("files")
    if isinstance(files, list):
        failure = _parse_file_edges(files, edge_map, max_edges)
        if failure is not None:
            return None, failure
        return _build_graph_from_edge_map(edge_map), None

    edges = payload.get("edges")
    if isinstance(edges, list):
        failure = _parse_edge_entries(edges, edge_map, max_edges)
        if failure is not None:
            return None, failure
        return _build_graph_from_edge_map(edge_map), None

    return None, None


def _build_roslyn_command(roslyn_cmd: str, path: Path) -> list[str] | None:
    """Convert command template to argv safely without shell execution.

    ``{path}`` is substituted **quoted**, then split with the shared
    Windows-aware splitter.  Substituting it bare broke on any spaced path
    (``C:\\Users\\John Doe\\...`` split into three argv), and substituting it
    inside the template's own quotes left a literal ``"`` in the token.  Quoting
    at substitution covers both: the splitter removes the quotes and the space
    stays inside one token.
    """
    from amussis.languages.cxx.compile_commands import split_command

    quoted_path = str(path).replace('"', '\\"')
    try:
        if "{path}" in roslyn_cmd:
            expanded = roslyn_cmd.replace('"{path}"', f'"{quoted_path}"')
            expanded = expanded.replace("{path}", f'"{quoted_path}"')
            argv = split_command(expanded)
        else:
            argv = split_command(roslyn_cmd)
            argv.append(str(path))
    except ValueError:
        return None
    return argv or None


def _resolve_roslyn_cmd(roslyn_cmd: str | None) -> str:
    """Resolve an explicit Roslyn command, falling back to the env var."""
    resolved = (roslyn_cmd or "").strip()
    if not resolved:
        resolved = os.environ.get("AMUSSIS_CSHARP_ROSLYN_CMD", "").strip()
    return resolved


def _run_roslyn_process(
    cmd: list[str],
    path: Path,
    *,
    runner: Callable[..., Any],
    timeout_seconds: int,
    max_output_bytes: int,
) -> tuple[bytes | None, str | None]:
    """Run the Roslyn command within the configured byte/time budget."""
    try:
        # Bounded byte capture: the cap is enforced while draining, so
        # memory stays within the report budget instead of allocating
        # the whole stream and rejecting it afterwards. Shim wrapping
        # and env scrubbing happen inside the runner; ``scan_root`` is
        # the scanned tree, so Windows taskkill resolves outside it.
        proc = runner(
            cmd,
            shell=False,
            check=False,
            text=False,
            timeout=timeout_seconds,
            max_output_bytes=max_output_bytes,
            scan_root=path,
        )
    except subprocess.TimeoutExpired as exc:
        effective = exc.timeout if exc.timeout is not None else timeout_seconds
        return None, f"the Roslyn command timed out after {effective:g}s"
    except (UnsafeToolInvocationError, OSError) as exc:
        return None, f"the Roslyn command could not run: {exc}"
    if proc.returncode != 0:
        return None, f"the Roslyn command exited with status {proc.returncode}"
    stdout_bytes = proc.stdout or b""
    # Truncation means the kept bytes are a prefix, not the report:
    # never parse it (a complete JSON document inside the budget
    # followed by excess bytes must not become a graph) — fall back
    # to the heuristic path exactly like an oversize report. The
    # length check remains for runners that return uncapped bytes.
    if getattr(proc, "output_truncated", False) or len(stdout_bytes) > max_output_bytes:
        return None, "the Roslyn report exceeded the output budget"
    return stdout_bytes, None


def _graph_from_roslyn_stdout(
    stdout_bytes: bytes,
) -> tuple[dict[str, dict] | None, str | None]:
    """Decode and parse the Roslyn report bytes into the shared graph."""
    payload_text = stdout_bytes.decode("utf-8", errors="replace").strip()
    if not payload_text:
        return None, "the Roslyn command produced no output"
    try:
        payload: object = json.loads(payload_text)
    except json.JSONDecodeError:
        return None, "the Roslyn report was not valid JSON"
    if not isinstance(payload, dict):
        return None, "the Roslyn report was not a JSON object"
    graph, failure = _parse_roslyn_graph_payload(payload)
    if graph is None:
        return None, failure or "the Roslyn report contained no usable dependency graph"
    return graph, None


def _run_roslyn_analysis(
    cmd: list[str],
    path: Path,
    *,
    runner: Callable[..., Any],
) -> tuple[dict[str, dict] | None, str | None]:
    """Execute the configured Roslyn CLI and parse its dependency graph."""
    timeout_seconds = _resolve_env_int(
        "AMUSSIS_CSHARP_ROSLYN_TIMEOUT_SECONDS",
        _DEFAULT_ROSLYN_TIMEOUT_SECONDS,
    )
    max_output_bytes = _resolve_env_int(
        "AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES",
        _DEFAULT_ROSLYN_MAX_OUTPUT_BYTES,
    )
    stdout_bytes, failure = _run_roslyn_process(
        cmd,
        path,
        runner=runner,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
    )
    if failure is not None:
        return None, failure
    return _graph_from_roslyn_stdout(stdout_bytes or b"")


def _build_dep_graph_roslyn(
    path: Path, roslyn_cmd: str | None = None
) -> tuple[dict[str, dict] | None, str | None]:
    """Try the optional Roslyn-backed graph, returning (graph, failure reason).

    ``(None, None)`` means Roslyn was not configured, or its execution was
    refused -- the coupling phase records that refusal itself. ``(None,
    reason)`` means the configured analysis ran and failed, so the caller can
    record that the heuristic graph is a fallback, not the configured analysis.
    """
    roslyn_cmd = _resolve_roslyn_cmd(roslyn_cmd)
    if not roslyn_cmd:
        return None, None
    if tool_execution_refusal(ROSLYN_CAPABILITIES) is not None:
        return None, None
    cmd = _build_roslyn_command(roslyn_cmd, path)
    if not cmd:
        return None, "the configured Roslyn command could not be parsed into argv"
    return _run_roslyn_analysis(cmd, path, runner=run_bounded)


def _build_static_dep_graph(path: Path) -> dict[str, dict]:
    """Build the heuristic graph from C# sources, Razor views and projects."""
    return _build_static_dep_graph_impl(path)


def build_dep_graph_with_status(
    path: Path, roslyn_cmd: str | None = None
) -> tuple[dict[str, dict], str | None]:
    """Build the C# graph, reporting why a configured Roslyn run fell back."""
    roslyn_graph, roslyn_failure = _build_dep_graph_roslyn(
        path, roslyn_cmd=roslyn_cmd
    )
    if roslyn_graph is not None:
        return roslyn_graph, None
    return _build_static_dep_graph(path), roslyn_failure


def build_dep_graph(path: Path, roslyn_cmd: str | None = None) -> dict[str, dict]:
    """Build a C# dependency graph compatible with shared graph detectors."""
    graph, failure = build_dep_graph_with_status(path, roslyn_cmd=roslyn_cmd)
    if failure is not None:
        logger.warning("C# Roslyn failed (%s); using static fallback", failure)
    return graph


def resolve_roslyn_cmd_from_args(args) -> str | None:
    """Resolve roslyn command from detector runtime options."""
    runtime_options = getattr(args, "lang_runtime_options", None)
    if isinstance(runtime_options, dict):
        runtime_value = runtime_options.get("roslyn_cmd", "")
        if isinstance(runtime_value, str) and runtime_value.strip():
            return runtime_value.strip()
    return None


def cmd_deps(args: argparse.Namespace) -> None:
    """Show dependency info for a specific C# file or top coupled files."""
    graph = build_dep_graph(Path(args.path), roslyn_cmd=resolve_roslyn_cmd_from_args(args))
    _render_deps_for_graph(args, graph=graph)


def cmd_cycles(args: argparse.Namespace) -> None:
    """Show import cycles in C# source files."""
    graph = build_dep_graph(Path(args.path), roslyn_cmd=resolve_roslyn_cmd_from_args(args))
    _render_cycles_for_graph(args, graph=graph)
