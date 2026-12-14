"""Facade import-lint ratchet for amussis.

A facade is legitimate only if it is the documented public path and a test
fails when an out-of-package module imports the private package. This tool
implements the second half as a *ratchet*: the current bypass set is recorded
in ``facade_baseline.json`` and may only shrink.

Usage:
    python facade_lint.py --report            # list current bypass sites
    python facade_lint.py --check             # ratchet check (exit 1 on growth)
    python facade_lint.py --write-baseline    # re-baseline (review the diff!)

Rules:
  work_queue  : public facade amussis.engine.work_queue
                private pkg   amussis.engine._work_queue
                -> KEEP and make it the only public path (enforced)
  concerns  : public facade amussis.engine.concerns
              private pkg   amussis.engine._concerns
              -> KEEP and make it the only public path (enforced)
  plan_*      : public facades amussis.engine.{plan_state,plan_ops,plan_triage}
                private pkg   amussis.engine._plan
                -> KEEP and enforce
  state       : public facades amussis.{state,state_ops,state_io,
                state_scoring,state_score_snapshot}
                private pkg   amussis.engine._state
                -> KEEP and enforce
  scoring     : public facades amussis.state_scoring,
                amussis.engine.{state_api,potential_api}
                private pkg   amussis.engine._scoring
                -> KEEP and enforce
  framework   : public facade amussis.languages.framework
                private pkg   amussis.languages._framework
                -> KEEP and enforce; language plugins (L3) and the
                framework package itself are the sanctioned direct
                consumers, everything above L3 goes through the facade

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

RULES: list[dict[str, object]] = [
    {
        "name": "work_queue",
        "private": "amussis.engine._work_queue",
        "facades": ["amussis.engine.work_queue"],
    },
    {
        "name": "concerns",
        "private": "amussis.engine._concerns",
        "facades": ["amussis.engine.concerns"],
    },
    {
        "name": "plan",
        "private": "amussis.engine._plan",
        "facades": [
            "amussis.engine.plan_state",
            "amussis.engine.plan_ops",
            "amussis.engine.plan_triage",
        ],
        "exempt": [
            "amussis.engine._plan.lifecycle",
        ],
    },
    {
        "name": "state",
        "private": "amussis.engine._state",
        "facades": [
            "amussis.state",
            "amussis.state_ops",
            "amussis.state_io",
            "amussis.state_scoring",
            "amussis.state_score_snapshot",
            "amussis.engine.state_api",
        ],
    },
    {
        "name": "scoring",
        "private": "amussis.engine._scoring",
        "facades": [
            "amussis.state_scoring",
            "amussis.engine.state_api",
            "amussis.engine.potential_api",
        ],
    },
    {
        "name": "framework",
        "private": "amussis.languages._framework",
        "facades": ["amussis.languages.framework"],
        # L3 plugins build on the framework directly by design; the facade
        # is the door for layers above the plugins (app/engine/intelligence).
        "exempt": [
            "amussis.languages.bash",
            "amussis.languages.clojure",
            "amussis.languages.csharp",
            "amussis.languages.cxx",
            "amussis.languages.dart",
            "amussis.languages.elixir",
            "amussis.languages.erlang",
            "amussis.languages.fsharp",
            "amussis.languages.gdscript",
            "amussis.languages.go",
            "amussis.languages.haskell",
            "amussis.languages.java",
            "amussis.languages.javascript",
            "amussis.languages.julia",
            "amussis.languages.kotlin",
            "amussis.languages.lua",
            "amussis.languages.luau",
            "amussis.languages.nim",
            "amussis.languages.ocaml",
            "amussis.languages.perl",
            "amussis.languages.php",
            "amussis.languages.powershell",
            "amussis.languages.python",
            "amussis.languages.r",
            "amussis.languages.ruby",
            "amussis.languages.rust",
            "amussis.languages.scala",
            "amussis.languages.scss",
            "amussis.languages.swift",
            "amussis.languages.typescript",
            "amussis.languages.zig",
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


def _dynamic_import_targets(tree: ast.Module) -> list[str]:
    """String-literal module names passed to dynamic import calls.

    R2: ``importlib.import_module("amussis.engine._state...")`` and
    ``__import__("...")`` were invisible to the AST-import walk -- a bypass
    that never appears in the baseline while the ceiling still passes.
    Only literal first arguments are judged (a computed name is not a
    ratchetable site; it is also not this rule's problem to solve).
    """
    targets: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        is_dynamic = (
            (isinstance(func, ast.Name) and func.id == "__import__")
            or (isinstance(func, ast.Attribute) and func.attr == "import_module")
        )
        if not is_dynamic:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            targets.append(first.value)
    return targets


def _parse_file(path: Path) -> ast.Module | None:
    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        return ast.parse(src, filename=str(path))
    except SyntaxError:
        return None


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
        tree = _parse_file(path)
        dynamic_targets = _dynamic_import_targets(tree) if tree is not None else []
        if not statements and not dynamic_targets:
            continue
        is_package = path.name == "__init__.py"
        for rule in RULES:
            name = str(rule["name"])
            private = str(rule["private"])
            if me == private or me.startswith(private + "."):
                continue
            facades = tuple(str(f) for f in rule["facades"])  # type: ignore[union-attr]
            if me in facades:
                continue
            exempt = tuple(rule.get("exempt", ()))  # type: ignore[arg-type]
            if any(me == e or me.startswith(e + ".") for e in exempt):
                continue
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
            for target in dynamic_targets:
                if _matches(target, private, exempt):
                    bucket["pairs"].add(f"{me} -> {target}")
                    bucket["stmts"] += 1
                    bucket["files"].add(str(path))
    return out


def collect(metrics: dict[str, RuleMetrics] | None = None) -> dict[str, list[str]]:
    """Return {ratcheted rule_name: sorted list of 'importer -> target'}."""
    resolved = collect_metrics() if metrics is None else metrics
    out: dict[str, list[str]] = {}
    for rule in RULES:
        if rule.get("deprecated"):
            continue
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
