"""langs command: list all available language plugins with tier, depth, and tools."""

from __future__ import annotations

import argparse
import logging
from typing import Any, cast

from amussis.base.output.emit import emit_document
from amussis.base.output.terminal import colorize
from amussis.languages.framework import (
    TIER_ORDER,
    LangConfig,
    all_items,
    capability_report,
    classify_integration_tier,
    custom_phase_labels,
    format_tier_summary,
    load_all,
    make_lang_config,
    summarize_tiers,
)

logger = logging.getLogger(__name__)

_ADAPTER_DEPTH_BARS: dict[str, int] = {
    "standard": 5,
    "shallow": 3,
    "minimal": 2,
}

_DEPTH_ORDER: dict[str, int] = {
    "full": 0,
    "standard": 1,
    "shallow": 2,
    "minimal": 3,
}

_DEPTH_MAX = 8


def _depth_score(depth: str, tier: str) -> int:
    """Return the visual depth bar fill count (0.._DEPTH_MAX)."""
    if tier == "deep":
        return 8
    if tier == "standard":
        return 6
    return _ADAPTER_DEPTH_BARS.get(depth, 2)


def _depth_bar(depth: str, tier: str = "adapter") -> str:
    """Render a depth bar like ████░░░░."""
    filled = _depth_score(depth, tier)
    empty = _DEPTH_MAX - filled
    return "\u2588" * filled + "\u2591" * empty


def _full_depth_tool_label(cfg: LangConfig, suffix: str) -> str:
    tier = classify_integration_tier(cfg)
    if tier == "deep":
        return "custom detectors" + suffix
    custom = custom_phase_labels(cfg)
    if custom:
        return ", ".join(custom) + suffix
    return "native extractors" + suffix


def _linting_label(present: list[str]) -> str | None:
    for item in present:
        if item.startswith("linting (") and item.endswith(")"):
            return item[len("linting (") : -1]
    return None


def _get_tool_labels(cfg: LangConfig) -> str:
    """Extract the external-tool or detector labels for a language config.

    For generic adapters, the capability report is the one source of truth for
    which phases are external tools and which are first-party detectors; slicing
    ``phases`` by position or by "not shared" cannot tell them apart (framework
    tool phases such as "Next.js lint" are external, custom detectors are not).
    """
    suffix = " (auto-fix)" if cfg.fixers else ""
    if cfg.integration_depth == "full":
        return _full_depth_tool_label(cfg, suffix)

    report = capability_report(cfg)
    if report is None:
        return "none"
    present, _missing = report
    linting = _linting_label(present)
    if linting is None:
        return "none" + suffix
    return linting + suffix


def _collect_lang_configs() -> list[tuple[str, LangConfig]]:
    """Load and return all registered language configs sorted by tier and depth."""
    load_all()

    configs: list[tuple[str, LangConfig]] = []
    for name, registered in sorted(all_items()):
        obj: object = registered
        if isinstance(obj, LangConfig):
            configs.append((name, obj))
        else:
            try:
                cfg = make_lang_config(name, cast(type, obj))
                configs.append((name, cfg))
            except (TypeError, ValueError, KeyError, AttributeError) as exc:
                logger.debug("Skipping unresolvable lang config %s: %s", name, exc)
                continue

    configs.sort(
        key=lambda item: (
            TIER_ORDER.get(classify_integration_tier(item[1]), 9),
            _DEPTH_ORDER.get(getattr(item[1], "integration_depth", "minimal"), 9),
            item[0],
        )
    )
    return configs


def _build_langs_payload(configs: list[tuple[str, LangConfig]]) -> dict[str, Any]:
    """Build the structured JSON payload for ``amussis langs --json``."""
    tier_counts = summarize_tiers(cfg for _, cfg in configs)
    summary = format_tier_summary(tier_counts)
    languages: list[dict[str, Any]] = []
    for name, cfg in configs:
        depth = getattr(cfg, "integration_depth", "full")
        tier = classify_integration_tier(cfg)
        languages.append(
            {
                "name": name,
                "tier": tier,
                "integration_depth": depth,
                "depth_score": _depth_score(depth, tier),
                "depth_max": _DEPTH_MAX,
                "tools": _get_tool_labels(cfg),
                "has_autofix": bool(cfg.fixers),
                "extensions": list(getattr(cfg, "extensions", ()) or ()),
                "phase_count": len(getattr(cfg, "phases", ()) or ()),
            }
        )
    return {
        "total": len(configs),
        "tiers": tier_counts,
        "summary": summary,
        "languages": languages,
    }


def _is_json_output(args: argparse.Namespace) -> bool:
    """Return True when JSON output was requested via ``--json`` or ``--format json``."""
    return bool(getattr(args, "json", False)) or getattr(args, "format", "terminal") == "json"


def cmd_langs(args: argparse.Namespace) -> None:
    """List all available languages with tier, depth, and tool info."""
    configs = _collect_lang_configs()
    payload = _build_langs_payload(configs)

    if _is_json_output(args):
        emit_document(payload)
        return

    name_width = max((len(name) for name, _ in configs), default=12) + 2
    name_width = max(name_width, 14)
    tier_width = 12
    depth_width = 12

    print()
    header = f"{'Language':<{name_width}}{'Tier':<{tier_width}}{'Depth':<{depth_width}}Tools"
    print(colorize(header, "bold"))
    print("\u2500" * 72)

    for entry in payload["languages"]:
        bar = _depth_bar(entry["integration_depth"], entry["tier"])
        print(
            f"{entry['name']:<{name_width}}"
            f"{entry['tier']:<{tier_width}}"
            f"{bar:<{depth_width}}"
            f"{entry['tools']}"
        )

    print("\u2500" * 72)
    print(colorize(payload["summary"], "dim"))
    print()
