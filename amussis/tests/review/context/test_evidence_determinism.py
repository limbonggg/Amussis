"""Cross-process determinism regressions for packet evidence selection.

Equal-ranked inputs must resolve ties on canonical content, never on set
iteration order: Python randomizes string hashing per process, so two
prepares over identical scan state would otherwise emit different evidence
membership (``testing_context``'s ten-file cutoff) or different key order
(``structure`` counter emissions) -- and therefore different packet bytes and
different SHA-256 identities for the same codebase. Re-running inside one
process cannot detect that; these probes compare real subprocesses under
different fixed ``PYTHONHASHSEED`` values.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]

_TESTING_PROBE = """
import json
from types import SimpleNamespace

from amussis.base.discovery.file_paths import resolve_path
from amussis.intelligence.review.context_holistic.selection.contexts import (
    testing_context,
)

# Graph keys must be spelled exactly the way production builds and looks them
# up -- resolve_path output, a canonical absolute native path.  Hand-joining
# root + "/" + name misses every lookup on Windows, where the native spelling
# uses backslashes, and under a symlinked temp root anywhere.
files = ["pkg/mod%02d.py" % i for i in range(12)]
dep_graph = {
    resolve_path(f): {"importers": {"consumer_a.py", "consumer_b.py", "consumer_c.py"}}
    for f in files
}
issues = {
    "tc-%02d" % i: {
        "detector": "test_coverage",
        "status": "open",
        "file": resolve_path(f),
    }
    for i, f in enumerate(files)
}
file_contents = {resolve_path(f): "x = 1\\n" for f in files}
out = testing_context(
    SimpleNamespace(dep_graph=dep_graph),
    {"issues": issues},
    file_contents,
)
print(json.dumps(out.get("critical_untested", [])))
"""

_STRUCTURE_PROBE = """
import json
from types import SimpleNamespace

from amussis.base.discovery.file_paths import resolve_path
from amussis.intelligence.review._context.structure import (
    compute_structure_context,
)

# Same key rule as the testing probe: resolve_path output, never a hand-joined
# root + "/" spelling that cannot match production lookups on Windows.
names = ("x/x1.py", "x/x2.py", "y/y1.py", "y/y2.py", "z/z1.py", "z/z2.py")
file_contents = {resolve_path(p): "x = 1\\n" for p in names}
dep_graph = {
    resolve_path("x/x1.py"): {
        "imports": {resolve_path("y/y1.py"), resolve_path("z/z1.py")},
        "importers": set(),
    },
    resolve_path("x/x2.py"): {
        "imports": {resolve_path("y/y1.py"), resolve_path("z/z1.py")},
        "importers": set(),
    },
}
out = compute_structure_context(
    file_contents, SimpleNamespace(dep_graph=dep_graph, zone_map=None)
)
print(json.dumps(out))
"""


def _probe_outputs(script: str, probe_root: Path) -> set[str]:
    outputs: set[str] = set()
    for seed in ("0", "1", "2", "3", "4", "5"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        env["AMUSSIS_ROOT"] = str(probe_root)
        python_path = [str(REPO_ROOT)]
        if env.get("PYTHONPATH"):
            python_path.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(python_path)
        completed = subprocess.run(  # noqa: S603 - fixed interpreter, no shell
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        outputs.add(completed.stdout.strip())
    return outputs


def test_critical_untested_cutoff_is_identical_across_hash_seeds(tmp_path):
    """Twelve equally-imported files: the same two are dropped in every process.

    Every file has exactly three importers, so the count key ties twelve ways
    and only the canonical path tiebreak can decide membership deterministically.
    """
    outputs = _probe_outputs(_TESTING_PROBE, tmp_path)

    expected = json.dumps(
        [{"file": "pkg/mod%02d.py" % i, "importers": 3} for i in range(10)]
    )
    assert outputs == {expected}


def test_structure_counter_emissions_are_identical_across_hash_seeds(tmp_path):
    """Tied import counts must emit in canonical name order in every process.

    Directory ``x/`` imports from ``y/`` and ``z/`` exactly twice each, so the
    counter tie falls through to insertion order unless the emission sorts on
    the directory name itself -- and insertion order follows the randomized
    iteration of the dependency graph's import sets.
    """
    outputs = _probe_outputs(_STRUCTURE_PROBE, tmp_path)

    assert len(outputs) == 1, f"nondeterministic structure output: {outputs}"
    document = json.loads(outputs.pop())
    imports_from = document["directory_profiles"]["x/"]["imports_from_dirs"]
    assert list(imports_from.items()) == [("y/", 2), ("z/", 2)]
    coupling = document["coupling_matrix"]
    assert list(coupling.items()) == [("x/ → y/", 2), ("x/ → z/", 2)]
