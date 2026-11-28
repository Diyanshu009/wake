"""Sanity check: are the tests a strategy misses actually able to catch a bug?
For a sample of functions with misses, inject `raise RuntimeError` at the top of the
function body, run only the missed tests, and count how many fail. Restores the file.

    python experiments/confirm_misses.py corpus/networkx trace_networkx.json results/networkx [k]
"""
import ast, json, os, random, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from wake.analyze import ALL, Project
from wake.select import Selector

pkg, trace_path, res = sys.argv[1:4]
k = int(sys.argv[4]) if len(sys.argv) > 4 else 6
p = Project(pkg)
trace = json.load(open(trace_path)); trace.pop("__durations__", None)
items = sorted(trace)
sel = Selector(p, items, fallback=ALL)
exact = {(d.file, d.line): d.qname for lst in p.by_file.values() for d in lst}
truth = {}
for i, n in enumerate(items):
    for f, line, _ in trace[n]:
        q = exact.get((f, line))
        if q: truth.setdefault(q, set()).add(i)
cands = []
for q, D in truth.items():
    d = p.defs[q]
    if "tests" in d.file.split(os.sep) or d.kind != "function" or "#" in q:
        continue
    S = sel.items_reaching(q)
    missed = [i for i in D if not (S >> i) & 1]
    if 0 < len(missed) <= 40:
        cands.append((q, missed))
random.seed(1)
total_missed = total_failed = 0
for q, missed in random.sample(cands, min(k, len(cands))):
    d = p.defs[q]
    path = os.path.join(p.base, d.file)
    src = open(path).read()
    lines = src.splitlines(keepends=True)
    body0 = d.node.body[0]
    if isinstance(body0, ast.Expr) and isinstance(getattr(body0, "value", None), ast.Constant) and len(d.node.body) > 1:
        body0 = d.node.body[1]  # skip docstring
    indent = " " * body0.col_offset
    lines.insert(body0.lineno - 1, f"{indent}raise RuntimeError('wake-mutant')\n")
    try:
        open(path, "w").write("".join(lines))
        ids = [items[i] for i in missed]
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *ids],
                           capture_output=True, text=True, cwd=p.base, env=dict(os.environ, PYTHONPATH=p.base))
        tail = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-200:]
    finally:
        open(path, "w").write(src)
    failed = sum(1 for line in r.stdout.splitlines() if line.startswith("FAILED") or line.startswith("ERROR"))
    total_missed += len(missed); total_failed += failed
    print(f"{q}: {len(missed)} missed tests, {failed} fail when the function raises   [{tail}]")
print(f"TOTAL: {total_failed}/{total_missed} missed tests would have caught the injected bug")
