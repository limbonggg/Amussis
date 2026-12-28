"""Reviewed skip manifest: the replacement for phrase-matching skip gates.

The old gate in CI flagged any skip whose message
contained ``"not installed"``/``"unavailable"``. On a healthy core checkout that
is 365 of 384 skips, so the gate rejected correct runs and told you nothing
about the 19 skips it did not flag. This module checks skips in both
directions against ``tools/ci/expected_skips.toml``:

* a skip that no currently-holding entry covers is **unexpected**;
* an entry whose condition holds but that matches no skip is **stale**.

Nothing here imports the package under test: it is pure bookkeeping over a
JUnit report plus host probes, so it can run as a standalone gate
(``python -m amussis.tests.ci.skip_manifest --check pytest-core.xml``) and be
unit-tested with synthetic hosts.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import sys
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

CONDITION_KEYS = frozenset({"missing", "present", "tool", "env", "grammar", "platform", "command"})
KEY_FIELDS = frozenset({"nodeid", "module"})
ENTRY_FIELDS = KEY_FIELDS | CONDITION_KEYS | {"reason"}
PLATFORM_PREFIXES = frozenset({"win32", "linux", "darwin"})
# Full command strings the probe may execute: allowlisting only the
# first token let ``cargo build``/``cargo run ...`` execute build scripts
# from the checked-out tree on every manifest check, inside a gate whose
# contract is pure bookkeeping.  The allowlist is therefore whole strings:
# a new probe needs a new reviewed entry here, not just a new TOML line.
COMMAND_PROBE_ALLOWLIST = frozenset({"cargo clippy --version"})
FULL_EXTRA = (
    "defusedxml",
    "tree-sitter",
    "tree-sitter-language-pack",
    "bandit",
    "Pillow",
    "PyYAML",
)


@dataclass(frozen=True)
class SkipEntry:
    """One reviewed expectation from the manifest."""

    key: str
    is_module: bool
    reason: str
    conditions: dict[str, str] = field(default_factory=dict)

    def matches(self, test_id: str) -> bool:
        if self.is_module:
            return test_id == self.key or test_id.startswith(self.key + ".")
        return test_id == self.key


@dataclass(frozen=True)
class SkipRecord:
    """One observed skip, in dotted pytest form."""

    test_id: str
    message: str


@dataclass(frozen=True)
class SkipReport:
    """Outcome of a manifest check, in both directions."""

    unexpected: tuple[SkipRecord, ...]
    stale: tuple[SkipEntry, ...]
    matched: int
    skipped_total: int
    expected_total: int

    @property
    def ok(self) -> bool:
        return not self.unexpected and not self.stale

    def render(self) -> str:
        lines = [
            f"skip manifest: {self.skipped_total} skip(s) observed, "
            f"{self.expected_total} entry condition(s) hold, {self.matched} matched"
        ]
        for record in self.unexpected:
            lines.append(f"  UNEXPECTED {record.test_id} — {record.message}")
        for entry in self.stale:
            lines.append(f"  STALE      {entry.key} — {entry.reason}")
        return "\n".join(lines)


def _validate_unknown_fields(index: int, raw: dict) -> None:
    unknown = set(raw) - ENTRY_FIELDS
    if unknown:
        raise ValueError(
            f"skip[{index}] has unknown field(s) {sorted(unknown)}: a misspelt condition "
            "would be dropped silently, and the entry would hold on a host it never described"
        )


def _validate_condition_values(index: int, raw: dict) -> None:
    for name, value in raw.items():
        if name in CONDITION_KEYS and not str(value).strip():
            raise ValueError(
                f"skip[{index}] ({name}) has an empty value: an empty condition is a wildcard"
            )


def _validate_platform(index: int, raw: dict) -> None:
    if "platform" in raw and str(raw["platform"]) not in PLATFORM_PREFIXES:
        raise ValueError(
            f"skip[{index}] platform {raw['platform']!r} is not one of "
            f"{sorted(PLATFORM_PREFIXES)}"
        )


def _validate_command(index: int, raw: dict) -> None:
    if "command" not in raw:
        return
    command = str(raw["command"])
    try:
        shlex.split(command, posix=os.name != "nt")
    except ValueError as exc:
        raise ValueError(
            f"skip[{index}] command {command!r} does not parse: {exc}"
        ) from exc
    if command not in COMMAND_PROBE_ALLOWLIST:
        raise ValueError(
            f"skip[{index}] command {command!r} is not in "
            f"COMMAND_PROBE_ALLOWLIST {sorted(COMMAND_PROBE_ALLOWLIST)}: "
            "the probe executes the full command string on every check "
            "run, including PR CI, so vocabulary widening (e.g. "
            "'cargo build') needs a reviewed allowlist entry, not just "
            "a manifest line"
        )


def _entry_keys(index: int, raw: dict) -> set[str]:
    keys = set(KEY_FIELDS & raw.keys())
    if len(keys) != 1:
        raise ValueError(
            f"skip[{index}] must define exactly one of {sorted(KEY_FIELDS)}, got {sorted(keys)}"
        )
    return keys


def _entry_conditions(raw: dict) -> dict[str, str]:
    return {
        name: str(value) for name, value in raw.items() if name in CONDITION_KEYS
    }


def _validate_has_condition(index: int, keys: set[str], conditions: dict[str, str]) -> None:
    if not conditions:
        raise ValueError(
            f"skip[{index}] ({sorted(keys)[0]}) has no condition: an entry that "
            "always holds would accept the skip on any host"
        )


def _validate_contradicting_conditions(index: int, conditions: dict[str, str]) -> None:
    if (
        "missing" in conditions
        and "present" in conditions
        and conditions["missing"] == conditions["present"]
    ):
        raise ValueError(
            f"skip[{index}] carries both missing={conditions['missing']!r} and "
            f"present={conditions['missing']!r}: the conditions contradict, so "
            "the entry can never hold and would pass every gate forever as "
            "dead weight"
        )


def _entry_reason(index: int, raw: dict) -> str:
    reason = str(raw.get("reason", "")).strip()
    if len(reason) < 20:
        raise ValueError(f"skip[{index}] needs a real reason, got {reason!r}")
    return reason


def _validate_module_key(index: int, key: str) -> None:
    if key.count(".") < 2:
        raise ValueError(
            f"skip[{index}] module {key!r} must name a module inside the package "
            "(at least pkg.sub.module): a package root covers every test below it"
        )
    module_file = Path(__file__).parents[3] / (key.replace(".", "/") + ".py")
    if not module_file.is_file():
        raise ValueError(
            f"skip[{index}] module {key!r} does not resolve to a file in the tree "
            f"({module_file}): a module key that names a package root covers every "
            "test below it, which is the wildcard this gate exists to stop"
        )


def _validated_entry(index: int, raw: dict) -> SkipEntry:
    _validate_unknown_fields(index, raw)
    _validate_condition_values(index, raw)
    _validate_platform(index, raw)
    _validate_command(index, raw)
    keys = _entry_keys(index, raw)
    conditions = _entry_conditions(raw)
    _validate_has_condition(index, keys, conditions)
    _validate_contradicting_conditions(index, conditions)
    reason = _entry_reason(index, raw)
    key = str(raw[next(iter(keys))])
    if "module" in keys:
        _validate_module_key(index, key)
    return SkipEntry(
        key=key,
        is_module="module" in keys,
        reason=reason,
        conditions=conditions,
    )


def load_manifest(path: Path) -> list[SkipEntry]:
    """Load and validate ``tools/ci/expected_skips.toml``.

    Every field an entry carries is either a key, a condition, or the reason:
    anything else is a misspelt condition that ``tomllib`` would hand over and
    this loader would drop, leaving an entry that holds on hosts it never
    described. The remaining checks close the three ways a condition can mean
    "everywhere": an empty value, a ``platform`` prefix that matches anything,
    and a ``module`` key that is not one real test module -- a package root,
    or a path that is not in the tree, covers tests it was never written for.
    """
    doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    return [
        _validated_entry(index, raw)
        for index, raw in enumerate(doc.get("skip", []))
    ]


def dist_installed(name: str) -> bool:
    try:
        importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def tool_installed(name: str) -> bool:
    return shutil.which(name) is not None


def env_flag_set(name: str) -> bool:
    import os

    return bool(os.environ.get(name))


_GRAMMAR_PROBE_ERRORS = (
    ImportError,
    OSError,
    ValueError,
    RuntimeError,
    LookupError,
)


def grammar_available(name: str) -> bool:
    try:
        import tree_sitter_language_pack as pack
    except _GRAMMAR_PROBE_ERRORS:
        return False
    getter = getattr(pack, "get_language", None)
    if getter is None:
        return False
    try:
        getter(name)
    except _GRAMMAR_PROBE_ERRORS:
        return False
    return True


def command_succeeds(command: str) -> bool:
    """True when ``command`` exits 0 -- the probe for tests that need a working tool, not just one on PATH.

    ``shutil.which`` answers the wrong question when a binary is a proxy whose
    payload is a separately-installed component: rustup puts ``cargo`` and even
    ``cargo-clippy`` on PATH regardless of whether the clippy component exists,
    so ``which`` finds it on the very host the skip exists for. Running the real
    invocation the test runs (``cargo clippy --version``) is the only probe that
    agrees with the test's own condition. Non-zero exit, a missing binary, or a
    hang all mean the test would skip, so all three probe False.
    """
    try:
        # ``cwd`` is a scratch dir, never the caller's tree: a probe must not
        # be able to write into whatever checkout happens to run the gate,
        # and the test-suite spawn guard rightly refuses in-tree Python
        # children.  Exit-code semantics are cwd-independent for probes.
        result = subprocess.run(
            shlex.split(command, posix=os.name != "nt"),
            capture_output=True,
            timeout=15,
            check=False,
            cwd=tempfile.gettempdir(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def detect_install_profile() -> str:
    """Return ``"full"`` when every ``.[full]`` distribution resolves, else ``"core"``."""
    return "full" if all(dist_installed(name) for name in FULL_EXTRA) else "core"


def load_gate_floors(path: Path) -> dict[str, int]:
    """Return ``{profile: minimum collected tests}`` from ``[gate]``.

    Read from the manifest rather than hardcoded, because the floor is a
    property of the suite at a point in time, and it must move in the same
    commit as the tests it counts.
    """
    doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    gate = doc.get("gate", {})
    floors: dict[str, int] = {}
    for profile in ("core", "full"):
        value = gate.get(f"min_collected_{profile}")
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value > 0
        ):
            floors[profile] = value
    return floors


def condition_holds(
    entry: SkipEntry,
    *,
    dist=dist_installed,
    tool=tool_installed,
    env=env_flag_set,
    grammar=grammar_available,
    command=command_succeeds,
    platform: str | None = None,
) -> bool:
    """True when the entry's condition is met on this host.

    Each key names a host probe and a polarity: ``missing``/``present`` are the
    two polarities of the distribution probe, the rest assert absence. ``present``
    exists for guards that skip *because* the extra is installed -- the degraded
    path a provisioned host cannot demonstrate. ``command`` asserts the real
    invocation FAILS, for skips gated on a working tool rather than its binary.

    Every probe is injectable so a test can describe a host that has the extra
    installed, or a Linux box with a shebang, without touching the real one.
    """
    platform = platform if platform is not None else sys.platform
    for name, value in entry.conditions.items():
        if name == "missing" and dist(value):
            return False
        if name == "present" and not dist(value):
            return False
        if name == "tool" and tool(value):
            return False
        if name == "env" and env(value):
            return False
        if name == "grammar" and grammar(value):
            return False
        if name == "command" and command(value):
            return False
        if name == "platform" and not platform.startswith(value):
            return False
    return True


def check(
    records: list[SkipRecord],
    entries: list[SkipEntry],
    *,
    holds=condition_holds,
) -> SkipReport:
    """Compare observed skips with the manifest in both directions."""
    expected = [entry for entry in entries if holds(entry)]
    matched_entries: set[int] = set()
    unexpected: list[SkipRecord] = []
    for record in records:
        matched = False
        for index, entry in enumerate(expected):
            if entry.matches(record.test_id):
                matched_entries.add(index)
                matched = True
        if not matched:
            unexpected.append(record)
    stale = [entry for index, entry in enumerate(expected) if index not in matched_entries]
    return SkipReport(
        unexpected=tuple(unexpected),
        stale=tuple(stale),
        matched=len(matched_entries),
        skipped_total=len(records),
        expected_total=len(expected),
    )


def read_junit_skips(path: Path) -> list[SkipRecord]:
    """Read every skipped testcase from a JUnit XML report."""
    root = ET.parse(str(path)).getroot()
    records: list[SkipRecord] = []
    for case in root.iter("testcase"):
        for skipped in case.findall("skipped"):
            classname = case.get("classname") or ""
            name = case.get("name") or ""
            records.append(
                SkipRecord(
                    test_id=f"{classname}.{name}" if classname else name,
                    message=(skipped.get("message") or "").strip(),
                )
            )
    return records


def read_junit_counts(path: Path) -> tuple[int, int, int]:
    """Return ``(collected, executed, skipped)`` from a JUnit XML report."""
    root = ET.parse(str(path)).getroot()
    collected = executed = skipped = 0
    for case in root.iter("testcase"):
        collected += 1
        if case.findall("skipped"):
            skipped += 1
        else:
            executed += 1
    return collected, executed, skipped


def format_suite_report(
    collected: int, executed: int, skipped: int, install_profile: str
) -> str:
    """Render the three numbers *with* the profile that produced them.

    ``"8168 passed, 384 skipped"`` is not a report: 371 of those 384 skips are
    install-related and vanish under ``.[full]``, so the same code produces a
    different number on a different host. The profile is therefore required.
    """
    if install_profile not in {"core", "full"}:
        raise ValueError(
            f"install_profile must be 'core' or 'full', got {install_profile!r}: a "
            "pass/skip count without its install profile is not a report"
        )
    return (
        f"{collected} collected / {executed} executed / {skipped} skipped "
        f"@ install profile: {install_profile}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a JUnit report against the skip manifest.")
    parser.add_argument("--check", metavar="JUNIT_XML", required=True)
    parser.add_argument(
        "--manifest",
        default=str(Path(__file__).resolve().parents[3] / "tools" / "ci" / "expected_skips.toml"),
    )
    parser.add_argument("--json", action="store_true", help="emit the report as JSON")
    args = parser.parse_args(argv)

    records = read_junit_skips(Path(args.check))
    entries = load_manifest(Path(args.manifest))
    report = check(records, entries)
    collected, executed, skipped = read_junit_counts(Path(args.check))
    profile = detect_install_profile()
    summary = format_suite_report(collected, executed, skipped, profile)

    floor = load_gate_floors(Path(args.manifest)).get(profile)
    if floor is None:
        print(
            f"skip manifest: {args.manifest} declares no min_collected_{profile}: "
            "a gate with no collection floor stays green when the suite is deselected",
            file=sys.stderr,
        )
        return 2
    below_floor = collected < floor
    ok = report.ok and not below_floor

    if args.json:
        print(
            json.dumps(
                {
                    "report": summary,
                    "ok": ok,
                    "unexpected": [record.test_id for record in report.unexpected],
                    "stale": [entry.key for entry in report.stale],
                    "matched": report.matched,
                    "expected_total": report.expected_total,
                    "skipped_total": report.skipped_total,
                    "min_collected": floor,
                    "below_floor": below_floor,
                },
                indent=2,
            )
        )
    else:
        print(summary)
        print(report.render())
        if below_floor:
            print(
                f"  UNDER FLOOR {collected} collected < {floor} expected for profile {profile!r}"
            )
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
