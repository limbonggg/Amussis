"""TypeScript smells phase runner."""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import make_issue
from amussis.engine.contracts.zones import adjust_potential, denominator_files
from amussis.languages._framework.base.smell_contracts import (
    normalize_smell_entries,
)
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.issue_factories import make_smell_issues
from amussis.languages.typescript.detectors.io import list_typescript_sources
import amussis.languages.typescript.detectors.react.context as react_context_mod
import amussis.languages.typescript.detectors.react.hook_bloat as react_hook_bloat_mod
import amussis.languages.typescript.detectors.react.state_sync as react_state_sync_mod
import amussis.languages.typescript.detectors.smells as smells_detector_mod
from amussis.state_io import Issue


def phase_smells(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    smell_entries, total_smell_files = smells_detector_mod.detect_smells(path)
    normalized_smells = normalize_smell_entries(smell_entries)
    results = make_smell_issues(
        [entry.to_mapping() for entry in normalized_smells],
        log,
    )

    tsx_files = [
        filepath
        for filepath in list_typescript_sources(path)
        if filepath.endswith(".tsx")
    ]
    denominator_tsx = denominator_files(lang.zone_map, tsx_files)
    react_entries, total_effects = react_state_sync_mod.detect_state_sync(
        path, source_files=tsx_files, denominator_files=denominator_tsx
    )
    for entry in react_entries:
        setter_str = ", ".join(entry["setters"])
        results.append(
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
    if react_entries:
        log(f"         react: {len(react_entries)} state sync anti-patterns")

    nesting_entries, nesting_files = react_context_mod.detect_context_nesting(
        path, source_files=tsx_files, denominator_files=denominator_tsx
    )
    for entry in nesting_entries:
        providers_str = " → ".join(entry["providers"][:5])
        results.append(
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
    if nesting_entries:
        log(f"         react: {len(nesting_entries)} deep provider nesting")

    hook_entries, hook_total = react_hook_bloat_mod.detect_hook_return_bloat(
        path, source_files=tsx_files, denominator_files=denominator_tsx
    )
    for entry in hook_entries:
        results.append(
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
    if hook_entries:
        log(f"         react: {len(hook_entries)} bloated hook returns")

    bool_entries, bool_components = react_hook_bloat_mod.detect_boolean_state_explosion(
        path, source_files=tsx_files, denominator_files=denominator_tsx
    )
    for entry in bool_entries:
        states_str = ", ".join(entry["states"][:5])
        results.append(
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
    if bool_entries:
        log(f"         react: {len(bool_entries)} boolean state explosions")

    react_potential = total_effects + nesting_files + hook_total + bool_components
    potentials: dict[str, int] = {
        "smells": adjust_potential(lang.zone_map, total_smell_files),
        "react": react_potential,
    }

    return results, potentials


__all__ = ["phase_smells"]
