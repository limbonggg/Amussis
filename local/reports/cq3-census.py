"""AST census of dead exports in amussis/engine + amussis/base.

Definitions
-----------
- Defining module: a .py file under amussis/engine/ or amussis/base/.
- Public name: top-level function/class/assignment/async-func whose name does
  not start with '_' , PLUS names listed in module __all__ (if __all__ exists,
  it is the export surface; names defined at top level but absent from a
  non-empty __all__ are NOT counted as exports -- but we record them as
  'non-__all__ public defs' separately for the appendix count).
  Exception: modules without __all__ export all non-underscore top-level names.
- Consumer: any .py file under the repo root amussis/ EXCLUDING .amussis cache
  / pycache, PLUS tools/arch/*.py (outside amussis/ but a real consumer).
  Partition: production (amussis/ minus amussis/tests/, minus languages/*/tests,
  minus tools) vs test (amussis/tests/, languages/*/tests/, tools/arch/test_*.py
  + conftest). Defining module itself never counts.
- A name is USED externally if any consumer file, outside the defining module,
  does one of:
    * `from <defining-module> import <name>` (incl. aliased as/unaliased),
    * `from <module>` where module is a package and name is a submodule
      (package-attribute use handled via module graph),
    * `import <defining-module>` / `import <parent.pkg>` followed by attribute
      access chain resolving to the name (e.g. `import amussis.base.enums`
      then `enums.Foo`, or `from amussis.base import enums` then `enums.Foo`,
      or `import amussis.state_io` then `state_io.load_state`),
    * facade re-export: if defining module M's name N is imported by module F
      into F's namespace and F lists N in F.__all__ (or F is a package whose
      submodule re-exports), then N counts as used iff F itself is imported
      by any consumer (with N or via star), OR F's __all__ membership is
      itself consumed... -- resolved transitively: build re-export edges
      M.N -> F.N, then mark F.N live if F is imported anywhere (production or
      test, partitioned). Additionally handle `X as X` re-export idiom and
      plain assignment `N = _mod.N`.
    * star import `from M import *`: marks all of M.__all__ (or all public
      names if no __all__) as used by that file, partitioned prod/test.
    * lazy __getattr__ (PEP 562): names listed in a module that defines
      __getattr__ cannot be resolved statically -> consumers importing them
      from that module still count via from-import detection (static text of
      import statement), so no special handling needed for the import side.
      Defining side: a name only returned via __getattr__ dict is not a
      top-level def; flagged as dynamic-export modules in appendix.
    * getattr(module, "name") / importlib: string-literal getattr on an
      imported module alias counts as use (conservative). Recorded separately.
- Confidence: high = zero external importers in production AND tests.
  medium = zero production importers, >=1 test importer.
  Names with zero importers but referenced via string/getattr/dynamic paths
  are downgraded to medium with note.
LOC burden: number of physical lines spanned by the defining statement
(def line to end line) from AST. For assignments, the assignment statement.
For __all__-only re-exports in facades (name imported, not defined), LOC=0
and flagged facade-reexport.
"""
import ast, json, collections, pathlib, sys

ROOT = pathlib.Path("/home/viclatez/w11-measure")
TARGET_ROOTS = [ROOT/"amussis/engine", ROOT/"amussis/base"]

def modname_of(path: pathlib.Path) -> str:
    rel = path.relative_to(ROOT)
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)

def is_test_file(path: pathlib.Path) -> bool:
    rel = path.relative_to(ROOT)
    s = str(rel)
    if s.startswith("amussis/tests/"): return True
    if "/tests/" in s and s.startswith("amussis/languages/"): return True
    if s.startswith("tools/arch/test_"): return True
    if path.name == "conftest.py": return True
    return False

# ---- collect files ----
target_files = sorted(p for r in TARGET_ROOTS for p in r.rglob("*.py") if "__pycache__" not in str(p))
consumer_files = sorted(set(
    list((ROOT/"amussis").rglob("*.py")) +
    list((ROOT/"tools/arch").rglob("*.py"))
))
consumer_files = [p for p in consumer_files if "__pycache__" not in str(p) and ".amussis" not in str(p)]
target_set = set(target_files)
print(f"target modules: {len(target_files)}  consumer files: {len(consumer_files)}", file=sys.stderr)


