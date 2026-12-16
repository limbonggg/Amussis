"""Attestation-gated operator-lever census for ``config set``.

Split out of :mod:`amussis.app.commands.config` so the census can
grow without the command module following it past its size ratchet.
``config.py`` re-exports both names, so the gate table keeps one
identity wherever it is imported from.
"""

from __future__ import annotations

from dataclasses import dataclass

@dataclass(frozen=True)
class _LeverGate:
    key: str
    label: str
    headline: str
    effect: str
    takes_pattern: bool
_OPERATOR_LEVER_GATES: dict[str, _LeverGate] = {
    gate.key: gate
    for gate in (
        _LeverGate(
            key="exclude",
            label="Exclude",
            headline="Added exclude pattern: {value}",
            effect=(
                "{affected} matching open issue(s) drop out of scope on the "
                "next scan; their records stay in the state until then."
            ),
            takes_pattern=True,
        ),
        _LeverGate(
            key="target_strict_score",
            label="Target strict score",
            headline="Set target_strict_score = {stored} (operator scope)",
            effect=(
                "Every scan this user runs is measured against {stored} from "
                "now on: it is the north-star target and the subjective gate, "
                "so a lower number makes the published score look like it "
                "meets the target. Nothing is re-measured until the next scan."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="certification_policy",
            label="Certification policy",
            headline="Set certification_policy = {stored} (operator scope)",
            effect=(
                "Every status, next and check invocation this user runs uses "
                "{stored} as its certification gate: certified requires "
                "complete mechanical and verified subjective evidence; "
                "mechanical-only moves subjective evidence gaps to advisory. "
                "Nothing is re-measured until the next scan."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="badge_path",
            label="Badge path",
            headline="Set badge_path = {stored} (operator scope)",
            effect=(
                "Every scan this user runs writes its scorecard image here "
                "instead, so this path decides where the tool writes on this "
                "machine."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="bandit_skip_tests",
            label="Bandit skip tests",
            headline="Added bandit skip test: {value} (operator scope)",
            effect=(
                "Bandit test {value} is skipped on every scan this user runs: "
                "findings it would produce are never reported, so the security "
                "score no longer charges them."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="large_files_threshold",
            label="Large files threshold",
            headline="Set large_files_threshold = {stored} (operator scope)",
            effect=(
                "This threshold decides which files count as large on every "
                "scan this user runs: a higher number narrows what is "
                "reported, so large-file findings the language default would "
                "produce are never reported and the structural score no "
                "longer charges them (0 restores the language default). "
                "Nothing is re-measured until the next scan."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="props_threshold",
            label="Props threshold",
            headline="Set props_threshold = {stored} (operator scope)",
            effect=(
                "This threshold decides which interfaces count as bloated on "
                "every scan this user runs: a higher number narrows what is "
                "reported, so bloated-interface findings the default of 14 "
                "would produce are never reported and the structural score "
                "no longer charges them (0 restores the default). Nothing is "
                "re-measured until the next scan."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="allow_jscpd_npx",
            label="Allow jscpd npx",
            headline="Set allow_jscpd_npx = {stored} (operator scope)",
            effect=(
                "Every scan this user runs may fall back to the pinned npx "
                "jscpd when no installed jscpd resolves: the fallback stays "
                "off unless an operator sets this deliberately, and a "
                "repository can never turn it on for them."
            ),
            takes_pattern=False,
        ),
    )
}

__all__ = [
    "_OPERATOR_LEVER_GATES",
    "_LeverGate",
]
