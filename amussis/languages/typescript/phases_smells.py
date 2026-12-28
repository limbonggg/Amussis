"""TypeScript smells phase runner."""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import Issue, make_issue
from amussis.engine.contracts.zones import adjust_potential
from amussis.languages._framework.base.smell_contracts import (
    normalize_smell_entries,
)
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.issue_factories import make_smell_issues
import amussis.languages.typescript.detectors.react.context as react_context_mod
import amussis.languages.typescript.detectors.react.hook_bloat as react_hook_bloat_mod
import amussis.languages.typescript.detectors.react.state_sync as react_state_sync_mod
import amussis.languages.typescript.detectors.smells as smells_detector_mod


def _state_sync_issues(path: Path) -> tuple[list[Issue], int]:
    entries, total_effects = react_state_sync_mod.detect_state_sync(path)
    issues: list[Issue] = []
    for entry in entries:
        setter_str = ", ".join(entry["setters"])
        issues.append(
            make_issue(
                "react",
                entry["file"],
                setter_str,
                tier=3,
                confidence="medium",
                summary=f"State sync anti-pattern: useEffect only calls {setter_str}",
                detail={"line": entry["line"], "setters": entry["setters"]},
            )
        )
    if entries:
        log(f"         react: {len(entries)} state sync anti-patterns")
    return issues, total_effects


def _context_nesting_issues(path: Path) -> list[Issue]:
    entries, _ = react_context_mod.detect_context_nesting(path)
    issues: list[Issue] = []
    for entry in entries:
        providers_str = " → ".join(entry["providers"][:5])
        issues.append(
            make_issue(
                "react",
                entry["file"],
                f"nesting::{entry['depth']}",
                tier=3,
                confidence="medium",
                summary=f"Deep provider nesting ({entry['depth']} levels): {providers_str}",
                detail={"depth": entry["depth"], "providers": entry["providers"]},
            )
        )
    if entries:
        log(f"         react: {len(entries)} deep provider nesting")
    return issues


def _hook_bloat_issues(path: Path) -> list[Issue]:
    entries, _ = react_hook_bloat_mod.detect_hook_return_bloat(path)
    issues: list[Issue] = []
    for entry in entries:
        issues.append(
            make_issue(
                "react",
                entry["file"],
                f"hook_bloat::{entry['hook']}",
                tier=3,
                confidence="medium",
                summary=f"Hook return bloat: {entry['hook']} returns {entry['field_count']} fields",
                detail={
                    "hook": entry["hook"],
                    "field_count": entry["field_count"],
                    "line": entry["line"],
                },
            )
        )
    if entries:
        log(f"         react: {len(entries)} bloated hook returns")
    return issues


def _bool_state_issues(path: Path) -> list[Issue]:
    entries, _ = react_hook_bloat_mod.detect_boolean_state_explosion(path)
    issues: list[Issue] = []
    for entry in entries:
        states_str = ", ".join(entry["states"][:5])
        issues.append(
            make_issue(
                "react",
                entry["file"],
                f"bool_state::{entry['prefix']}",
                tier=3,
                confidence="low",
                summary=(
                    f"Boolean state explosion: {entry['count']} boolean useState hooks "
                    f"({states_str})"
                ),
                detail={
                    "count": entry["count"],
                    "setters": entry["setters"],
                    "states": entry["states"],
                    "line": entry["line"],
                },
            )
        )
    if entries:
        log(f"         react: {len(entries)} boolean state explosions")
    return issues


def phase_smells(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    smell_entries, total_smell_files = smells_detector_mod.detect_smells(path)
    normalized_smells = normalize_smell_entries(smell_entries)
    results = make_smell_issues(
        [entry.to_mapping() for entry in normalized_smells],
        log,
    )

    state_sync_issues, total_effects = _state_sync_issues(path)
    results.extend(state_sync_issues)
    results.extend(_context_nesting_issues(path))
    results.extend(_hook_bloat_issues(path))
    results.extend(_bool_state_issues(path))

    potentials: dict[str, int] = {
        "smells": adjust_potential(lang.zone_map, total_smell_files),
        "react": total_effects,
    }

    return results, potentials


__all__ = ["phase_smells"]
