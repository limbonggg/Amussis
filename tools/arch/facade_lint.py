"""Facade import-lint ratchet for amussis (PLAN-B §4 / §6 Phase 3).

A facade is legitimate only if it is the documented public path and a test
fails when an out-of-package module imports the private package. This tool
implements the second half as a *ratchet*: the current bypass set is recorded
in ``facade_baseline.json`` and may only shrink.

Usage:
    python facade_lint.py --report            # list current bypass sites
    python facade_lint.py --check             # ratchet check (exit 1 on growth)
    python facade_lint.py --write-baseline    # re-baseline (review the diff!)

Rules (PLAN-B §4):
  work_queue  : public facade amussis.engine.work_queue
                private pkg   amussis.engine._work_queue
                -> KEEP and make it the only public path (enforced)
  plan_*      : public facades amussis.engine.{plan_state,plan_ops,plan_triage}
                private pkg   amussis.engine._plan
                -> KEEP and enforce

Three units are reported, and conflating them was the bug this tool had:

  pair   one ``importer -> target`` symbol reference.  ``from x import a, b``
         produces three pairs (``x``, ``x.a``, ``x.b``).
  stmt   one import *statement*.  The example above is 1 stmt / 3 pairs, so a
         pair count is not a count of places to fix.
  files  distinct importing files.  A file that bypasses two rules counts once
         here but twice in the rule-file total.

Read-only apart from --write-baseline. Pure `ast`, never imports amussis.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import TypedDict

from repo_root import repo_root

REPO = repo_root(__file__)
PKG = REPO / "amussis"
BASELINE = Path(__file__).with_name("facade_baseline.json")
EXCLUDE_DIRS = {"tests", "data", "__pycache__"}

# (name, private package prefix, public facade modules)
RULES: list[dict[str, object]] = [
    {
        "name": "work_queue",
        "private": "amussis.engine._work_queue",
        "facades": ["amussis.engine.work_queue"],
    },
    {
        "name": "plan",
        "private": "amussis.engine._plan",
        "facades": [
            "amussis.engine.plan_state",
            "amussis.engine.plan_ops",
            "amussis.engine.plan_triage",
        ],
        # ``_plan/lifecycle`` is the new shared home for phase derivation
        # (PLAN-B §5), not an implementation detail behind a plan_* facade.
        # Importing it directly is the intended usage.
        #
        # These thirteen triage modules are the deliberately-public domain modules
        # created by the PLAN-B §1.4 relocation; app command adapters are intended
        # consumers. Exact paths keep every other ``_plan`` bypass ratcheted.
        "exempt": [
            "amussis.engine._plan.lifecycle",
            "amussis.engine._plan.triage.plan_state_access",
            "amussis.engine._plan.triage.review_coverage",
            "amussis.engine._plan.triage.observe_batches",
            "amussis.engine._plan.triage.stage_queue",
            "amussis.engine._plan.triage.stages.records",
            "amussis.engine._plan.triage.stages.evidence_parsing",
            "amussis.engine._plan.triage.stages.helpers",
            "amussis.engine._plan.triage.validation.reflect_accounting",
            "amussis.engine._plan.triage.validation.backlog_decisions",
            "amussis.engine._plan.triage.validation.enrich_checks",
            "amussis.engine._plan.triage.validation.enrich_quality",
            "amussis.engine._plan.triage.validation.organize_policy",
            # Wave 60 decision cores: the completion/confirm decisions live in
            # the engine, the app shells only render them, so app command
            # adapters are the intended consumers of these modules too.
            "amussis.engine._plan.triage.validation.decision_messages",
            "amussis.engine._plan.triage.validation.completion_decisions",
            "amussis.engine._plan.triage.validation.stage_decisions",
        ],
    },
]


def iter_source_files(root: Path = PKG) -> list[Path]:
    if not root.is_dir():
        raise SystemExit(f"facade_lint: package root {root} is missing")
    out = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        out.append(path)
    if not out:
        raise SystemExit(
            f"facade_lint: no Python files under {root}; refusing an empty ratchet scan"
        )
    return sorted(out)


def module_name(path: Path) -> str:
    parts = list(path.relative_to(REPO).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _absolute_base(node: ast.ImportFrom, me: str, is_package: bool) -> str:
    if not node.level:
        return node.module or ""
    parts = me.split(".")
    pkg_parts = parts if is_package else parts[:-1]
    keep = len(pkg_parts) - (node.level - 1)
    if keep <= 0:
        return node.module or ""
    base = ".".join(pkg_parts[:keep])
    return f"{base}.{node.module}" if node.module else base


def import_statements(path: Path) -> list[ast.Import | ast.ImportFrom]:
    """Every import statement in ``path``: module scope, nested, TYPE_CHECKING."""
    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(src, filename=str(path))
    except SyntaxError:
        return []
    return [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]


def _targets(node: ast.Import | ast.ImportFrom, me: str, is_package: bool) -> list[str]:
    """Absolute module names a single statement refers to (base + each alias)."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    base = _absolute_base(node, me, is_package)
    if not base:
        return []
    out = [f"{base}.{alias.name}" for alias in node.names if alias.name != "*"]
    out.append(base)
    return out


