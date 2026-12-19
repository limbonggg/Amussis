"""`langs` command package with a stable command entrypoint export."""

from __future__ import annotations

from .cmd import _build_langs_payload, _get_tool_labels, cmd_langs

__all__ = ["_build_langs_payload", "_get_tool_labels", "cmd_langs"]