# lazy __all__ keys per module (for *_LAZY_EXPORTS expansion): literal dict keys +
# group tuple names, collected textually via AST before export surface is built.
lazy_keys_by_mod = {}
for _path in target_files:
    _mod = modname_of(_path)
    try: _tree = ast.parse(_path.read_text(encoding="utf-8"), filename=str(_path))
    except SyntaxError: continue
    _keys = set()
    for _node in ast.walk(_tree):
        if isinstance(_node, ast.Dict):
            for _k in _node.keys:
                if isinstance(_k, ast.Constant) and isinstance(_k.value, str):
                    _keys.add(_k.value)
    for _node in _tree.body:
        _v = _node.value if isinstance(_node,(ast.Assign,ast.AnnAssign)) else None
        if isinstance(_v,(ast.Tuple,ast.List)):
            for _e in _v.elts:
                if isinstance(_e, ast.Tuple) and len(_e.elts)==2 and isinstance(_e.elts[1],(ast.Tuple,ast.List)):
                    for _n in _e.elts[1].elts:
                        if isinstance(_n, ast.Constant) and isinstance(_n.value,str):
                            _keys.add(_n.value)
    # only keep keys that look like lazy-export names (present in a _LAZY dict/groups assignment targets)
    _lazy_targets = {"_LAZY_EXPORTS","_LAZY_EXPORT_GROUPS"}
    _keep = set()
    for _node in _tree.body:
        if isinstance(_node,(ast.Assign,ast.AnnAssign)):
            _tgts = _node.targets if isinstance(_node,ast.Assign) else [_node.target]
            if any(isinstance(x,ast.Name) and x.id in _lazy_targets for x in _tgts):
                _keep = _keys; break
    if _keep: lazy_keys_by_mod[_mod] = _keep

# ---- parse defining modules: exports ----
# exports[mod] = {name: {"kind":..., "lines": int, "lineno": int, "defined_here": bool}}
exports = {}
dynamic_modules = []
for path in target_files:
    mod = modname_of(path)
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    all_names = None
    defs = {}  # name -> (kind, lineno, endlineno)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                defs[node.name] = ("func" if isinstance(node, ast.FunctionDef) else "async-func", node.lineno, node.end_lineno or node.lineno)
        elif isinstance(node, ast.ClassDef):
            if not node.name.startswith("_"):
                defs[node.name] = ("class", node.lineno, node.end_lineno or node.lineno)
        elif isinstance(node, ast.Assign):
            # __all__ ?
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "__all__" in targets and isinstance(node.value, (ast.List, ast.Tuple)):
                names = []
                for e in node.value.elts:
                    if isinstance(e, ast.Constant) and isinstance(e.value, str):
                        names.append(e.value)
                all_names = names
            else:
                for t in node.targets:
                    if isinstance(t, ast.Name) and not t.id.startswith("_"):
                        defs.setdefault(t.id, ("assign", node.lineno, node.end_lineno or node.lineno))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if "__all__" in [node.target.id] and isinstance(node.value, (ast.List, ast.Tuple)):
                names = []
                for e in node.value.elts:
                    if isinstance(e, ast.Constant) and isinstance(e.value, str):
                        names.append(e.value)
                all_names = names
            elif not node.target.id.startswith("_"):
                defs.setdefault(node.target.id, ("assign", node.lineno, node.end_lineno or node.lineno))
    has_getattr = any(isinstance(n, ast.FunctionDef) and n.name == "__getattr__" for n in tree.body)
    if has_getattr:
        dynamic_modules.append(mod)
    # expand starred __all__ entries (*_LAZY_EXPORTS) using literal keys in this file
    if all_names is not None and lazy_keys_by_mod.get(mod):
        # re-derive: all_names currently holds only string constants; add lazy keys not present
        for _k in lazy_keys_by_mod[mod]:
            if _k not in all_names:
                all_names.append(_k)
    mod_exports = {}
    if all_names is not None:
        for n in all_names:
            if n in defs:
                kind, ln, en = defs[n]
                mod_exports[n] = {"kind": kind, "lines": en-ln+1, "defined_here": True}
            else:
                # re-exported or subclass-alias etc: defined elsewhere or imported
                mod_exports[n] = {"kind": "reexport", "lines": 0, "defined_here": False}
    else:
        for n,(kind,ln,en) in defs.items():
            mod_exports[n] = {"kind": kind, "lines": en-ln+1, "defined_here": True}
    # names defined but not exported (only when __all__ exists)
    nonexported = sorted(set(defs) - set(mod_exports)) if all_names is not None else []
    exports[mod] = {"path": str(path.relative_to(ROOT)), "exports": mod_exports,
                    "nonexported_public": nonexported, "has_getattr": has_getattr,
                    "has___all__": all_names is not None}

