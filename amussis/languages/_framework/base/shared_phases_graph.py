"""Shared lazy dependency-graph publication for detector phases."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from amussis.languages._framework.base.types import LangRuntimeContract

_DEP_GRAPH_LOCK = threading.RLock()


def ensure_lang_dep_graph(
    path: Path, lang: LangRuntimeContract
) -> dict[str, dict[str, Any]]:
    """Return ``lang.dep_graph``, building and publishing it once if absent."""
    graph = getattr(lang, "dep_graph", None)
    if graph is not None:
        return graph
    with _DEP_GRAPH_LOCK:
        graph = getattr(lang, "dep_graph", None)
        if graph is None:
            graph = lang.build_dep_graph(path)
            lang.dep_graph = graph
        return graph
