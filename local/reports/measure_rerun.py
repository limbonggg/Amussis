"""Final evidence-quality measurement — run after D2+D1 merge on main.

Same protocol as the frozen baseline: pytest fixture src/, prepare all dims,
compute overlap metrics, compare against frozen numbers.
"""
import json, subprocess, sys, shutil
from pathlib import Path

FIXTURE = Path('/tmp/fixture-final-measure')
AMUSSIS = '/home/viclatez/Project/Amussis/.venv/bin/python'

def setup():
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    subprocess.run(['git', 'clone', '--depth', '1', 'https://github.com/pytest-dev/pytest.git', str(FIXTURE)], check=True, capture_output=True)
    # pin to the baseline commit for comparability
    # baseline used depth-1 tip at the time (31c93e4); depth-1 now may differ — document actual

def scan_prepare():
    import os
    env = dict(os.environ, AMUSSIS_ROOT=str(FIXTURE))
    subprocess.run([AMUSSIS, '-m', 'amussis', 'scan', '--lang', 'python', '--path', 'src', '--no-badge'], cwd=FIXTURE, env=env, check=True, capture_output=True)
    subprocess.run([AMUSSIS, '-m', 'amussis', 'review', '--prepare', '--path', 'src'], cwd=FIXTURE, env=env, check=True, capture_output=True)

def measure():
    q = json.loads((FIXTURE / '.amussis/query.json').read_text())
    batches = q.get('investigation_batches', [])
    ev = {}
    for b in batches:
        dims = b.get('dimensions') or []
        files = b.get('evidence_files') or []
        if len(dims) == 1:
            ev[dims[0]] = set(files)
    # metrics per frozen baseline
    dims = sorted(ev)
    identical_groups = 0
    seen = {}
    for d in dims:
        key = frozenset(ev[d])
        if not key: continue
        seen.setdefault(key, []).append(d)
    identical_groups = sum(1 for v in seen.values() if len(v) > 1)
    jac = []
    for i, a in enumerate(dims):
        for b in dims[i+1:]:
            if not ev[a] or not ev[b]: continue
            u = ev[a] | ev[b]; x = ev[a] & ev[b]
            jac.append((len(x)/len(u), a, b))
    jac.sort(reverse=True)
    slots = sum(len(v) for v in ev.values())
    distinct = len(set().union(*ev.values())) if ev else 0
    print(f'dims with evidence: {len(dims)}')
    print(f'identical-evidence groups: {identical_groups}  (baseline 6, target 0)')
    print(f'max Jaccard: {jac[0][0]:.3f} {jac[0][1]} x {jac[0][2]}  (baseline 0.455)')
    med = sorted(j[0] for j in jac)[len(jac)//2] if jac else 0
    print(f'median Jaccard: {med:.3f}  (baseline 0.224)')
    print(f'slots: {slots}  (baseline 589) | distinct files: {distinct} (baseline 70)')
    print(f'authorization_consistency files: {len(ev.get("authorization_consistency", []))}')

if __name__ == '__main__':
    if '--measure-only' in sys.argv or (FIXTURE / '.amussis/query.json').exists():
        measure()
    else:
        setup(); scan_prepare(); measure()
