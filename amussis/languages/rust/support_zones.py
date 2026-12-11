"""Rust zone rules as a leaf module.

Extracted from the package ``__init__``: importing the rules *from the
package* inside another rust submodule (e.g. ``tools_messages``) records an
edge to ``amussis.languages.rust`` itself, and the package imports back
through ``phases``/``tools`` — a runtime cycle. This module imports nothing
inside the plugin, so every consumer can depend on it acyclically.
"""

from __future__ import annotations

from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule

RUST_ZONE_RULES = [
    ZoneRule(Zone.PRODUCTION, ["/src/bin/"]),
    ZoneRule(
        Zone.TEST,
        ["/tests/", "*_tests/*", "tests.rs", "test.rs", "_tests.rs", "test_"],
    ),
    ZoneRule(Zone.SCRIPT, ["/examples/", "/benches/", "/fuzz/", "build.rs"]),
    ZoneRule(Zone.CONFIG, ["Cargo.toml", "Cargo.lock", "/.cargo/"]),
] + COMMON_ZONE_RULES
