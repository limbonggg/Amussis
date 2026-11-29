"""Runtime setup helpers for review command flows."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.output.terminal import log
from amussis.engine.contracts.zones import FileZoneMap
from amussis.languages.framework import make_lang_run

if TYPE_CHECKING:
    from amussis.languages.framework import LangConfig, LangRun


def setup_lang(
    lang: LangConfig,
    path: Path,
    config: dict[str, Any],
    *,
    make_lang_run_fn: Callable[[LangConfig], LangRun],
    file_zone_map_cls: type[FileZoneMap],
    rel_fn: Callable[[str], str],
    log_fn: Callable[[str], None],
) -> tuple[LangRun, list[str]]:
    """Build LangRun with zone map + dep graph and return (run, files).

    ``rel_fn`` normalizes the keys returned by ``lang_run.file_finder``, which
    are discovery keys already stated relative to the project root. Pass
    :func:`rel_to_project`, not :func:`rel`: re-anchoring a discovery key at
    the process CWD makes it escape the project whenever the CWD is not the
    project root, so every ``zone_overrides`` entry silently stops matching.
    """
    lang_run = make_lang_run_fn(lang)
    files: list[str] = []

    if lang_run.zone_rules and lang_run.file_finder:
        files = lang_run.file_finder(path)
        zone_overrides = config.get("zone_overrides") or None
        lang_run.zone_map = file_zone_map_cls(
            files, lang_run.zone_rules, rel_fn=rel_fn, overrides=zone_overrides
        )

    if lang_run.build_dep_graph and lang_run.dep_graph is None:
        try:
            lang_run.dep_graph = lang_run.build_dep_graph(path)
        except (
            OSError,
            UnicodeDecodeError,
            ValueError,
            TypeError,
            RuntimeError,
        ) as exc:
            log_fn(f"  dep graph unavailable for review context: {exc}")

    return lang_run, files


def setup_lang_concrete(lang: LangConfig, path: Path, config: dict) -> tuple[LangRun, list[str]]:
    """Build LangRun with zone map + dep graph using concrete dependencies."""
    return setup_lang(
        lang,
        path,
        config,
        make_lang_run_fn=make_lang_run,
        file_zone_map_cls=FileZoneMap,
        rel_fn=rel_to_project,
        log_fn=log,
    )


__all__ = ["setup_lang", "setup_lang_concrete"]
