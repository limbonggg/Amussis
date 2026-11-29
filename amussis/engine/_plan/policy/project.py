"""Project policy — persistent project-specific rules for triage and review."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.discovery.paths import get_project_root
from amussis.base.prompt_text import fence_untrusted_stable, single_line
from amussis.engine._state.schema import utc_now


def _default_policy_path() -> Path:
    return get_project_root() / ".amussis" / "project_policy.json"


@dataclass(frozen=True)
class PolicyLoadResult:
    ok: bool
    policy: dict[str, Any]
    message: str = ""
    error_kind: str | None = None


def load_policy_result(path: Path | None = None) -> PolicyLoadResult:
    p = path or _default_policy_path()
    if not p.exists():
        return PolicyLoadResult(ok=True, policy={"rules": []})
    try:
        data = json.loads(p.read_text())
    except json.JSONDecodeError as exc:
        return PolicyLoadResult(
            ok=False,
            policy={"rules": []},
            message=str(exc),
            error_kind="policy_parse_error",
        )
    except OSError as exc:
        return PolicyLoadResult(
            ok=False,
            policy={"rules": []},
            message=str(exc),
            error_kind="policy_read_error",
        )
    if not isinstance(data, dict):
        return PolicyLoadResult(
            ok=False,
            policy={"rules": []},
            message="project policy is not a JSON object",
            error_kind="policy_invalid_shape",
        )
    data.setdefault("rules", [])
    if not isinstance(data.get("rules"), list):
        return PolicyLoadResult(
            ok=False,
            policy={"rules": []},
            message="project policy 'rules' must be a list",
            error_kind="policy_invalid_rules",
        )
    return PolicyLoadResult(ok=True, policy=data)


def load_policy(path: Path | None = None) -> dict[str, Any]:
    return load_policy_result(path).policy


def save_policy(policy: dict[str, Any], path: Path | None = None) -> None:
    p = path or _default_policy_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    safe_write_text(p, json.dumps(policy, indent=2) + "\n")


def add_rule(policy: dict[str, Any], text: str) -> int:
    """Add a rule, return its 1-based index."""
    rules = policy.setdefault("rules", [])
    rules.append({"text": text, "created_at": utc_now()})
    return len(rules)


def remove_rule(policy: dict[str, Any], index: int) -> str | None:
    """Remove a rule by 1-based index, return its text or None.

    The policy is persisted input, so a rule may not be a mapping and ``rules``
    may not be a list. Those shapes are read defensively rather than raising:
    the pop still happens when an entry exists, and an unreadable entry returns
    ``""`` -- "removed, nothing readable to report" -- so the caller's ``None``
    branch keeps meaning "there was no rule at that index".
    """
    rules = coerce_sequence(coerce_mapping(policy).get("rules"))
    if 1 <= index <= len(rules):
        text = coerce_mapping(rules.pop(index - 1)).get("text", "")
        return "" if text is None else str(text)
    return None


#: Fence origin for the policy rules. ``.amussis/project_policy.json`` lives
#: inside the scanned tree, so a rule's text is repository-controlled input --
#: not prompt structure -- even though the section heading around it is ours.
_POLICY_ORIGIN = "project_policy"

def _render_rule_text(rule: object) -> str:
    """Render one persisted rule as one line that cannot forge prompt structure.

    The rule is persisted input, so it is read defensively: it may not be a
    mapping and may have no ``text`` at all. ``single_line`` NFKC-normalises,
    drops invisible characters, escapes every line boundary and defangs
    fence-shaped tokens, so the text stays legible as data but cannot start a
    prompt line, open a section, or close the surrounding fence.
    """
    text = coerce_mapping(rule).get("text", "")
    return single_line("" if text is None else text)

def render_policy_block(policy: dict[str, Any]) -> str:
    """Render rules as a prompt section. Returns empty string if no rules.

    Every rule reaches a model prompt (review batches, the external launch
    prompt, triage sense), and the file it comes from is writable inside the
    scanned repository. The heading and the standing instructions are ours; the
    numbered rule lines are fenced as untrusted data with a content-derived
    nonce, so identical input still renders byte-identically.
    """
    rules = coerce_sequence(coerce_mapping(policy).get("rules"))
    if not rules:
        return ""
    body = "\n".join(
        f"{i}. {_render_rule_text(rule)}" for i, rule in enumerate(rules, 1)
    )
    return (
        "## Project Policy\n"
        "\n"
        "The following project-specific rules MUST be respected.\n"
        "Do NOT suggest or implement changes that violate these rules.\n"
        "Flag any action step or suggestion that would violate them.\n"
        "\n"
        f"{fence_untrusted_stable(body, origin=_POLICY_ORIGIN)}\n"
    )


__all__ = [
    "add_rule",
    "load_policy",
    "load_policy_result",
    "PolicyLoadResult",
    "remove_rule",
    "render_policy_block",
    "save_policy",
]
