"""Export data for the interactive blast-radius explorer.

    python experiments/export_demo.py corpus/networkx trace_networkx.json demo/data
"""
import base64, json, os, random, sys
from collections import deque
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from wake.analyze import ALL, Project
from wake.select import ModuleSelector, Selector

pkg, trace_path, out = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
p = Project(pkg)
trace = json.load(open(trace_path)); dur = trace.pop("__durations__", {})
items = sorted(trace)
N = len(items)
exact = {(d.file, d.line): d.qname for lst in p.by_file.values() for d in lst}
truth = {}
for k, n in enumerate(items):
    for f, line, _ in trace[n]:
        q = exact.get((f, line)) or getattr(p.def_at(f, line), "qname", None)
        if q: truth[q] = truth.get(q, 0) | (1 << k)
from evaluate import is_test_code  # same filter as the evaluation
funcs = sorted(q for q in truth if not is_test_code(p.defs[q].file))
fb = Selector(p, items, fallback=ALL)
pr = Selector(p, items, fallback=0)
fl = ModuleSelector(p, items)

def pc(x): return bin(x).count("1")
rows = []
for q in funcs:
    D, S, P, F = truth[q], fb.items_reaching(q), pr.items_reaching(q), fl.items_reaching(q)
    rows.append([q, pc(D), pc(S), pc(D & ~S), pc(P), pc(D & ~P), pc(F)])

# detail set
by_count = sorted(funcs, key=lambda q: -pc(truth[q]))
missy = [q for q in funcs if pc(truth[q] & ~fb.items_reaching(q))]
clean = [q for q in funcs if pc(truth[q]) >= 5 and not pc(truth[q] & ~fb.items_reaching(q))]
random.seed(7)
named = ["networkx.algorithms.shortest_paths.generic.shortest_path",
         "networkx.algorithms.link_analysis.pagerank_alg.pagerank",
         "networkx.algorithms.centrality.betweenness.betweenness_centrality",
         "networkx.algorithms.components.connected.connected_components",
         "networkx.classes.graph.Graph.add_edge",
         "networkx.algorithms.approximation.steinertree._kou_steiner_tree",
         "networkx.classes.filters.hide_edges",
         "networkx.utils.backends._dispatchable._call_if_no_backends_installed",
         "networkx.algorithms.shortest_paths.weighted.dijkstra_path",
         "networkx.algorithms.dag.topological_sort"]
detail = []
for q in named + by_count[:30] + random.sample(missy, min(45, len(missy))) + random.sample(clean, min(45, len(clean))):
    if q in truth and q in funcs and q not in detail:
        detail.append(q)

# reverse graph for "why selected" paths (all-fallback graph)
nd = len(fb.names)
rev = [[] for _ in range(len(fb.succ))]
for v, ws in enumerate(fb.succ):
    for w in ws: rev[w].append(v)

def why(q, D):
    """Shortest static path from a test that actually ran q (and was selected) to q."""
    start = fb.idx[q]
    prev = {start: None}; dq = deque([start])
    while dq:
        v = dq.popleft()
        if v >= nd and (D >> (v - nd)) & 1:
            path = []
            while v is not None:
                path.append(v); v = prev[v]
            return [items[x - nd] if x >= nd else fb.names[x] for x in path]
        for u in rev[v]:
            if u not in prev:
                prev[u] = v; dq.append(u)
    return None

def b64(x): return base64.b64encode(x.to_bytes((N + 7) // 8, "little")).decode()

details = {}
for q in detail:
    D, S, P, F = truth[q], fb.items_reaching(q), pr.items_reaching(q), fl.items_reaching(q)
    details[q] = {"ran": b64(D), "wake": b64(S), "precise": b64(P), "file": b64(F),
                  "why": why(q, D & S), "line": p.defs[q].line, "file_path": p.defs[q].file}

files = sorted({n.split("::")[0] for n in items})
fidx = {f: i for i, f in enumerate(files)}
item_rows = [[fidx[n.split("::")[0]], n.split("::", 1)[1]] for n in items]
summary = json.load(open("results/networkx/summary.json"))
json.dump({"n_tests": N, "files": files, "items": item_rows,
           "durations": [round(dur.get(n, 0), 4) for n in items]}, open(f"{out}/tests.json", "w"), separators=(",", ":"))
json.dump({"functions": rows, "details": details,
           "summary": {k: summary[k] for k in ("modules", "defs", "test_items", "functions_evaluated", "ideal_mean_selected", "ideal_mean_test_time")},
           "strategies": [{k: r[k] for k in ("strategy", "safe_functions", "mean_recall", "mean_selected", "mean_test_time")} for r in summary["strategies"]]},
          open(f"{out}/functions.json", "w"), separators=(",", ":"))
print(len(rows), "functions,", len(details), "with detail")
