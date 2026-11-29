"""Dead exports detection via Knip."""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from amussis.base.discovery.file_paths import rel
from amussis.base.exception_sets import CommandError
from amussis.base.output.fallbacks import warn_best_effort
from amussis.base.output.terminal import colorize, print_table
from amussis.languages.typescript.detectors.knip_adapter import (
    KnipRunStatus,
    detect_with_knip_status,
)

class DeadExportsResult(tuple):
    """``(entries, total_exports)`` that also carries the Knip run status.

    A tuple subclass rather than a new signature or a dataclass, because every
    caller already unpacks two values — ``entries, total = detect_dead_exports(p)``
    — and tests monkeypatch a plain 2-tuple over this function. Those keep
    working: tuple equality is by value, and ``getattr(plain_tuple, "status",
    None)`` is ``None``, which ``phase_exports`` reads as "this run reported no
    coverage to record".

    ``status`` is ``None`` only for such a patched return; a real call always
    sets it, including ``ok``.
    """

    status: KnipRunStatus | None

    def __new__(
        cls,
        entries: list[dict],
        total_exports: int,
        status: KnipRunStatus | None = None,
    ) -> "DeadExportsResult":
        # A tuple subclass cannot declare __slots__ (CPython rejects nonempty
        # __slots__ for variable-length bases), so `status` lives in the
        # instance __dict__ this class gets by default.
        obj = super().__new__(cls, (entries, total_exports))
        obj.status = status
        return obj

def detect_dead_exports(path: Path) -> DeadExportsResult:
    """Return ``(dead_export_entries, total_exports)`` plus the Knip run status.

    Stays tolerant of a missing Knip: ``phase_exports`` runs this inside a scan
    that must not die because the tool is absent. It still says so out loud,
    because the phase log would otherwise read "0 instances → 0 issues" as if
    the tree had been measured (the same warning ``jscpd_adapter`` emits when
    duplication detection is skipped). ``cmd_exports`` uses
    :func:`detect_dead_exports_checked` to refuse instead.

    The return is a :class:`DeadExportsResult` so the status survives the
    two-tuple unpack every caller and test already uses; see that class.
    """
    entries, status = detect_with_knip_status(path)
    if entries is None:
        warn_best_effort(f"Dead export detection skipped: {status.refusal_reason()}")
        return DeadExportsResult([], 0, status)
    return DeadExportsResult(entries, len(entries), status)

def detect_dead_exports_checked(path: Path) -> tuple[list[dict], int, str | None]:
    """Return ``(entries, total_exports, reason)``.

    ``reason`` is ``None`` whenever Knip actually ran — including when it ran
    and found nothing, because a genuine clean result is not a failure.
    """
    entries, status = detect_with_knip_status(path)
    if entries is None:
        return [], 0, status.refusal_reason()
    return entries, len(entries), None

def cmd_exports(args: argparse.Namespace) -> None:
    print(colorize("Scanning exports via Knip...", "dim"), file=sys.stderr)
    entries, _, reason = detect_dead_exports_checked(Path(args.path))
    if reason is not None:
        # Printing "No dead exports found." here read as a clean tree when Knip
        # had never run. The scan keeps the tolerant return; only the explicit
        # `detect` command refuses.
        raise CommandError(
            f"`detect exports` could not check this tree: {reason}.\n"
            "  This is NOT a clean result."
        )
    if args.json:
        print(json.dumps({"count": len(entries), "entries": entries}, indent=2))
        return

    if not entries:
        print(colorize("No dead exports found.", "green"))
        return

    by_file: dict[str, list] = defaultdict(list)
    for e in entries:
        by_file[e["file"]].append(e)

    print(colorize(f"\nDead exports: {len(entries)} across {len(by_file)} files\n", "bold"))

    sorted_files = sorted(by_file.items(), key=lambda x: -len(x[1]))
    rows = []
    for filepath, file_entries in sorted_files[: args.top]:
        names = ", ".join(e["name"] for e in file_entries[:5])
        if len(file_entries) > 5:
            names += f", ... (+{len(file_entries) - 5})"
        rows.append([rel(filepath), str(len(file_entries)), names])
    print_table(["File", "Count", "Exports"], rows, [55, 6, 50])
