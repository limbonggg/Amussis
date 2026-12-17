"""Zone classification system — deterministic file intent classification.

Classifies files into zones (production, test, config, generated, script, vendor)
based on path patterns. Zone metadata flows through issues, scoring, and the LLM.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Mapping
from pathlib import PurePath
from dataclasses import dataclass, field
from enum import Enum
from fnmatch import fnmatch

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.engine.contracts.zones_data import (
    CONFIG_SKIP_DETECTORS,
    SCRIPT_SKIP_DETECTORS,
    SKIP_ALL_DETECTORS,
    TEST_SKIP_DETECTORS,
)

logger = logging.getLogger(__name__)


class Zone(str, Enum):
    """File intent zone — determines scoring and detection policy."""

    PRODUCTION = "production"
    TEST = "test"
    CONFIG = "config"
    GENERATED = "generated"
    SCRIPT = "script"
    VENDOR = "vendor"


EXCLUDED_ZONES = {Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR}

EXCLUDED_ZONE_VALUES = {z.value for z in EXCLUDED_ZONES}

REVIEW_SELECTION_EXCLUDED_ZONES = frozenset({Zone.TEST, Zone.GENERATED, Zone.VENDOR})
REVIEW_COVERAGE_EXCLUDED_ZONES = frozenset(
    {Zone.TEST, Zone.GENERATED, Zone.VENDOR, Zone.CONFIG, Zone.SCRIPT}
)

# Detector issues whose ``file`` field names a directory/area rather than one
# source file. Their zone is the common zone of the classified files beneath
# that directory, not a direct-file lookup that would default to production.
DIRECTORY_ISSUE_DETECTORS = frozenset({"flat_dirs", "naming", "patterns"})


def normalize_zone(zone: object) -> Zone | None:
    """Normalize enum/string/duck-typed zone objects to a ``Zone`` member."""
    if isinstance(zone, Zone):
        return zone
    raw = getattr(zone, "value", zone)
    if isinstance(raw, Zone):
        return raw
    if isinstance(raw, str):
        try:
            return Zone(raw)
        except ValueError:
            return None
    return None


@dataclass
class ZoneRule:
    """A classification rule: zone + list of path patterns.

    Patterns are matched against relative file paths. First matching rule wins.
    Pattern types (auto-detected from shape):
      - "/dir/"   → substring match on full path (directory marker)
      - ".ext"    → substring match on the basename (contains, e.g. ".d.ts")
      - "prefix_" → basename starts-with (trailing underscore)
      - "_suffix" → basename ends-with (leading underscore)
      - "name.py" → basename exact match (has extension, no /)
      - "*_tests/*" → glob match on the full relative path
      - fallback  → substring on full path
    """

    zone: Zone
    patterns: list[str]


def _match_pattern(rel_path: str, pattern: str) -> bool:
    """Match a zone pattern against a relative file path.

    See ZoneRule docstring for pattern type conventions.
    """
    basename = os.path.basename(rel_path)

    if "*" in pattern:
        return fnmatch(rel_path, pattern)

    if pattern.startswith("/") and pattern.endswith("/"):
        return pattern in ("/" + rel_path + "/")

    if pattern.startswith("."):
        return pattern in basename

    if pattern.endswith("_"):
        return basename.startswith(pattern)

    if pattern.startswith("_"):
        return basename.endswith(pattern)

    if "/" not in pattern and "." in pattern:
        ext = pattern.rsplit(".", 1)[-1]
        if ext and len(ext) <= 5 and ext.isalnum():
            return basename == pattern

    return pattern in rel_path


COMMON_ZONE_RULES = [
    ZoneRule(Zone.VENDOR, ["/vendor/", "/third_party/", "/vendored/"]),
    ZoneRule(Zone.GENERATED, ["/generated/", "/__generated__/"]),
    ZoneRule(Zone.TEST, ["/tests/", "/test/", "/fixtures/"]),
    ZoneRule(Zone.SCRIPT, ["/scripts/", "/bin/"]),
]


def _override_entries(
    overrides: object | None,
) -> Mapping[str, object] | None:
    """Return *overrides* only when it is a usable mapping.

    A non-mapping root (``null``/list/string/number) is not override data, so
    it is reported once and ignored instead of raising ``AttributeError`` from
    ``.get`` for every file a caller would otherwise classify.
    """
    if not overrides:
        return None
    if isinstance(overrides, Mapping):
        return overrides
    log_best_effort_failure(
        logger,
        "read zone overrides",
        TypeError(
            f"expected an object of {{path: zone}}, got {type(overrides).__name__}"
        ),
    )
    return None


def _resolve_zone_override(rel_path: str, override: object) -> Zone | None:
    """Resolve one stored override value, or ``None`` when it is unusable.

    Overrides live in the hand-editable operator config, so a value can be
    anything JSON allows -- ``null``, a list, an object, a number -- while only
    a zone name may decide a classification. Returning ``None`` leaves the path
    rules in charge, the same fallback an unknown zone name has always taken,
    and nothing here raises: one bad entry must not abort a scan, a review, or
    ``zone show``.
    """
    if not isinstance(override, str):
        log_best_effort_failure(
            logger,
            f"parse zone override for {rel_path}",
            TypeError(f"expected a zone name string, got {type(override).__name__}"),
        )
        return None
    try:
        return Zone(override)
    except ValueError as exc:
        log_best_effort_failure(logger, f"parse zone override for {rel_path}", exc)
        return None


def _sanitize_zone_overrides(
    overrides: Mapping[str, object] | None,
) -> dict[str, str] | None:
    """Keep only the override entries that name a real zone.

    The map is validated once, when the ``FileZoneMap`` is built, so a
    malformed entry is reported once rather than once per classified file.
    Falsy values (``null``, ``""``, ``{}``) keep their existing meaning: no
    override and no diagnostic.
    """
    entries = _override_entries(overrides)
    if entries is None:
        return None
    usable: dict[str, str] = {}
    for rel_path, raw_value in entries.items():
        if not isinstance(rel_path, str) or not raw_value:
            continue
        zone = _resolve_zone_override(rel_path, raw_value)
        if zone is not None:
            usable[rel_path] = zone.value
    return usable or None


def classify_file(
    rel_path: str,
    rules: list[ZoneRule],
    overrides: Mapping[str, object] | None = None,
) -> Zone:
    """Classify a file by its relative path. Overrides take priority.

    Only an override that resolves to a real zone wins; malformed values fall
    through to the path rules instead of raising. ``FileZoneMap`` validates the
    whole map once, so per-file classification normally sees only usable
    entries.
    """
    entries = _override_entries(overrides)
    if entries is not None:
        override = entries.get(rel_path)
        if override:
            override_zone = _resolve_zone_override(rel_path, override)
            if override_zone is not None:
                return override_zone
    for rule in rules:
        for pattern in rule.patterns:
            if _match_pattern(rel_path, pattern):
                return rule.zone
    return Zone.PRODUCTION


class FileZoneMap:
    """Cached zone classification for a set of files.

    Built once per scan from file list + zone rules.
    """

    def __init__(
        self,
        files: list[str],
        rules: list[ZoneRule],
        rel_fn: Callable[[str], str] | None = None,
        overrides: Mapping[str, object] | None = None,
    ):
        """Build a zone map from files, ordered rules, and optional overrides.

        Overrides are validated once here, so a malformed stored value is
        reported once instead of once per file and can never abort the build.
        """
        self._map: dict[str, Zone] = {}
        self._rel_map: dict[str, Zone] = {}
        self._rel_fn = rel_fn
        self._overrides = _sanitize_zone_overrides(overrides)
        for file_path in files:
            rel_path = rel_fn(file_path) if rel_fn else file_path
            zone = classify_file(rel_path, rules, self._overrides)
            self._map[file_path] = zone
            self._rel_map[rel_path] = zone

    def get(self, path: str) -> Zone:
        """Get zone for a file path. Returns PRODUCTION if not classified."""
        direct = self._map.get(path)
        if direct is not None:
            return direct

        rel_direct = self._rel_map.get(path)
        if rel_direct is not None:
            return rel_direct

        if self._rel_fn is not None:
            try:
                rel_path = self._rel_fn(path)
            except (OSError, TypeError, ValueError) as exc:
                log_best_effort_failure(
                    logger,
                    f"resolve a repo-relative path for {path!r} (zone lookup)",
                    exc,
                )
                rel_path = path
            rel_zone = self._rel_map.get(rel_path)
            if rel_zone is not None:
                return rel_zone

        return Zone.PRODUCTION

    def _relative_directory(self, path: str) -> PurePath:
        rel_path = path
        if self._rel_fn is not None:
            try:
                rel_path = self._rel_fn(path)
            except (OSError, TypeError, ValueError) as exc:
                log_best_effort_failure(
                    logger,
                    f"resolve a repo-relative path for {path!r} (directory zone)",
                    exc,
                )
        return PurePath(rel_path)

    def has_scored_files(self, path: str) -> bool:
        """Whether any file beneath a directory belongs to a scored zone."""
        directory = self._relative_directory(path)
        return any(
            zone not in EXCLUDED_ZONES
            for file_path, zone in self._rel_map.items()
            if PurePath(file_path).is_relative_to(directory)
        )

    def get_directory(self, path: str) -> Zone:
        """Get the common zone for classified files beneath a directory."""
        directory = self._relative_directory(path)
        zones = {
            zone
            for file_path, zone in self._rel_map.items()
            if PurePath(file_path).is_relative_to(directory)
        }
        if len(zones) == 1:
            return zones.pop()
        return Zone.PRODUCTION

    def exclude(self, files: list[str], *zones: Zone) -> list[str]:
        """Return files NOT in the given zones."""
        zone_set = set(zones)
        return [
            file_path
            for file_path in files
            if self._map.get(file_path, Zone.PRODUCTION) not in zone_set
        ]

    def include_only(self, files: list[str], *zones: Zone) -> list[str]:
        """Return files that ARE in the given zones."""
        zone_set = set(zones)
        return [
            file_path
            for file_path in files
            if self._map.get(file_path, Zone.PRODUCTION) in zone_set
        ]

    def counts(self) -> dict[str, int]:
        """Return file count per zone."""
        counts: dict[str, int] = {}
        for zone in self._map.values():
            counts[zone.value] = counts.get(zone.value, 0) + 1
        return counts

    def production_count(self) -> int:
        """Count files classified as production."""
        return len(self._map) - self.non_production_count()

    def non_production_count(self) -> int:
        """Count files in excluded zones (test/config/generated/vendor)."""
        return sum(1 for z in self._map.values() if z in EXCLUDED_ZONES)

    def all_files(self) -> list[str]:
        """Return all classified file paths."""
        return list(self._map.keys())

    def items(self) -> list[tuple[str, Zone]]:
        """Return all (path, zone) pairs."""
        return list(self._map.items())


@dataclass
class ZonePolicy:
    """Per-zone detection policy.

    skip_detectors: detectors to skip entirely for this zone.
    downgrade_detectors: detectors whose confidence is downgraded to "low".
    exclude_from_score: whether issues in this zone are excluded from scoring.
    """

    skip_detectors: set[str] = field(default_factory=set)
    downgrade_detectors: set[str] = field(default_factory=set)
    exclude_from_score: bool = False


ZONE_POLICIES: dict[Zone, ZonePolicy] = {
    Zone.PRODUCTION: ZonePolicy(),
    Zone.TEST: ZonePolicy(
        skip_detectors=TEST_SKIP_DETECTORS,
        downgrade_detectors={"smells", "structural"},
        exclude_from_score=True,
    ),
    Zone.CONFIG: ZonePolicy(
        skip_detectors=CONFIG_SKIP_DETECTORS,
        exclude_from_score=True,
    ),
    Zone.GENERATED: ZonePolicy(
        skip_detectors=SKIP_ALL_DETECTORS,
        exclude_from_score=True,
    ),
    Zone.VENDOR: ZonePolicy(
        skip_detectors=SKIP_ALL_DETECTORS,
        exclude_from_score=True,
    ),
    Zone.SCRIPT: ZonePolicy(
        skip_detectors=SCRIPT_SKIP_DETECTORS,
        downgrade_detectors={"structural"},
    ),
}


def zone_removes_findings(zone: Zone) -> bool:
    """True when the zone's policy takes findings out of any scoring channel.

    This is the *gate* question -- "would zoning a file here make findings
    disappear from a score?" -- and it is deliberately not the same question as
    ``EXCLUDED_ZONES``, which answers the *denominator* ("does this file's
    loc/potential still count?").  ``Zone.SCRIPT`` is the case the two diverge
    on: it skips four detectors while staying in the denominator, so it raises
    a published score with no exclusion anywhere in its policy.  Deriving the
    answer from the table is the only way a future detector-skipping zone
    cannot be forgotten by a name list.
    """
    policy = ZONE_POLICIES[zone]
    return bool(policy.skip_detectors or policy.exclude_from_score)


FINDING_REMOVING_ZONE_VALUES: frozenset[str] = frozenset(
    z.value for z in ZONE_POLICIES if zone_removes_findings(z)
)


def adjust_potential(zone_map, total: int) -> int:
    """Subtract non-production files from a potential count.

    Uses the zone map's own file list — no need to pass files separately.
    No-op if zone_map is None.
    """
    if zone_map is None:
        return total
    return max(total - zone_map.non_production_count(), 0)


def denominator_files(zone_map, files: Iterable[str]) -> list[str]:
    """Keep files whose zones count in detector-potential denominators.

    This mirrors ``adjust_potential``'s zone semantics for detectors whose
    measured population is not exactly one candidate per input file: test,
    config, generated and vendor files are removed, while production and
    script files remain measurable. Unknown files keep the zone map's default
    production classification. ``zone_map=None`` means unscoped discovery.
    """
    if zone_map is None:
        return list(files)
    return [
        file_path
        for file_path in files
        if zone_map.get(file_path) not in EXCLUDED_ZONES
    ]


def should_skip_detector_in_zone(zone: object, detector: object) -> bool:
    """Return whether a detector is excluded by an issue's stored zone.

    Queue consumers only have the zone stamped onto an issue, not the source
    ``FileZoneMap`` used during scanning.  Keep their policy decision aligned
    with phase-time filtering rather than treating every non-production zone
    as non-actionable.
    """
    normalized_zone = normalize_zone(zone)
    if normalized_zone is None or not isinstance(detector, str):
        return False
    policy = ZONE_POLICIES.get(normalized_zone)
    return policy is not None and detector in policy.skip_detectors


def zone_for_issue(zone_map, filepath: str, detector: object):
    """Resolve the zone for an issue whose path may be file- or area-scoped."""
    if detector in DIRECTORY_ISSUE_DETECTORS:
        return zone_map.get_directory(filepath)
    return zone_map.get(filepath)


def should_skip_issue(zone_map, filepath: str, detector: str) -> bool:
    """Check whether an issue path's zone policy skips its detector."""
    if zone_map is None:
        return False
    return should_skip_detector_in_zone(
        zone_for_issue(zone_map, filepath, detector), detector
    )


def filter_entries(
    zone_map, entries: list[dict], detector: str, file_key: str = "file"
) -> list[dict]:
    """Filter detector entries by zone policy. No-op if zone_map is None.

    If file_key points to a list (e.g. cycle entries with "files"), checks
    the first element.
    """
    if zone_map is None:
        return entries

    def _get_path(entry):
        val = entry[file_key]
        return val[0] if isinstance(val, list) else val

    return [
        e for e in entries if not should_skip_issue(zone_map, _get_path(e), detector)
    ]
