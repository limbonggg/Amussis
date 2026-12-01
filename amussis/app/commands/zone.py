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

from amussis.base.exception_sets import CommandError, EXIT_USAGE

from .zone_impl.mutate import zone_adopt, zone_clear, zone_set
from .zone_impl.show import zone_show


def cmd_zone(args: argparse.Namespace) -> None:
    """Handle zone subcommands: show, set, clear, adopt."""
    action = getattr(args, "zone_action", None)
    if action in (None, "show"):
        zone_show(args)
    elif action == "set":
        zone_set(args)
    elif action == "clear":
        zone_clear(args)
    elif action == "adopt":
        zone_adopt(args)
    else:
        raise CommandError(
            "Usage: amussis zone {show|set|clear|adopt}",
            exit_code=EXIT_USAGE,
        )