def _matches(target: str, prefix: str, exempt: tuple[str, ...]) -> bool:
    if target != prefix and not target.startswith(prefix + "."):
        return False
    return not any(target == e or target.startswith(e + ".") for e in exempt)


class RuleMetrics(TypedDict):
    """Bypass detail for one rule.

    ``pairs`` is one entry per ``importer -> target`` symbol reference,
    ``stmts`` counts import statements, ``files`` distinct importing files.
    """

    pairs: set[str]
    stmts: int
    files: set[str]


def _bucket() -> RuleMetrics:
    return RuleMetrics(pairs=set(), stmts=0, files=set())


def collect_metrics() -> dict[str, RuleMetrics]:
    """Per-rule bypass detail: pairs, statements, files.

    ``stmts`` counts statements that yield at least one bypass pair, so a
    multi-alias import is one statement and several pairs.
    """
    out: dict[str, RuleMetrics] = {str(rule["name"]): _bucket() for rule in RULES}
    for path in iter_source_files():
        me = module_name(path)
        statements = import_statements(path)
        if not statements:
            continue
        is_package = path.name == "__init__.py"
        for rule in RULES:
            name = str(rule["name"])
            private = str(rule["private"])
            if me == private or me.startswith(private + "."):
                continue  # inside the private package: legitimate
            facades = tuple(str(f) for f in rule["facades"])  # type: ignore[union-attr]
            if me in facades:
                continue  # the facade itself
            exempt = tuple(rule.get("exempt", ()))  # type: ignore[arg-type]
            if any(me == e or me.startswith(e + ".") for e in exempt):
                continue  # deliberately-public subpackage
            bucket = out[name]
            for node in statements:
                hit = False
                for target in _targets(node, me, is_package):
                    if _matches(target, private, exempt):
                        bucket["pairs"].add(f"{me} -> {target}")
                        hit = True
                if hit:
                    bucket["stmts"] += 1
                    bucket["files"].add(str(path))
    return out


def collect(metrics: dict[str, RuleMetrics] | None = None) -> dict[str, list[str]]:
    """Return {ratcheted rule_name: sorted list of 'importer -> target'}."""
    resolved = collect_metrics() if metrics is None else metrics
    out: dict[str, list[str]] = {}
    for rule in RULES:
        if rule.get("deprecated"):
            continue  # reported for visibility, never ratcheted
        name = str(rule["name"])
        out[name] = sorted(resolved[name]["pairs"])
    return out


def _totals(
    metrics: dict[str, RuleMetrics], rules: list[dict[str, object]]
) -> tuple[int, int, int, int]:
    """(pairs, stmts, distinct files, rule-file incidences)."""
    pairs = stmts = rule_file = 0
    files: set[str] = set()
    for rule in rules:
        m = metrics[str(rule["name"])]
        pairs += len(m["pairs"])
        stmts += m["stmts"]
        files |= m["files"]
        rule_file += len(m["files"])
    return pairs, stmts, len(files), rule_file


def load_baseline() -> dict[str, list[str]]:
    if not BASELINE.exists():
        return {}
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    args = ap.parse_args(argv)

    metrics = collect_metrics()
    current = collect(metrics)

    if args.write_baseline:
        BASELINE.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {BASELINE}")
        for name, sites in current.items():
            print(f"  {name}: {len(sites)} baseline bypass sites")
        return 0

    ratcheted = [r for r in RULES if not r.get("deprecated")]

    if args.report or not args.check:
        pairs, stmts, files, rule_file = _totals(metrics, ratcheted)
        print(
            f"TOTAL {pairs} pairs / {stmts} stmts / {files} files "
            f"({rule_file} rule-file incidences)"
        )
        print("  pair  one 'importer -> target' symbol reference")
        print("  stmt  one import statement; 'from x import a, b' is 1 stmt, 3 pairs")
        print("  files distinct files; a file bypassing two rules counts once here")
        for rule in ratcheted:
            name = str(rule["name"])
            m = metrics[name]
            print(
                f"\n[{name}] private={rule['private']}  pairs={len(m['pairs'])}  "
                f"stmts={m['stmts']}  files={len(m['files'])}"
            )
            for site in sorted(m["pairs"]):
                print(f"  {site}")
        return 0

    baseline = load_baseline()
    failures = 0
    for name, sites in current.items():
        allowed = set(baseline.get(name, []))
        now = set(sites)
        added = sorted(now - allowed)
        removed = sorted(allowed - now)
        print(f"[{name}] current={len(now)} baseline={len(allowed)}")
        if removed:
            print(f"  ratchet may tighten by {len(removed)} (update the baseline):")
            for s in removed[:10]:
                print(f"    - {s}")
        if added:
            failures += len(added)
            print(f"  NEW BYPASS SITES ({len(added)}) — import the public facade instead:")
            for s in added:
                print(f"    + {s}")

    if failures:
        parts = [f"{failures} new facade bypass site(s)"]
        print("\nFAIL: " + "; ".join(parts))
        return 1
    print("\nOK: no new facade bypass sites")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