all_mods = set(exports.keys())
# package modules set (for `from pkg import submodule`)
pkg_mods = set()
for p in target_files:
    if p.name == "__init__.py":
        pkg_mods.add(modname_of(p))


# ---- parse lazy-export maps (PEP 562 facades) ----
# lazy_edges[(src_mod, src_name)] -> [(facade_mod, exposed_name)]
# Sources: (a) _LAZY_EXPORTS dict literals {"N": ("mod","N")}; (b) _LAZY_EXPORT_GROUPS
# tuples ("mod", ("N1","N2",...)) combined via dict comprehension; (c) sync-style
# __getattr__ with `from .pipeline import ...` guarded by name set; (d) __all__ = [..., *_LAZY_EXPORTS]
lazy_edges = collections.defaultdict(list)
for path in target_files:
    fmod = modname_of(path)
    try: tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError: continue
    for node in ast.walk(tree):
        # (a) dict literal with tuple values
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str) and isinstance(v, ast.Tuple) and len(v.elts)==2                    and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in v.elts):
                    src_mod, src_name = v.elts[0].value, v.elts[1].value
                    lazy_edges[(src_mod, src_name)].append((fmod, k.value))
    # (b) groups tuples
    for node in tree.body:
        _val = node.value if isinstance(node, ast.Assign) else (node.value if isinstance(node, ast.AnnAssign) else None)
        if _val is not None and isinstance(_val, (ast.Tuple, ast.List)):
            node = ast.Assign(targets=node.targets if isinstance(node, ast.Assign) else [node.target], value=_val)
            for elt in node.value.elts:
                if isinstance(elt, ast.Tuple) and len(elt.elts)==2 and isinstance(elt.elts[0], ast.Constant)                    and isinstance(elt.elts[0].value, str) and isinstance(elt.elts[1], (ast.Tuple, ast.List)):
                    src_mod = elt.elts[0].value
                    # relative module strings like ".pipeline" -> resolve
                    if src_mod.startswith("."):
                        parts = fmod.split(".") if path.name!="__init__.py" else fmod.split(".")
                        # module's package:
                        pkg = fmod if path.name=="__init__.py" else ".".join(fmod.split(".")[:-1])
                        src_mod = pkg + src_mod
                    for e in elt.elts[1].elts:
                        if isinstance(e, ast.Constant) and isinstance(e.value, str):
                            lazy_edges[(src_mod, e.value)].append((fmod, e.value))
    # (c) __getattr__ containing `from .X import a, b` (relative) -> treat as lazy edges for those names
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name=="__getattr__":
            for sub in ast.walk(node):
                if isinstance(sub, ast.ImportFrom) and sub.level and sub.module:
                    pkg = fmod if path.name=="__init__.py" else ".".join(fmod.split(".")[:-1])
                    src_mod = pkg + "." + sub.module if sub.level==1 else sub.module
                    # level>1: drop (level-1) trailing parts of pkg
                    if sub.level>1:
                        pp=pkg.split(".")[:-(sub.level-1)]; src_mod=".".join(pp+[sub.module])
                    for a in sub.names:
                        lazy_edges[(src_mod, a.name)].append((fmod, a.asname or a.name))

print(f"lazy edges: {sum(len(v) for v in lazy_edges.values())} over {len(lazy_edges)} (src) names", file=sys.stderr)

