"""zone command: show/set/clear/adopt per-file zone classifications.

A zone override belongs to exactly one scope. ``zone set`` writes the current
project's bucket in the version-2 operator envelope; it never rewrites another
project's bucket, and ``zone clear`` removes only this project's entry. A valid
entry from the pre-v2 flat map -- or a valid v2 ``global`` entry -- applies to
every project and stays visible until the operator removes it with ``zone
clear --global`` or moves it here with ``zone adopt``. A value outside the
exact zone names is stored globally but ignored by scans and ``zone show``;
only ``zone clear --global`` removes it. The relative path alone has no meaning
without its project root, which is why the canonical resolved root is part of
the storage key and is disclosed on every project-scoped write.

Setting a zone whose policy takes findings out of any scoring channel is a
scope lever and takes a `suppress`-style attestation. Which zones those are is
a property of ``ZONE_POLICIES`` -- ``FINDING_REMOVING_ZONE_VALUES`` derives the
set, so no name list here can rot -- and it is wider than the set of zones that
exclude a file from the denominator: ``script`` skips four detectors while
staying in the score. Neither direction re-measures the score here: the
override lands in the operator config (it decides which findings leave a
scoring channel, so the scanned repository must not be able to ship it), the
attestation in the state audit log, and the next scan rebuilds the zone map and
the denominators together.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
    record_attested_lever,
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.rendering import print_agent_plan
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import ScanRequiredError, state_path
from amussis.app.commands.helpers.state_persistence import (
    save_config_or_exit,
)
from amussis.base import config as config_mod
from amussis.base.config.zone_scope import (
    ZoneOverrideConflictError,
    ZoneOverrideFormatError,
    ZoneOverrideNotFoundError,
    ZoneOverrideRemoval,
    ZoneOverrideView,
    adopt_zone_override,
    canonical_project_key,
    read_zone_overrides,
    remove_zone_override,
    write_zone_override,
)
from amussis.base.discovery.file_paths import rel_to_project, resolve_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError, EXIT_USAGE, UsageError
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_config_staleness
from amussis.engine._state.schema import work_items_of
from amussis.engine.work_queue import ATTEST_EXAMPLE
from amussis.engine.contracts.zones import (
    FINDING_REMOVING_ZONE_VALUES,
    ZONE_POLICIES,
    FileZoneMap,
    Zone,
    normalize_zone,
)

#: Every exact value ``Zone`` accepts. The config parser only requires a
#: string, so a hand-edited override can hold ``"bogus"``; anything that
#: describes or moves a stored value must check this set, not truthiness.
_VALID_ZONE_VALUES = frozenset(zone.value for zone in Zone)


def cmd_zone(args: argparse.Namespace) -> None:
    """Handle zone subcommands: show, set, clear, adopt."""
    action = getattr(args, "zone_action", None)
    if action in (None, "show"):
        _zone_show(args)
    elif action == "set":
        _zone_set(args)
    elif action == "clear":
        _zone_clear(args)
    elif action == "adopt":
        _zone_adopt(args)
    else:
        raise CommandError(
            "Usage: amussis zone {show|set|clear|adopt}",
            exit_code=EXIT_USAGE,
        )


def _zone_overrides(config: dict) -> dict[str, str]:
    """Return the flat effective override mapping loaded into *config*.

    ``load_config`` projects the v2/legacy storage down to one flat
    ``{rel_path: zone}`` map before a command sees it, so classification and
    the scan share one view. A hand-built config (tests, embedding callers)
    can still carry ``null`` or a wrong type; any non-mapping reads as "no
    overrides" with a warning instead of a traceback. ``null`` is the
    documented "no overrides" spelling and stays quiet.

    The read is pure: nothing is written back to *config* or to disk.
    """
    raw = config.get("zone_overrides")
    if isinstance(raw, dict):
        return raw
    if raw is not None:
        print(
            colorize(
                "  Warning: ignoring malformed 'zone_overrides' in config "
                f"(expected an object, got {type(raw).__name__}); "
                "no overrides are active.",
                "yellow",
            )
        )
    return {}


def _operator_zone_view() -> ZoneOverrideView:
    """Return the raw operator view used only to label override sources.

    The flat map from ``load_config`` stays the classification input; this
    view answers the one question the flat map cannot: whether a path is a
    project entry, a global entry, or an entry belonging to another project.
    """
    return config_mod.operator_zone_override_view()


def _warn_malformed_zone_overrides(view: ZoneOverrideView) -> None:
    """Report the malformed envelope entries a read had to ignore."""
    if not view.malformed:
        return
    details = ", ".join(
        f"{location} ({reason})"
        for location, reason in sorted(view.malformed.items())[:3]
    )
    noun = "entry" if len(view.malformed) == 1 else "entries"
    print(
        colorize(
            f"  Warning: ignoring {len(view.malformed)} malformed zone override "
            f"{noun} in the operator config: {details}.",
            "yellow",
        )
    )


def _refuse_malformed_zone_overrides(view: ZoneOverrideView) -> None:
    """Refuse a write that would rewrite data the reader cannot parse.

    Strict writes exist so a malformed envelope is repaired by a human, not
    silently replaced by the next ``zone set``. Reads stay permissive and
    disclose what they skipped; writes stop here, before the audit entry, the
    staleness marker, or the lever.
    """
    if not view.malformed:
        return
    details = "; ".join(
        f"{location}: {reason}"
        for location, reason in sorted(view.malformed.items())[:3]
    )
    raise UsageError(
        "Refusing to change zone overrides: the operator config at "
        f"{config_mod.operator_config_path()} has "
        f"{len(view.malformed)} malformed 'zone_overrides' entry(s) "
        f"({details}). Repair the file by hand, then rerun; rewriting it "
        "would discard operator data."
    )


def _mutate_zone_overrides(transform: Callable[[Any], dict]) -> None:
    """Replace ``zone_overrides`` with ``transform``'s result under the lock.

    ``mutate_operator_config`` reloads the authoritative document while the
    sidecar lock is held, so a concurrent write to another project's bucket
    survives this one. The transform runs before the operator document is
    saved: an unknown or malformed envelope raises there, so the operator
    document is not rewritten, and that refusal is a usage error naming the
    file the operator can repair -- not a crash and not a silent wipe.

    A transform may also defer a write until it has validated the value that
    decides it: ``zone adopt`` writes its ``needs_rescan`` marker inside the
    lock when the pre-flight value was ungated with no attestation, after the
    locked value passes the gate. Such a write must finish before the
    transform returns so it precedes the operator save. The audit and marker
    for a known-gated adopt stay outside the lock, preserving the record of an
    attested attempt that a failed lock acquisition would otherwise lose.
    """
    def _apply(document: dict) -> None:
        document["zone_overrides"] = transform(document.get("zone_overrides"))

    try:
        config_mod.mutate_operator_config(_apply)
    except ZoneOverrideFormatError as exc:
        raise UsageError(
            "Refusing to change zone overrides: the operator config at "
            f"{config_mod.operator_config_path()} has an unknown or malformed "
            f"'zone_overrides' envelope ({exc}). Repair the file by hand, "
            "then rerun; rewriting it would discard operator data."
        ) from exc
    except config_mod.OperatorConfigInTreeError as exc:
        # Same split as the pre-flight check: operator-fixable -> usage (2).
        raise UsageError(f"could not write operator config: {exc}") from exc
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc


def _require_operator_scope_target() -> None:
    """Refuse before anything is written when the operator config is in-tree.

    ``mutate_operator_config`` performs the same check, but by then the
    ``needs_rescan`` marker and the audit entry are already on disk -- a
    project claiming its scores are stale for a lever that never moved. The
    predicate and its message live in ``base/config/operator.py`` so this
    pre-flight refusal and the write-side refusal cannot drift.
    """
    try:
        config_mod.require_out_of_tree_operator_config()
    except config_mod.OperatorConfigInTreeError as exc:
        raise UsageError(f"could not write operator config: {exc}") from exc


def _remove_zone_override(
    key: str,
    *,
    global_scope: bool,
    project_root: Path | str | None = None,
) -> ZoneOverrideRemoval:
    """Remove one entry from exactly one scope and return what changed."""
    removal: ZoneOverrideRemoval | None = None

    def _transform(raw: Any) -> dict:
        nonlocal removal
        removal = remove_zone_override(
            raw,
            key,
            project_root=project_root,
            global_scope=global_scope,
        )
        return removal.document

    try:
        _mutate_zone_overrides(_transform)
    except ZoneOverrideNotFoundError as exc:
        raise UsageError(
            f"{exc}. No override was removed; the override list changed while "
            "this command was running. Rerun it."
        ) from exc
    if removal is None:  # pragma: no cover - the transform always runs
        raise CommandError("could not remove the zone override")
    return removal


def _zone_show(args: argparse.Namespace):
    """Show zone classifications for all scanned files."""
    state_file = state_path(args)
    # ``state_path`` returns ``None`` when no ``--state``, no detectable
    # language and no single language state file exist. ``.exists()`` on that
    # used to raise ``AttributeError`` -- a traceback, exit 1, for exactly the
    # "you have not scanned yet" case this branch is meant to explain.
    if state_file is None or not state_file.exists():
        raise ScanRequiredError("No state file found — run a scan first.")
    lang = resolve_lang(args)
    if not lang or not lang.file_finder:
        raise ScanRequiredError("No language detected — run a scan first.")

    path = Path(args.path)
    config = command_runtime(args).config
    # The flat map is the classification input: load_config has already
    # applied global-then-project precedence, and scan/review receive the same
    # map. The raw view below labels where each entry came from, and it is the
    # only source for entries the filtered map has already dropped.
    effective = _zone_overrides(config)
    overrides = effective
    view = _operator_zone_view()
    # A hand-edited value that is not a zone name is ignored by FileZoneMap
    # (it must never authorize an unknown classification), so labelling it as
    # an active override would contradict the zone printed next to it. Drop it
    # from the display map and say why. Discover ignored entries from the raw
    # scopes too: a global value shadowed by a valid project entry never
    # reaches the effective map, but it is still stored and must be disclosed.
    ignored_values = _ignored_zone_entries(view, effective)
    if ignored_values:
        overrides = {
            key: value
            for key, value in effective.items()
            if isinstance(key, str) and _is_valid_zone_value(value)
        }
        count = len(ignored_values)
        noun = "entry" if count == 1 else "entries"
        verb = "is" if count == 1 else "are"
        pronoun = "it" if count == 1 else "they"
        detail = ", ".join(
            f"{key}={value!r}"
            + (f" ({scope}, ignored)" if scope else " (ignored)")
            for key, value, scope in ignored_values[:3]
        )
        print(
            colorize(
                f"  Warning: {count} zone override {noun} {verb} ignored "
                f"because {pronoun} cannot apply: {detail}.",
                "yellow",
            )
        )
        ignored_global_keys = sorted(
            {
                key
                for mapping in (view.global_, view.legacy)
                for key, value in mapping.items()
                if not _is_valid_zone_value(value)
            }
        )
        if ignored_global_keys:
            target = (
                ignored_global_keys[0]
                if len(ignored_global_keys) == 1
                else "<file>"
            )
            print(
                colorize(
                    "  Remove ignored global entries with: "
                    f"amussis zone clear --global {target}.",
                    "yellow",
                )
            )
    # The effective map follows scan precedence: an invalid project value
    # shadows a valid global one, then the invalid value is dropped. Name the
    # global and the one command that brings it back rather than leaving the
    # user with a stored global that appears unusable.
    for key in sorted(view.project):
        project_value = view.project[key]
        if _is_valid_zone_value(project_value):
            continue
        global_value = _global_zone_value(view, key)
        if global_value is None or not _is_valid_zone_value(global_value):
            continue
        if key in effective and _is_valid_zone_value(effective[key]):
            continue
        print(
            colorize(
                f"  Global override for {key} is '{global_value}', but this "
                f"project's entry is '{project_value}', which is not a valid "
                "zone and keeps it shadowed. Scans classify the file by rules "
                "until the project entry is cleared. Run "
                f"`amussis zone clear {key}` to restore the global.",
                "yellow",
            )
        )

    files = lang.file_finder(path)
    # Discovery keys are project-root-relative (as are the stored override
    # keys); anchoring them at the CWD would escape the project and hide both
    # the classification and the override marker when run from a subdirectory.
    zone_map = FileZoneMap(
        files, lang.zone_rules, rel_fn=rel_to_project, overrides=overrides or None
    )

    # Group files by zone
    by_zone: dict[str, list[str]] = {}
    for f in sorted(files, key=rel_to_project):
        zone = zone_map.get(f)
        by_zone.setdefault(zone.value, []).append(f)

    total = len(files)
    print(colorize(f"\nZone classifications ({total} files)\n", "bold"))
    print(colorize(f"  Project: {canonical_project_key()}", "dim"))

    for zone_val in ["production", "test", "config", "generated", "script", "vendor"]:
        zone_files = by_zone.get(zone_val, [])
        if not zone_files:
            continue
        print(colorize(f"  {zone_val} ({len(zone_files)} files)", "bold"))
        for f in zone_files:
            rp = rel_to_project(f)
            if rp in overrides and rp in view.project:
                suffix = colorize(" (override: project)", "cyan")
            elif rp in overrides and (rp in view.global_ or rp in view.legacy):
                suffix = colorize(" (override: global)", "cyan")
            elif rp in overrides:
                # The flat map knows there is an override but not which scope
                # it came from; say only what is known.
                suffix = colorize(" (override)", "cyan")
            else:
                suffix = ""
            print(f"    {rp}{suffix}")
        print()

    active_count = len(overrides)
    stored_project_keys = set(view.project)
    stored_global_keys = set(view.global_) | set(view.legacy)
    legacy_count = len(view.legacy)
    # Only a valid global can be shadowed: an invalid one was already ignored
    # before precedence mattered. An invalid project value still shadows a
    # valid global (load_config applies it, then FileZoneMap drops it), which
    # is why this does not require the project value to be valid too.
    shadowed_count = sum(
        1
        for key in stored_project_keys & stored_global_keys
        if _is_valid_zone_value(_global_zone_value(view, key))
    )
    other_buckets = view.other_projects
    other_count = sum(len(bucket) for bucket in other_buckets.values())

    if active_count:
        print(colorize(f"  Overrides active here: {active_count}", "dim"))
    else:
        print(colorize("  No zone overrides active here.", "dim"))

    # Stored counts come from the raw view, not the filtered active map: an
    # entry scans ignore is still stored and must not vanish from the report.
    # Active and stored stay separate facts -- a project entry shadowing a
    # global one is stored twice but applied once.
    if stored_project_keys or stored_global_keys:
        stored = (
            f"  Stored scopes: {len(stored_project_keys)} in this project, "
            f"{len(stored_global_keys)} global"
        )
        if legacy_count:
            stored += f" ({legacy_count} legacy)"
        if shadowed_count:
            noun = "entry is" if shadowed_count == 1 else "entries are"
            stored += f" — {shadowed_count} global {noun} shadowed here"
        print(colorize(stored, "dim"))
    if other_count:
        print(
            colorize(
                f"  Other projects: {other_count} override(s) in "
                f"{len(other_buckets)} project(s) — not applied here.",
                "dim",
            )
        )
    _warn_malformed_zone_overrides(view)
    print(colorize("  Set:      amussis zone set <file> <zone>   (this project)", "dim"))
    print(colorize("  Adopt:    amussis zone adopt <file>       (move a valid global entry here)", "dim"))
    print(colorize("  Clear:    amussis zone clear <file>       (this project)", "dim"))
    print(colorize("  Global:   amussis zone clear --global <file>", "dim"))
    print_agent_plan(
        ["Fix misclassified files, then re-scan."],
        next_command="amussis scan",
    )


def _zone_target_candidates(filepath: str) -> list[tuple[Path, str]]:
    """Return ``(absolute path, project-relative key)`` candidates for a path.

    Two spellings can name the same file: relative to the shell's CWD (what
    the user typed) and relative to the project root (the tool's own path
    grammar, and the spelling every stored override key uses). Both are
    resolved, and only candidates that stay inside the project root are
    offered -- a path that escapes it can never match a discovery key, so
    persisting it would create an override nothing ever applies.
    """
    root = Path(get_project_root()).resolve()
    raw = Path(filepath)
    resolved_candidates = [Path(filepath).resolve()]
    if not raw.is_absolute():
        resolved_candidates.append(Path(resolve_path(filepath)))
    candidates: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for candidate in resolved_candidates:
        if not candidate.is_relative_to(root):
            continue
        key = rel_to_project(candidate)
        if key in seen:
            continue
        seen.add(key)
        candidates.append((candidate, key))
    if not candidates:
        raise UsageError(
            f"Path is outside the project: {filepath} (project root: {root})"
        )
    return candidates


def _resolve_zone_target(filepath: str) -> tuple[Path, str]:
    """Return the file the user named and the key an override must use."""
    candidates = _zone_target_candidates(filepath)
    for candidate, key in candidates:
        if candidate.is_file():
            return candidate, key
    existing = next((c for c, _ in candidates if c.exists()), candidates[0][0])
    if existing.exists():
        raise UsageError(
            f"Zone overrides apply to a single file, not a directory: {filepath}"
        )
    raise UsageError(
        f"No such file in the project: {filepath} (resolved to {existing})"
    )


def _open_issue_count(state, key: str, resolved: Path) -> int:
    """Count the open issues a zone override touches (read-only)."""
    issues = work_items_of(state)
    if not isinstance(issues, dict):
        return 0
    targets = {key, str(resolved)}
    return sum(
        1
        for issue in issues.values()
        if isinstance(issue, dict)
        and issue.get("status") == "open"
        and str(issue.get("file", "")) in targets
    )


def _warn_scores_may_be_stale(config: dict) -> None:
    """Tell the user the published score predates the change."""
    warning = check_config_staleness(config)
    if warning:
        print(colorize(f"  {warning}", "yellow"))


def _zone_effect_summary(zone_value: str) -> str:
    """Describe what zoning into *zone_value* does, from the policy table.

    The refusal has to name the effect the user is buying, and the effect is a
    property of the policy, not of the zone's name: the excluded zones take the
    file out of the denominator as well as out of the detectors, while
    ``script`` raises the published score by deleting findings and leaves the
    file in the denominator. Recomputing the sentence from ``ZONE_POLICIES`` is
    the only way the message cannot claim an exclusion the policy does not
    perform -- the "excludes from scoring" wording was false for ``script``.

    Every branch is derived, so a future policy shape (a zone that excludes
    without skipping, or skips a single detector) gets a true sentence rather
    than one written for today's table.
    """
    zone = normalize_zone(zone_value)
    policy = ZONE_POLICIES.get(zone) if zone is not None else None
    if policy is None:
        # Only reachable for a zone value the validation above accepts but the
        # table does not describe; the gate fired, so the premise holds.
        return "removes findings from a scoring channel"
    count = len(policy.skip_detectors)
    removal = (
        f"removes that file's findings from {count} detector"
        f"{'s' if count != 1 else ''}"
    )
    if count and policy.exclude_from_score:
        return f"{removal} and excludes the file from the score denominator"
    if count:
        return f"{removal} while the file stays in the score denominator"
    if policy.exclude_from_score:
        return "excludes the file from the score denominator"
    # No scoring channel loses anything: this is why `production` is ungated.
    return "removes no findings from scoring"


def _is_valid_zone_value(value: object) -> bool:
    """True only for a string that names an exact ``Zone`` value."""
    return isinstance(value, str) and value in _VALID_ZONE_VALUES


_IGNORED_SCOPE_RANK: dict[str | None, int] = {
    "project": 0,
    "global": 1,
    "legacy": 2,
    None: 3,
}


def _zone_override_scope(view: ZoneOverrideView, key: object) -> str | None:
    """Where *key* is stored, if the raw view knows it."""
    if not isinstance(key, str):
        return None
    if key in view.project:
        return "project"
    if key in view.global_:
        return "global"
    if key in view.legacy:
        return "legacy"
    return None


def _ignored_zone_entries(
    view: ZoneOverrideView, effective: dict[Any, Any]
) -> list[tuple[object, object, str | None]]:
    """Return deduped stored/effective entries no scan can apply, with scope.

    The effective map already applies precedence, but it cannot show a global
    value hidden by a valid project entry, nor an invalid project value that
    hides a valid global. Scan the raw scopes as well as the effective map;
    one row per ``(key, value)`` keeps the most specific scope.
    """
    found: dict[tuple[object, str], tuple[object, object, str | None]] = {}

    def _add(key: object, value: object, scope: str | None) -> None:
        if isinstance(key, str) and _is_valid_zone_value(value):
            return
        marker = (key, repr(value))
        previous = found.get(marker)
        if previous is None or (
            _IGNORED_SCOPE_RANK[scope] < _IGNORED_SCOPE_RANK[previous[2]]
        ):
            found[marker] = (key, value, scope)

    for key, value in view.project.items():
        _add(key, value, "project")
    for key, value in view.global_.items():
        _add(key, value, "global")
    for key, value in view.legacy.items():
        _add(key, value, "legacy")
    for key, value in effective.items():
        _add(key, value, _zone_override_scope(view, key))
    return sorted(
        found.values(),
        key=lambda item: (str(item[0]), repr(item[1]), item[2] or ""),
    )


def _global_zone_value(view: ZoneOverrideView, key: str) -> str | None:
    """The stored global value for *key*, explicit before legacy."""
    return view.global_.get(key) or view.legacy.get(key)


def _invalid_global_sentence(key: str, value: str, filepath: str) -> str:
    """Describe a stored global entry that no scan will apply.

    Shared by set/clear so every hint says the same thing: the entry exists in
    the global scope, scans and ``zone show`` ignore it, and only
    ``zone clear --global`` removes it. Never call it an override that applies
    to projects, and never suggest ``zone adopt`` -- adopt refuses it.
    """
    return (
        f"A global entry for {key} is '{value}', which is not a valid zone; "
        "scans and `zone show` ignore it. Remove it with "
        f"`amussis zone clear --global {filepath}`."
    )


def _other_project_override_note(count: int) -> str:
    """One sentence about other projects that keep their own override."""
    if count == 0:
        return "No other project has its own override for this path."
    if count == 1:
        return "1 other project keeps its own override for this path."
    return f"{count} other projects keep their own override for this path."


def _zone_attestation(
    args: argparse.Namespace,
    zone_value: str,
    verb: str,
    *,
    require: bool,
) -> str | None:
    """Validate a supplied attestation; require one when *require* is true.

    ``zone adopt`` calls this with ``require=False`` for an ungated pre-flight
    value but still validates a supplied attestation: the locked value can
    differ, and if it turns out finding-removing the transform must have a
    valid statement to record before the move.
    """
    attestation = getattr(args, "attest", None)
    if not require and not attestation:
        return None
    if validate_attestation(
        attestation,
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    ):
        return attestation
    show_attestation_requirement(
        "Zone",
        attestation,
        ATTEST_EXAMPLE,
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    )
    if not require:
        raise UsageError(
            "The supplied --attest value is not valid; no zone override was "
            "adopted."
        )
    raise UsageError(
        f"{verb} zone '{zone_value}' requires a valid attestation: it "
        f"{_zone_effect_summary(zone_value)}."
    )


def _require_zone_attestation(args: argparse.Namespace, zone_value: str, verb: str) -> str | None:
    """Require a valid attestation for a known finding-removing zone.

    ``zone set`` uses this directly. ``zone adopt`` validates its pre-flight
    value with ``_zone_attestation`` because the value read under the operator
    lock is the one that actually moves and is re-gated there.
    """
    if zone_value not in FINDING_REMOVING_ZONE_VALUES:
        return None
    return _zone_attestation(args, zone_value, verb, require=True)


def _zone_set(args: argparse.Namespace):
    """Set a zone override for a file in the current project.

    The override is a *scan-time* fact: the zone map is rebuilt from the file
    list on the next scan and the detectors re-run against it. This command
    records the intent and marks the config stale; it never restamps the
    stored findings itself.
    """
    filepath = args.zone_path
    zone_value = args.zone_value

    # Validate zone value
    if zone_value not in _VALID_ZONE_VALUES:
        raise CommandError(
            f"Invalid zone: {zone_value}. Valid: "
            f"{', '.join(sorted(_VALID_ZONE_VALUES))}",
            exit_code=EXIT_USAGE,
        )

    resolved, key = _resolve_zone_target(filepath)
    attestation = _require_zone_attestation(args, zone_value, "Setting")

    runtime = command_runtime(args)
    config = runtime.config
    # The write destination is checked before anything is marked, recorded or
    # written: a refusal after the audit entry and marker would leave a project
    # claiming staleness for a lever that never moved (D-9c).
    _require_operator_scope_target()
    view = _operator_zone_view()
    _refuse_malformed_zone_overrides(view)

    root = get_project_root()
    project_key = canonical_project_key(project_root=root)
    # A global entry for the same relative path stays in place: the project
    # entry shadows it, and removing the project entry reveals it again. Say
    # so now so a later `zone clear` is not a surprise.
    shadow_zone = _global_zone_value(view, key)
    previous_project = view.project.get(key)

    affected = _open_issue_count(runtime.state, key, resolved)
    # The audit entry lands before the lever: if the config save below fails,
    # this is a truthful record of an attested attempt, where the old
    # audit-last order could persist a moved lever with no record of who
    # authorised it.
    if attestation is not None:
        record_attested_lever(
            runtime.state_path,
            command="zone set",
            subject=key,
            attestation=attestation,
            affected=affected,
        )

    # The score is not re-measured here: the zone map and the detectors'
    # denominators are rebuilt by the next scan, and until then the published
    # score stays the one the scan produced. ``save_config`` strips
    # operator-scoped keys, so only the marker reaches the project file.
    config["needs_rescan"] = True
    save_config_or_exit(config)
    _mutate_zone_overrides(
        lambda raw: write_zone_override(raw, key, zone_value, project_root=root)
    )

    print(f"  Set {key} → {zone_value} in this project")
    print(colorize(f"  Project: {project_key}", "dim"))
    if shadow_zone is not None:
        if _is_valid_zone_value(shadow_zone):
            print(
                colorize(
                    f"  Shadows the global override '{shadow_zone}' (applies "
                    "to every project); remove it for all projects with "
                    "`amussis zone clear --global <file>`.",
                    "yellow",
                )
            )
        else:
            print(
                colorize(
                    f"  {_invalid_global_sentence(key, shadow_zone, filepath)}",
                    "yellow",
                )
            )
    if previous_project is not None and previous_project != zone_value:
        print(
            colorize(
                f"  Replaced this project's previous override "
                f"'{previous_project}'.",
                "dim",
            )
        )
    print(
        colorize(
            f"  Recorded in the operator config: {config_mod.operator_config_path()}"
            " -- this project only.",
            "dim",
        )
    )
    print(
        colorize(
            f"  {affected} open issue(s) on that file are re-zoned on the next "
            "scan; their records stay in the state until then.",
            "dim",
        )
    )
    _warn_scores_may_be_stale(config)


def _zone_clear(args: argparse.Namespace):
    """Clear a zone override in exactly one scope.

    Default: the current project's entry only. ``--global``: one explicit or
    legacy global entry. A valid value applies to every project; a value
    outside the exact zone names is stored globally but ignored by scans and
    ``zone show``. Neither form can reach another project's bucket, and there
    is deliberately no ``--all`` wipe.
    """
    filepath = args.zone_path
    global_scope = bool(getattr(args, "global_scope", False))
    runtime = command_runtime(args)
    config = runtime.config

    candidates = _zone_target_candidates(filepath)
    view = _operator_zone_view()
    # A strict write must not rewrite data the reader could not parse, even
    # when the obvious answer would be "nothing to clear": the operator needs
    # to repair the envelope, not get a misleading no-op.
    _refuse_malformed_zone_overrides(view)
    if global_scope:
        _clear_global_override(filepath, config, candidates, view)
        return

    override_key = next((key for _, key in candidates if key in view.project), None)
    if override_key is None:
        # No project entry to remove: say so, but refuse a path that does not
        # exist. "No override found" for a typo is a wrong answer, and it hides
        # the one thing the user can act on.
        existing = next((c for c, _ in candidates if c.exists()), None)
        if existing is None:
            raise UsageError(
                f"No zone override for {filepath} in this project, and no such "
                "file in the project."
            )
        if not existing.is_file():
            raise UsageError(
                f"Zone overrides apply to single files; {filepath} is a "
                "directory."
            )
        global_key = next(
            (
                key
                for _, key in candidates
                if key in view.global_ or key in view.legacy
            ),
            None,
        )
        print(
            colorize(
                f"  No override found in this project for {candidates[0][1]}",
                "yellow",
            )
        )
        if global_key is not None:
            global_zone = _global_zone_value(view, global_key)
            if global_zone is not None and _is_valid_zone_value(global_zone):
                print(
                    colorize(
                        f"  A global override '{global_zone}' applies to every "
                        "project. Remove it everywhere with: "
                        f"amussis zone clear --global {filepath}",
                        "yellow",
                    )
                )
                print(
                    colorize(
                        f"  To keep it only here instead: "
                        f"amussis zone adopt {filepath}",
                        "dim",
                    )
                )
            elif global_zone is not None:
                print(
                    colorize(
                        f"  {_invalid_global_sentence(global_key, global_zone, filepath)}",
                        "yellow",
                    )
                )
        return

    _require_operator_scope_target()
    config["needs_rescan"] = True
    save_config_or_exit(config)
    root = get_project_root()
    removal = _remove_zone_override(
        override_key, global_scope=False, project_root=root
    )

    print(f"  Cleared override for {override_key} in this project")
    print(colorize(f"  Project: {canonical_project_key(project_root=root)}", "dim"))
    if removal.remaining_global is not None:
        if _is_valid_zone_value(removal.remaining_global):
            print(
                colorize(
                    f"  Global override '{removal.remaining_global}' remains "
                    "and applies to every project again.",
                    "yellow",
                )
            )
        else:
            print(
                colorize(
                    "  "
                    + _invalid_global_sentence(
                        override_key, removal.remaining_global, filepath
                    ),
                    "yellow",
                )
            )
    else:
        print(colorize("  The file is classified again on the next scan.", "dim"))
    print(
        colorize(
            f"  Removed from the operator config: "
            f"{config_mod.operator_config_path()}",
            "dim",
        )
    )
    _warn_scores_may_be_stale(config)


def _clear_global_override(
    filepath: str,
    config: dict,
    candidates: list[tuple[Path, str]],
    view: ZoneOverrideView,
) -> None:
    """Remove one global entry and disclose its reach, or that it was ignored."""
    global_key = next(
        (
            key
            for _, key in candidates
            if key in view.global_ or key in view.legacy
        ),
        None,
    )
    if global_key is None:
        existing = next((c for c, _ in candidates if c.exists()), None)
        if existing is None:
            raise UsageError(
                f"No global zone override for {filepath}, and no such file in "
                "the project."
            )
        if not existing.is_file():
            raise UsageError(
                f"Zone overrides apply to single files; {filepath} is a "
                "directory."
            )
        print(
            colorize(
                f"  No global override found for {candidates[0][1]}",
                "yellow",
            )
        )
        return

    _require_operator_scope_target()
    config["needs_rescan"] = True
    save_config_or_exit(config)
    removal = _remove_zone_override(
        global_key, global_scope=True, project_root=get_project_root()
    )

    shadowing_projects = sum(
        1 for bucket in view.other_projects.values() if global_key in bucket
    )
    print(f"  Cleared global override for {global_key} (was {removal.removed_global})")
    if global_key in view.project:
        print(
            colorize(
                f"  This project keeps its own override "
                f"'{view.project[global_key]}'.",
                "dim",
            )
        )
    if _is_valid_zone_value(removal.removed_global):
        print(
            colorize(
                "  This entry applied to ALL projects. "
                f"{_other_project_override_note(shadowing_projects)} Every "
                "project without its own override classifies the file by rules "
                "again.",
                "yellow",
            )
        )
    else:
        print(
            colorize(
                "  This entry was stored globally but ignored by scans and "
                "`zone show`; clearing it does not change any project's "
                f"classification. {_other_project_override_note(shadowing_projects)}",
                "yellow",
            )
        )
    print(
        colorize(
            f"  Removed from the operator config: "
            f"{config_mod.operator_config_path()}",
            "dim",
        )
    )
    _warn_scores_may_be_stale(config)


def _zone_adopt(args: argparse.Namespace):
    """Move one valid global (all-project) override into the current project.

    Adoption is a scope decision with cross-project consequences: every other
    project stops inheriting the entry. Moving a finding-removing zone is the
    same lever ``zone set`` pulls, so the same attestation and audit apply. A
    stored value outside the exact zone names is refused: scans ignore it, so
    there is no classification to move.
    """
    filepath = args.zone_path
    resolved, key = _resolve_zone_target(filepath)

    runtime = command_runtime(args)
    config = runtime.config
    _require_operator_scope_target()
    view = _operator_zone_view()
    _refuse_malformed_zone_overrides(view)

    zone_value = _global_zone_value(view, key)
    if zone_value is None:
        raise UsageError(
            f"No global override found for {key} to adopt. Only a global "
            "(all-project) entry can be adopted; `amussis zone set` writes a "
            "project entry."
        )
    if not _is_valid_zone_value(zone_value):
        raise UsageError(
            f"The global entry for {key} is '{zone_value}', which is not a "
            "valid zone; scans and `zone show` ignore it. No override was "
            f"moved or recorded. Remove it with "
            f"`amussis zone clear --global {filepath}`."
        )
    if key in view.project:
        raise UsageError(
            f"This project already has a zone override for {key} "
            f"('{view.project[key]}'); run `amussis zone clear {filepath}` "
            "first, then adopt."
        )

    preflight_gated = zone_value in FINDING_REMOVING_ZONE_VALUES
    # An ungated pre-flight value does not require an attestation, but a
    # supplied one must still be valid: the locked value can differ, and a
    # valid statement is what lets the re-gate accept a late finding-removing
    # value (and what the audit records when one is supplied).
    attestation = _zone_attestation(
        args,
        zone_value,
        "Adopting global",
        require=preflight_gated,
    )

    root = get_project_root()
    project_key = canonical_project_key(project_root=root)
    affected = _open_issue_count(runtime.state, key, resolved)

    # Audit and marker land outside the lock whenever the pre-flight value is
    # gated or an attestation was supplied, preserving the established
    # audit -> marker -> lever order (and the records a failed lock leaves).
    # The one path that cannot decide yet is an ungated pre-flight with no
    # attestation: the locked value may have become finding-removing, so defer
    # only that marker until the transform has gated the actual value.
    if attestation is not None:
        record_attested_lever(
            runtime.state_path,
            command="zone adopt",
            subject=key,
            attestation=attestation,
            affected=affected,
        )
    defer_marker = not preflight_gated and attestation is None
    if not defer_marker:
        config["needs_rescan"] = True
        save_config_or_exit(config)

    # The adopted value is read inside the locked transform, not taken from
    # the pre-flight view: another process can change the global entry between
    # the two reads. The gate is re-applied to that actual value, so a change
    # from an ungated to a finding-removing zone cannot move the lever without
    # the attestation and audit the pre-flight never demanded.
    adopted: list[str | None] = [None]

    def _transform(raw: Any) -> dict:
        before = read_zone_overrides(raw, project_root=root)
        actual = _global_zone_value(before, key)
        adopted[0] = actual
        if actual is not None and not _is_valid_zone_value(actual):
            raise UsageError(
                f"Could not adopt {key}: the global entry changed to "
                f"'{actual}', which is not a valid zone; scans and "
                "`zone show` ignore it. No override was moved. Remove it with "
                f"`amussis zone clear --global {filepath}`."
            )
        actual_gated = actual is not None and actual in FINDING_REMOVING_ZONE_VALUES
        if actual_gated and attestation is None:
            show_attestation_requirement(
                "Zone",
                None,
                ATTEST_EXAMPLE,
                required_phrases=JUDGMENT_ATTESTATION_PHRASES,
                any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
            )
            raise UsageError(
                f"Could not adopt {key}: the global override changed to "
                f"'{actual}' while this command was running, and adopting it "
                "removes findings. No override was moved or recorded; rerun "
                "with a valid --attest so the adoption is attested and "
                "audited."
            )
        document = adopt_zone_override(raw, key, project_root=root)
        if defer_marker:
            config["needs_rescan"] = True
            save_config_or_exit(config)
        return document

    try:
        _mutate_zone_overrides(_transform)
    except ZoneOverrideConflictError as exc:
        raise UsageError(
            f"Could not adopt {key}: {exc}. No override was moved; the "
            "operator config changed while this command was running. Rerun it."
        ) from exc
    except ZoneOverrideNotFoundError as exc:
        raise UsageError(
            f"Could not adopt {key}: {exc}. No override was moved; the "
            "operator config changed while this command was running. Rerun it."
        ) from exc

    print(
        f"  Adopted global override for {key} → {adopted[0] or zone_value} "
        "into this project"
    )
    print(colorize(f"  Project: {project_key}", "dim"))
    print(
        colorize(
            "  Other projects stop inheriting this override: it now applies "
            "only here; they classify the file by rules unless they have "
            "their own override.",
            "yellow",
        )
    )
    print(
        colorize(
            f"  Recorded in the operator config: "
            f"{config_mod.operator_config_path()}",
            "dim",
        )
    )
    print(
        colorize(
            f"  {affected} open issue(s) on that file are re-zoned on the next "
            "scan; their records stay in the state until then.",
            "dim",
        )
    )
    _warn_scores_may_be_stale(config)
