"""Explain misses: for a function f that the static graph fails to connect to a test
that really executed it, list the executed functions that mention f's name in their
source. Those are the call sites the analyzer failed to model.

    python experiments/diagnose.py corpus/networkx trace_networkx.json [N]
"""
import ast
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from wake.analyze import Project  # noqa: E402
from wake.select import Selector  # noqa: E402

pkg, trace_path = sys.argv[1], sys.argv[2]
top = int(sys.argv[3]) if len(sys.argv) > 3 else 25
p = Project(pkg)
trace = json.load(open(trace_path))
trace.pop("__durations__", None)
items = sorted(trace)
sel = Selector(p, items, fallback=True)
exact = {(d.file, d.line): d.qname for lst in p.by_file.values() for d in lst}


def q_of(f, line):
    return exact.get((f, line)) or (p.def_at(f, line).qname if p.def_at(f, line) else None)


executed = {k: {q_of(f, l) for f, l, _ in trace[n]} - {None} for k, n in enumerate(items)}
missed = Counter()
example = {}
for k in range(len(items)):
    for q in executed[k]:
        d = p.defs.get(q)
        if d is None or "tests" in d.file.split(os.sep):
            continue
        if not (sel.items_reaching(q) >> k) & 1:
            missed[q] += 1
            example.setdefault(q, k)

src_cache = {}


def source(d):
    if d.qname not in src_cache:
        src_cache[d.qname] = ast.unparse(d.node)
    return src_cache[d.qname]


for q, n in missed.most_common(top):
    d = p.defs[q]
    name = q.split(".")[-1].split("#")[0]
    k = example[q]
    callers = [c for c in executed[k] if c != q and c in p.defs and name in source(p.defs[c])]
    reach = sel.items_reaching
    print(f"{n:5d} missed  {q}")
    print(f"        e.g. {items[k]}")
    for c in callers[:4]:
        print(f"        executed caller mentioning '{name}': {c}  (caller reached: {bool((reach(c) >> k) & 1)})")