# ---- parse consumers: import facts ----
# from_imports[file] = list of (module, imported_name_or_None_for_star, alias)
# import_mods[file] = list of (module, alias)
# getattr_uses[file] = list of (obj_name, attr_str)
from_imports = collections.defaultdict(list)
import_mods = collections.defaultdict(list)
getattr_uses = collections.defaultdict(list)
star_importers = collections.defaultdict(list)  # module -> [files]

for path in consumer_files:
    mod_self = modname_of(path)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        continue
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                import_mods[path].append((a.name, a.asname))
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            level = node.level or 0
            # resolve relative imports against importing file's package
            if level > 0:
                rel = path.relative_to(ROOT)
                pkg_parts = list(rel.with_suffix("").parts)
                if path.name == "__init__.py":
                    pkg_parts = pkg_parts[:-1]
                else:
                    pkg_parts = pkg_parts[:-1]  # package of containing module
                # level 1 = current package; go up level-1 more
                up = level - 1
                if up > 0:
                    pkg_parts = pkg_parts[:-up] if up <= len(pkg_parts) else []
                base = ".".join(pkg_parts + ([base] if base else []))
            for a in node.names:
                if a.name == "*":
                    from_imports[path].append((base, "*", a.asname))
                    star_importers[base].append(path)
                else:
                    from_imports[path].append((base, a.name, a.asname))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[0], ast.Name):
                getattr_uses[path].append((node.args[0].id, str(node.args[1].value)))

def file_is_test(p): return is_test_file(p)

# ---- resolve attribute uses: `import X` / `from X import Y as Z` then Z.attr / X.attr chains ----
# For each consumer file build alias map: localname -> dotted module path (full or prefix)
# Then scan Attribute nodes: for chain a.b.c, if `a` maps to module M, then M.b (or M.b.c) is a use.
# A use of M.b where b is an export of M counts for (M,b). A use of M.b.c where M.b is submodule
# counts for submodule module existence (not a name export).
attr_uses = collections.defaultdict(set)  # file -> {(mod, name)}
for path in consumer_files:
    alias = {}
    for mn, an in import_mods[path]:
        alias[an or mn.split(".")[0]] = mn if an else ".".join(mn.split(".")[:1]) if False else (mn if an else mn.split(".")[0])
        # `import a.b.c` binds `a`; attribute chain a.b.c.X resolves through full dotted path below.
        if not an:
            alias[mn.split(".")[0]] = mn.split(".")[0]
        else:
            alias[an] = mn
    for base, nm, an in from_imports[path]:
        if nm == "*": continue
        alias[an or nm] = base + "." + nm if base else nm
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        continue
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            # build chain
            parts = []
            cur = node
            while isinstance(cur, ast.Attribute):
                parts.append(cur.attr); cur = cur.value
            if isinstance(cur, ast.Name) and cur.id in alias:
                root_mod = alias[cur.id]
                full = root_mod + ("." + ".".join(reversed(parts)) if parts else "")
                # record candidate (module prefix, next segment)
                segs = full.split(".")
                # try resolving longest module prefix present in exports/pkg_mods/all packages
                for i in range(len(segs)-1, 0, -1):
                    cand_mod = ".".join(segs[:i])
                    cand_name = segs[i] if i < len(segs) else None
                    if cand_mod in exports and cand_name:
                        attr_uses[path].add((cand_mod, cand_name)); break
    # getattr alias uses
    for obj, attr in getattr_uses.get(path, []):
        if obj in alias:
            full = alias[obj] + "." + attr
            segs = full.split(".")
            for i in range(len(segs)-1, 0, -1):
                cand_mod = ".".join(segs[:i]); cand_name = segs[i] if i < len(segs) else None
                if cand_mod in exports and cand_name:
                    attr_uses[path].add((cand_mod, cand_name)); break

# ---- direct from-import uses ----
# uses[(mod,name)] = {"prod": set(files), "test": set(files)}
uses = collections.defaultdict(lambda: {"prod": set(), "test": set()})
def note(mod, name, path):
    if mod in exports and name in exports[mod]["exports"]:
        key = "test" if file_is_test(path) else "prod"
        uses[(mod, name)][key].add(str(path.relative_to(ROOT)))

