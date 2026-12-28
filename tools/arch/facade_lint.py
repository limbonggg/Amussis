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
from typing import NotRequired, TypedDict

from repo_root import repo_root
from source_scan import (
    absolute_base as _absolute_base,
    iter_source_files as _scan_source_files,
    module_name as _module_name,
    parse_file as _parse_file,
)

REPO = repo_root(__file__)
PKG = REPO / "amussis"
BASELINE = Path(__file__).with_name("facade_baseline.json")
EXCLUDE_DIRS = {"tests", "data", "__pycache__"}

class Rule(TypedDict):
    name: str
    private: str
    facades: list[str]
    exempt: NotRequired[list[str]]
    deprecated: NotRequired[bool]


RULES: list[Rule] = [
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
    return _scan_source_files(
        root,
        exclude_dirs=frozenset(EXCLUDE_DIRS),
        tool_name="facade_lint",
        empty_refusal="refusing an empty ratchet scan",
    )


def module_name(path: Path) -> str:
    return _module_name(path, REPO)


def _import_statements_from_tree(
    tree: ast.Module,
) -> list[ast.Import | ast.ImportFrom]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]


def import_statements(path: Path) -> list[ast.Import | ast.ImportFrom]:
    """Every import statement in ``path``: module scope, nested, TYPE_CHECKING."""
    tree = _parse_file(path)
    if tree is None:
        return []
    return _import_statements_from_tree(tree)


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


def _is_dynamic_import_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "__import__"
    if isinstance(func, ast.Attribute):
        return func.attr == "import_module"
    return False


def _string_literal_argument(node: ast.Call) -> str | None:
    if not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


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
        if not isinstance(node, ast.Call):
            continue
        if not _is_dynamic_import_call(node):
            continue
        literal = _string_literal_argument(node)
        if literal is not None:
            targets.append(literal)
    return targets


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


def _is_own_or_submodule(me: str, prefix: str) -> bool:
    return me == prefix or me.startswith(prefix + ".")


def _in_prefixes(me: str, prefixes: tuple[str, ...]) -> bool:
    return any(_is_own_or_submodule(me, prefix) for prefix in prefixes)


def _rule_applies(me: str, rule: Rule) -> bool:
    private = rule["private"]
    if _is_own_or_submodule(me, private):
        return False
    facades = tuple(rule["facades"])
    if me in facades:
        return False
    exempt = tuple(rule.get("exempt", ()))
    return not _in_prefixes(me, exempt)


def _record_import_statement(
    bucket: RuleMetrics,
    me: str,
    path: Path,
    node: ast.Import | ast.ImportFrom,
    is_package: bool,
    private: str,
    exempt: tuple[str, ...],
) -> None:
    hit = False
    for target in _targets(node, me, is_package):
        if _matches(target, private, exempt):
            bucket["pairs"].add(f"{me} -> {target}")
            hit = True
    if hit:
        bucket["stmts"] += 1
        bucket["files"].add(str(path))


def _record_dynamic_targets(
    bucket: RuleMetrics,
    me: str,
    path: Path,
    dynamic_targets: list[str],
    private: str,
    exempt: tuple[str, ...],
) -> None:
    for target in dynamic_targets:
        if _matches(target, private, exempt):
            bucket["pairs"].add(f"{me} -> {target}")
            bucket["stmts"] += 1
            bucket["files"].add(str(path))


def _collect_file_metrics(out: dict[str, RuleMetrics], path: Path) -> None:
    me = module_name(path)
    tree = _parse_file(path)
    if tree is None:
        return
    statements = _import_statements_from_tree(tree)
    dynamic_targets = _dynamic_import_targets(tree)
    if not statements and not dynamic_targets:
        return
    is_package = path.name == "__init__.py"
    for rule in RULES:
        if not _rule_applies(me, rule):
            continue
        name = rule["name"]
        private = rule["private"]
        exempt = tuple(rule.get("exempt", ()))
        bucket = out[name]
        for node in statements:
            _record_import_statement(
                bucket, me, path, node, is_package, private, exempt
            )
        _record_dynamic_targets(
            bucket, me, path, dynamic_targets, private, exempt
        )


