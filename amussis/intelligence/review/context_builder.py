"""Shared internals for building per-file review context payloads."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from pathlib import Path

from amussis.base.coercions import coerce_mapping
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.intelligence.review._context.models import ReviewContext

if TYPE_CHECKING:
    from amussis.languages.framework import LangRuntimeContract


@dataclass(frozen=True)
class ReviewContextBuildServices:
    """Typed dependency bundle for review-context assembly."""

    read_file_text: Callable[[str], str | None]
    abs_path: Callable[[str], str]
    rel_path: Callable[[str], str]
    importer_count: Callable[[dict[str, object]], int]
    default_review_module_patterns: Callable[[str], list[str] | tuple[str, ...] | set[str]]
    gather_ai_debt_signals: Callable[..., dict[str, object]]
    gather_auth_context: Callable[..., dict[str, object]]
    classify_error_strategy: Callable[[str], str | None]
    func_name_re: re.Pattern[str]
    class_name_re: re.Pattern[str]
    name_prefix_re: re.Pattern[str]
    error_patterns: dict[str, re.Pattern[str]]


def _load_file_contents(
    files: list[str], services: ReviewContextBuildServices
) -> dict[str, str]:
    file_contents: dict[str, str] = {}
    for filepath in files:
        content = services.read_file_text(services.abs_path(filepath))
        if content is not None:
            file_contents[filepath] = content
    return file_contents


def _naming_vocabulary(
    file_contents: dict[str, str], services: ReviewContextBuildServices
) -> dict[str, object]:
    prefix_counter: Counter = Counter()
    total_names = 0
    for content in file_contents.values():
        for name in services.func_name_re.findall(content) + services.class_name_re.findall(
            content
        ):
            total_names += 1
            match = services.name_prefix_re.match(name)
            if match:
                prefix_counter[match.group(1)] += 1
    return {
        "prefixes": dict(prefix_counter.most_common(20)),
        "total_names": total_names,
    }


def _error_conventions(
    file_contents: dict[str, str], services: ReviewContextBuildServices
) -> dict[str, int]:
    error_counts: Counter = Counter()
    for content in file_contents.values():
        for pattern_name, pattern in services.error_patterns.items():
            if pattern.search(content):
                error_counts[pattern_name] += 1
    return dict(error_counts)


def _top_dir_counts(counts: dict[str, Counter], limit: int) -> dict[str, dict]:
    return {
        d: dict(c.most_common(limit))
        for d, c in counts.items()
        if sum(c.values()) >= 3
    }


def _record_module_patterns(
    dir_patterns: dict[str, Counter],
    filepath: str,
    content: str,
    module_pattern_fn: Callable[[str], object],
    services: ReviewContextBuildServices,
) -> None:
    parts = Path(filepath).parts
    if len(parts) < 2:
        return
    dir_name = parts[-2] + "/"
    counter = dir_patterns.setdefault(dir_name, Counter())
    pattern_names = module_pattern_fn(content)
    if not isinstance(pattern_names, list | tuple | set):
        pattern_names = services.default_review_module_patterns(content)
    for pattern_name in pattern_names:
        counter[pattern_name] += 1
    if re.search(r"\bclass\s+\w+", content):
        counter["class_based"] += 1


def _module_patterns(
    file_contents: dict[str, str],
    lang: LangRuntimeContract,
    services: ReviewContextBuildServices,
) -> dict[str, dict]:
    dir_patterns: dict[str, Counter] = {}
    module_pattern_fn = getattr(lang, "review_module_patterns_fn", None)
    if not callable(module_pattern_fn):
        module_pattern_fn = services.default_review_module_patterns
    for filepath, content in file_contents.items():
        _record_module_patterns(
            dir_patterns, filepath, content, module_pattern_fn, services
        )
    return _top_dir_counts(dir_patterns, 3)


def _import_graph_summary(
    lang: LangRuntimeContract, services: ReviewContextBuildServices
) -> dict[str, dict] | None:
    if not lang.dep_graph:
        return None
    graph = lang.dep_graph
    importer_counts = {}
    for filepath, entry in graph.items():
        count = services.importer_count(entry)
        if count > 0:
            importer_counts[services.rel_path(filepath)] = count
    top = sorted(importer_counts.items(), key=lambda item: -item[1])[:20]
    return {"top_imported": dict(top)}


def _allowed_review_files(
    file_contents: dict[str, str], services: ReviewContextBuildServices
) -> set[str]:
    return {
        services.rel_path(filepath)
        for filepath in file_contents
        if isinstance(filepath, str) and filepath
    }


def _record_existing_issue(
    by_file: dict[str, list[str]],
    issue: dict,
    allowed_review_files: set[str],
    services: ReviewContextBuildServices,
) -> None:
    if issue.get("status") != "open":
        return
    issue_file_raw = issue.get("file", "")
    if not isinstance(issue_file_raw, str) or not issue_file_raw:
        return
    issue_file = services.rel_path(issue_file_raw)
    if issue_file not in allowed_review_files:
        return
    by_file.setdefault(issue_file, []).append(
        f"{issue['detector']}: {issue['summary'][:80]}"
    )


def _existing_issues(
    state: StateModel,
    file_contents: dict[str, str],
    services: ReviewContextBuildServices,
) -> dict[str, list[str]]:
    allowed_review_files = _allowed_review_files(file_contents, services)
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    by_file: dict[str, list[str]] = {}
    for issue in issues.values():
        _record_existing_issue(by_file, issue, allowed_review_files, services)
    return by_file


def _codebase_stats(file_contents: dict[str, str]) -> dict[str, int]:
    total_files = len(file_contents)
    total_loc = sum(len(content.splitlines()) for content in file_contents.values())
    return {
        "total_files": total_files,
        "total_loc": total_loc,
        "avg_file_loc": total_loc // total_files if total_files else 0,
    }


def _sibling_conventions(
    file_contents: dict[str, str], services: ReviewContextBuildServices
) -> dict[str, dict]:
    dir_functions: dict[str, Counter] = {}
    for filepath, content in file_contents.items():
        parts = Path(filepath).parts
        if len(parts) < 2:
            continue
        dir_name = parts[-2] + "/"
        counter = dir_functions.setdefault(dir_name, Counter())
        for name in services.func_name_re.findall(content):
            match = services.name_prefix_re.match(name)
            if match:
                counter[match.group(1)] += 1
    return _top_dir_counts(dir_functions, 5)


def _error_strategies(
    file_contents: dict[str, str], services: ReviewContextBuildServices
) -> dict[str, str]:
    strategies: dict[str, str] = {}
    for filepath, content in file_contents.items():
        strategy = services.classify_error_strategy(content)
        if strategy:
            strategies[services.rel_path(filepath)] = strategy
    return strategies


def build_review_context_inner(
    files: list[str],
    lang: LangRuntimeContract,
    state: StateModel,
    ctx: ReviewContext,
    services: ReviewContextBuildServices,
) -> ReviewContext:
    """Inner context builder (runs with file cache enabled)."""
    file_contents = _load_file_contents(files, services)
    ctx.naming_vocabulary = _naming_vocabulary(file_contents, services)
    ctx.error_conventions = _error_conventions(file_contents, services)
    ctx.module_patterns = _module_patterns(file_contents, lang, services)
    import_graph_summary = _import_graph_summary(lang, services)
    if import_graph_summary is not None:
        ctx.import_graph_summary = import_graph_summary
    if lang.zone_map is not None:
        ctx.zone_distribution = lang.zone_map.counts()
    ctx.existing_issues = _existing_issues(state, file_contents, services)
    ctx.codebase_stats = _codebase_stats(file_contents)
    ctx.sibling_conventions = _sibling_conventions(file_contents, services)
    ctx.ai_debt_signals = services.gather_ai_debt_signals(
        file_contents,
        rel_fn=services.rel_path,
    )
    ctx.auth_patterns = services.gather_auth_context(
        file_contents,
        rel_fn=services.rel_path,
    )
    ctx.error_strategies = _error_strategies(file_contents, services)
    ctx.normalize_sections(strict=True)
    return ctx


__all__ = [
    "ReviewContextBuildServices",
    "build_review_context_inner",
]