for path in consumer_files:
    self_mod = modname_of(path)
    for base, nm, an in from_imports[path]:
        if nm == "*":
            # star: all exports of base
            if base in exports:
                for n in exports[base]["exports"]:
                    if base != self_mod:
                        note(base, n, path)
            continue
        # case 1: from targetmod import name  (name is export)
        if base in exports and nm in exports[base]["exports"] and base != self_mod:
            note(base, nm, path)
            # re-export edge handled later
        # case 2 (from pkg import submodule) is handled by mod_importers graph below.

for path in consumer_files:
    for (mod, name) in attr_uses.get(path, set()):
        self_mod = modname_of(path)
        if mod != self_mod:
            note(mod, name, path)

# ---- module import graph (for facade liveness) ----
# mod_importers[mod] = set(files) importing it in any form (from X import ..., import X, import X.Y, from X.Y import ...)
mod_importers = collections.defaultdict(set)
for path in consumer_files:
    f = str(path.relative_to(ROOT))
    for mn, an in import_mods[path]:
        # import a.b.c marks a, a.b, a.b.c
        parts = mn.split(".")
        for i in range(1, len(parts)+1):
            mod_importers[".".join(parts[:i])].add(f)
    for base, nm, an in from_imports[path]:
        if base: mod_importers[base].add(f)
        if nm not in ("*",) and base:
            mod_importers[base + "." + nm].add(f)

# re-export edges: (src_mod, name) -> [(facade_mod, facade_name)] where facade imports name from src
# and facade exposes it (same local name in facade exports, or facade is target module itself)
reexport_edges = collections.defaultdict(list)  # (mod,name) -> [(facade_mod, alias_name)]
for path in consumer_files:
    if path not in target_set:
        # facades outside engine/base (state_io etc) still create edges INTO target modules;
        # record them: facade_mod may be e.g. amussis.state_io
        pass
    fmod = modname_of(path)
    for base, nm, an in from_imports[path]:
        if nm == "*": continue
        if base in exports and nm in exports[base]["exports"]:
            local = an or nm
            # facade exposes local if: fmod is a target module exporting local,
            # OR fmod's file has __all__ containing local (checked by parsing facade __all__),
            # OR local name is simply bound at facade top level (any import binds it;
            # conservative: treat target-module facades + known facade files)
            reexport_edges[(base, nm)].append((fmod, local, str(path.relative_to(ROOT))))

# parse __all__ for NON-target facade modules (state_io, state_ops, state_scoring, framework, etc)
facade_all = {}
for path in consumer_files:
    if path in target_set: continue
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        continue
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id=="__all__" for t in node.targets) and isinstance(node.value,(ast.List,ast.Tuple)):
            facade_all[modname_of(path)] = [e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value,str)]

# transitive liveness: a target export (M,N) is live if:
#  - directly used (prod/test) as above, OR
#  - some facade F imports M.N as L, F exposes L (L in F.__all__ if F has __all__ else True),
#    and F is imported by any file other than M's own file (prod/test partitioned),
#    OR F itself is a test-only importer... -> classify by F's importers partition.
# Fixpoint iterate over re-export chains (facade of facade).
live = {}  # (mod,name) -> {"prod": bool, "test": bool, "via": [...]}
for (mod, name), u in uses.items():
    live[(mod, name)] = {"prod": len(u["prod"])>0, "test": len(u["test"])>0, "via": []}

# lazy edges act like re-export edges with facade=fmod
for (smod, sname), eds in list(lazy_edges.items()):
    for (fmod2, exposed) in eds:
        if smod in exports and sname in exports[smod]["exports"]:
            reexport_edges[(smod, sname)].append((fmod2, exposed, exports[fmod2]["path"] if fmod2 in exports else fmod2))

# Pre-index direct name-importers per (module, name) for O(1) facade lookup.
name_importers = collections.defaultdict(set)
for _path3 in consumer_files:
    for (_b3, _n3, _a3) in from_imports.get(_path3, []):
        if _b3 and _n3 not in ("*",):
            name_importers[(_b3, _n3)].add(str(_path3.relative_to(ROOT)))