def collect_metrics() -> dict[str, RuleMetrics]:
    """Per-rule bypass detail: pairs, statements, files.

    ``stmts`` counts statements that yield at least one bypass pair, so a
    multi-alias import is one statement and several pairs.
    """
    out: dict[str, RuleMetrics] = {rule["name"]: _bucket() for rule in RULES}
    for path in iter_source_files():
        _collect_file_metrics(out, path)
    return out


def collect(metrics: dict[str, RuleMetrics] | None = None) -> dict[str, list[str]]:
    """Return {ratcheted rule_name: sorted list of 'importer -> target'}."""
    resolved = collect_metrics() if metrics is None else metrics
    out: dict[str, list[str]] = {}
    for rule in RULES:
        if rule.get("deprecated"):
            continue
        name = rule["name"]
        out[name] = sorted(resolved[name]["pairs"])
    return out


def _totals(
    metrics: dict[str, RuleMetrics], rules: list[Rule]
) -> tuple[int, int, int, int]:
    """(pairs, stmts, distinct files, rule-file incidences)."""
    pairs = stmts = rule_file = 0
    files: set[str] = set()
    for rule in rules:
        m = metrics[rule["name"]]
        pairs += len(m["pairs"])
        stmts += m["stmts"]
        files |= m["files"]
        rule_file += len(m["files"])
    return pairs, stmts, len(files), rule_file


def load_baseline() -> dict[str, list[str]]:
    if not BASELINE.exists():
        return {}
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def _write_baseline(current: dict[str, list[str]]) -> int:
    BASELINE.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {BASELINE}")
    for name, sites in current.items():
        print(f"  {name}: {len(sites)} baseline bypass sites")
    return 0


def _print_rule_report(
    metrics: dict[str, RuleMetrics], rule: Rule
) -> None:
    name = rule["name"]
    m = metrics[name]
    print(
        f"\n[{name}] private={rule['private']}  pairs={len(m['pairs'])}  "
        f"stmts={m['stmts']}  files={len(m['files'])}"
    )
    for site in sorted(m["pairs"]):
        print(f"  {site}")


def _print_report(
    metrics: dict[str, RuleMetrics], ratcheted: list[Rule]
) -> int:
    pairs, stmts, files, rule_file = _totals(metrics, ratcheted)
    print(
        f"TOTAL {pairs} pairs / {stmts} stmts / {files} files "
        f"({rule_file} rule-file incidences)"
    )
    print("  pair  one 'importer -> target' symbol reference")
    print("  stmt  one import statement; 'from x import a, b' is 1 stmt, 3 pairs")
    print("  files distinct files; a file bypassing two rules counts once here")
    for rule in ratcheted:
        _print_rule_report(metrics, rule)
    return 0


def _report_rule_drift(
    name: str, sites: list[str], allowed: set[str]
) -> int:
    now = set(sites)
    added = sorted(now - allowed)
    removed = sorted(allowed - now)
    print(f"[{name}] current={len(now)} baseline={len(allowed)}")
    if removed:
        print(f"  ratchet may tighten by {len(removed)} (update the baseline):")
        for s in removed[:10]:
            print(f"    - {s}")
    if added:
        print(f"  NEW BYPASS SITES ({len(added)}) — import the public facade instead:")
        for s in added:
            print(f"    + {s}")
    return len(added)


def _check_baseline(current: dict[str, list[str]]) -> int:
    baseline = load_baseline()
    failures = 0
    for name, sites in current.items():
        failures += _report_rule_drift(name, sites, set(baseline.get(name, [])))
    if failures:
        print(f"\nFAIL: {failures} new facade bypass site(s)")
        return 1
    print("\nOK: no new facade bypass sites")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    args = ap.parse_args(argv)

    metrics = collect_metrics()
    current = collect(metrics)
    if args.write_baseline:
        return _write_baseline(current)
    ratcheted = [r for r in RULES if not r.get("deprecated")]
    if args.report or not args.check:
        return _print_report(metrics, ratcheted)
    return _check_baseline(current)


if __name__ == "__main__":
    raise SystemExit(main())
