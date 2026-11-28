"""Compare static test-selection strategies against dynamic ground truth.

Ground truth for a function f: the pytest items that executed f (wake.trace_plugin).
A strategy is *safe* for f if it selects every one of those items.

    python experiments/evaluate.py corpus/networkx trace_networkx.json results/
"""
from __future__ import annotations

import json
import os
import random
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from wake.analyze import Project  # noqa: E402
from wake.select import ModuleSelector, Selector  # noqa: E402


def is_test_code(path: str) -> bool:
    parts = path.split(os.sep)
    return "tests" in parts or os.path.basename(path).startswith(("test_", "conftest"))


def main(pkg_dir, trace_path, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    t0 = time.perf_counter()
    p = Project(pkg_dir)
    t_parse = time.perf_counter() - t0

    trace = json.load(open(trace_path))
    durations = {}
    if "__durations__" in trace:
        durations = trace.pop("__durations__")
    items = sorted(trace)
    N = len(items)

    # map traced code objects -> defs; build ground truth per function
    exact = {(d.file, d.line): d.qname for lst in p.by_file.values() for d in lst}
    truth: dict[str, int] = {}
    unmatched = 0
    for k, nodeid in enumerate(items):
        for f, line, _qual in trace[nodeid]:
            q = exact.get((f, line))
            if q is None:
                d = p.def_at(f, line)
                if d is None:
                    unmatched += 1
                    continue
                q = d.qname
            truth[q] = truth.get(q, 0) | (1 << k)
    funcs = sorted(q for q in truth if not is_test_code(p.defs[q].file))

    strategies = {}
    t = time.perf_counter()
    strategies["file-level (import graph)"] = ModuleSelector(p, items)
    timings = {"file-level (import graph)": time.perf_counter() - t}
    from wake.analyze import ALL, ATTR_BY_NAME, IMPLICIT, INSTANCE
    variants = [
        ("function-level, precise", 0),
        ("+ implicit dunders", IMPLICIT),
        ("+ instance dunders", INSTANCE),
        ("+ attribute-by-name", ATTR_BY_NAME),
        ("+ implicit + instance", IMPLICIT | INSTANCE),
        ("function-level, all fallbacks", ALL),
    ]
    for name, fb in variants:
        t = time.perf_counter()
        strategies[name] = Selector(p, items, fallback=fb)
        timings[name] = time.perf_counter() - t

    def cost(bits: int) -> float:
        if not durations:
            return bin(bits).count("1") / N
        total = sum(durations.values())
        return sum(durations.get(items[k], 0.0) for k in _bits(bits)) / total

    rows = []
    per_func = {}
    for name, sel in strategies.items():
        safe = 0
        recalls, sizes, costs = [], [], []
        misses = []
        for q in funcs:
            D = truth[q]
            S = sel.items_reaching(q)
            hit = bin(D & S).count("1")
            nd = bin(D).count("1")
            recalls.append(hit / nd)
            if hit == nd:
                safe += 1
            else:
                misses.append((q, nd - hit, nd))
            sizes.append(bin(S).count("1") / N)
            costs.append(cost(S))
            per_func.setdefault(q, {})[name] = {"selected": bin(S).count("1"), "missed": nd - hit}
        rows.append({
            "strategy": name,
            "safe_functions": safe / len(funcs),
            "mean_recall": statistics.mean(recalls),
            "mean_selected": statistics.mean(sizes),
            "median_selected": statistics.median(sizes),
            "mean_test_time": statistics.mean(costs),
            "build_seconds": timings[name],
            "worst_misses": sorted(misses, key=lambda m: -m[1])[:15],
        })
        if hasattr(sel, "unmapped"):
            rows[-1]["unmapped_items"] = len(sel.unmapped)
            rows[-1]["edges"] = sel.n_edges

    ideal_sizes = [bin(truth[q]).count("1") / N for q in funcs]
    ideal_cost = [cost(truth[q]) for q in funcs]
    summary = {
        "package": os.path.basename(os.path.abspath(pkg_dir)),
        "modules": len(p.modules), "defs": len(p.defs), "test_items": N,
        "functions_evaluated": len(funcs), "parse_seconds": t_parse,
        "unmatched_trace_entries": unmatched,
        "ideal_mean_selected": statistics.mean(ideal_sizes),
        "ideal_mean_test_time": statistics.mean(ideal_cost),
        "strategies": rows,
    }
    json.dump(summary, open(os.path.join(out_dir, "summary.json"), "w"), indent=2)
    json.dump(per_func, open(os.path.join(out_dir, "per_function.json"), "w"))
    print_table(summary)


def _bits(x: int):
    k = 0
    while x:
        if x & 1:
            yield k
        x >>= 1
        k += 1


def print_table(s):
    print(f"{s['package']}: {s['modules']} modules, {s['defs']} defs, {s['test_items']} test items, "
          f"{s['functions_evaluated']} functions evaluated")
    print(f"\n| strategy | safe for % of functions | mean recall | mean tests selected | mean test time | build (s) |")
    print("|---|---:|---:|---:|---:|---:|")
    print(f"| run everything | 100.0% | 1.000 | 100.0% | 100.0% | 0 |")
    for r in s["strategies"]:
        print(f"| {r['strategy']} | {100*r['safe_functions']:.1f}% | {r['mean_recall']:.3f} | "
              f"{100*r['mean_selected']:.1f}% | {100*r['mean_test_time']:.1f}% | {r['build_seconds']:.1f} |")
    print(f"| ideal (dynamic, oracle) | 100.0% | 1.000 | {100*s['ideal_mean_selected']:.1f}% | "
          f"{100*s['ideal_mean_test_time']:.1f}% | n/a |")


if __name__ == "__main__":
    main(*sys.argv[1:4])