for (_bm, _bn), _files in name_importers.items():
    _e = live.setdefault((_bm, _bn), {"prod": False, "test": False, "via": []})
    for _f in _files:
        _k = "test" if file_is_test(ROOT / _f) else "prod"
        if not _e[_k]:
            _e[_k] = True

changed = True
for _ in range(12):
    if not changed:
        break
    changed = False
    for (mod, name), edges in reexport_edges.items():
        cur = live.setdefault((mod, name), {"prod": False, "test": False, "via": []})
        for (fmod, local, fpath) in edges:
            if fmod in facade_all:
                exposes = local in facade_all[fmod]
            elif fmod in exports:
                exposes = local in exports[fmod]["exports"]
            else:
                exposes = True
            if not exposes:
                continue
            if fmod == mod:
                continue
            f_live = live.get((fmod, local), {"prod": False, "test": False})
            for key in ("prod", "test"):
                if f_live.get(key) and not cur[key]:
                    cur[key] = True
                    changed = True
                    cur["via"].append(f"facade-name {fmod}.{local} live-{key} -> {mod}.{name}")
            live[(mod, name)] = cur

# also: star-import of facade marks its __all__ names? handled: star note() adds uses for base exports;
# if base is facade (not target), its __all__ names map back via reexport_edges + facade-imported check
# (facade imported via star counts in mod_importers). Covered.

results = []
for mod, info in exports.items():
    for name, meta in info["exports"].items():
        u = uses.get((mod, name), {"prod": set(), "test": set()})
        lv = live.get((mod, name), {"prod": False, "test": False, "via": []})
        prod_n = len(u["prod"]); test_n = len(u["test"])
        if meta["defined_here"]:
            kind = meta["kind"]
        else:
            kind = "reexport"
        # classification only for defined_here names; reexport names in target modules
        # are facade surface themselves -- classify too but tag kind.
        if lv["prod"]:
            cls = "live-prod"
        elif lv["test"]:
            cls = "medium-test-only"
        else:
            cls = "high-dead"
        results.append({
            "module": mod, "path": info["path"], "name": name, "kind": kind,
            "lines": meta["lines"], "defined_here": meta["defined_here"],
            "prod_importers": sorted(u["prod"]), "test_importers": sorted(u["test"]),
            "live_prod_via_facade": lv["prod"] and prod_n == 0,
            "live_test_via_facade": lv["test"] and test_n == 0 and lv["prod"] is False,
            "via": lv["via"][:3], "lazy_facades": [f for f,_ in lazy_edges.get((mod, name), [])], "class": cls,
        })

out = {
    "dynamic_getattr_modules": dynamic_modules,
    "counts": {
        "target_modules": len(target_files),
        "exports_total": len(results),
        "defined_here": sum(1 for r in results if r["defined_here"]),
        "reexport_surface": sum(1 for r in results if not r["defined_here"]),
        "high_dead": sum(1 for r in results if r["class"]=="high-dead"),
        "medium_test_only": sum(1 for r in results if r["class"]=="medium-test-only"),
        "live_prod": sum(1 for r in results if r["class"]=="live-prod"),
        "high_dead_defined": sum(1 for r in results if r["class"]=="high-dead" and r["defined_here"]),
        "medium_defined": sum(1 for r in results if r["class"]=="medium-test-only" and r["defined_here"]),
        "star_importers_total": sum(len(v) for v in star_importers.values()),
    },
    "star_import_modules": sorted(star_importers.keys()),
    "results": results,
    "nonexported_public_counts": {m: len(v["nonexported_public"]) for m,v in exports.items() if v["nonexported_public"]},
}
json.dump(out, open("/tmp/census-out.json","w"), indent=1)
print(json.dumps(out["counts"], indent=1), file=sys.stderr)
print("dynamic:", dynamic_modules, file=sys.stderr)
print("star modules:", sorted(star_importers.keys()), file=sys.stderr)
for r in results:
    if r["class"] in ("high-dead","medium-test-only"):
        print(f"{r['class']:16s} {r['module']}.{r['name']} kind={r['kind']} lines={r['lines']} prod={len(r['prod_importers'])} test={len(r['test_importers'])}")
