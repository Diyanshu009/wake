"""Test selection: which pytest items can reach a changed function?

Graph: pytest items -> entry defs -> ... (edges from analyze.Project.edges).
For every node we compute, as a bitset over items, the set of items that can
reach it, by DP over the strongly-connected-component DAG. Selecting tests for a
change to f is then a single lookup.
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict

from .analyze import Project


def _sccs(n: int, succ: list[list[int]]) -> tuple[list[int], int]:
    """Iterative Tarjan. Returns (component id per node, count); ids are in
    reverse topological order (a component's successors have smaller ids)."""
    sys.setrecursionlimit(10000)
    index = [-1] * n
    low = [0] * n
    on = [False] * n
    comp = [-1] * n
    st: list[int] = []
    counter = 0
    ncomp = 0
    for root in range(n):
        if index[root] != -1:
            continue
        work = [(root, 0)]
        while work:
            v, i = work.pop()
            if i == 0:
                index[v] = low[v] = counter
                counter += 1
                st.append(v)
                on[v] = True
            recurse = False
            for j in range(i, len(succ[v])):
                w = succ[v][j]
                if index[w] == -1:
                    work.append((v, j + 1))
                    work.append((w, 0))
                    recurse = True
                    break
                if on[w]:
                    low[v] = min(low[v], index[w])
            if recurse:
                continue
            if low[v] == index[v]:
                while True:
                    w = st.pop()
                    on[w] = False
                    comp[w] = ncomp
                    if w == v:
                        break
                ncomp += 1
            if work:
                u = work[-1][0]
                low[u] = min(low[u], low[v])
    return comp, ncomp


class Selector:
    def __init__(self, project: Project, items: list[str], fallback: bool):
        self.p = project
        self.items = items
        self.fallback = fallback
        names = list(project.defs)
        self.idx = {q: i for i, q in enumerate(names)}
        n_defs = len(names)
        n = n_defs + len(items)
        succ: list[list[int]] = [[] for _ in range(n)]
        for q, d in project.defs.items():
            succ[self.idx[q]] = [self.idx[t] for t in project.edges(d, fallback) if t in self.idx]
        self.unmapped = []
        for k, nodeid in enumerate(items):
            entry = project.test_entry(nodeid)
            if entry is None:
                self.unmapped.append(nodeid)
                continue
            succ[n_defs + k] = [self.idx[t] for t in entry if t in self.idx]
        self.n_edges = sum(len(s) for s in succ[:n_defs])
        self.succ = succ
        self.names = names

        comp, ncomp = _sccs(n, succ)
        preds: list[set[int]] = [set() for _ in range(ncomp)]
        own = [0] * ncomp
        for v in range(n):
            if v >= n_defs:
                own[comp[v]] |= 1 << (v - n_defs)
            for w in succ[v]:
                if comp[w] != comp[v]:
                    preds[comp[w]].add(comp[v])
        # Higher component ids are upstream (sources), so process high -> low.
        reach = [0] * ncomp
        for c in range(ncomp - 1, -1, -1):
            r = own[c]
            for pc in preds[c]:
                r |= reach[pc]
            reach[c] = r
        self._comp = comp
        self._reach = reach

    def items_reaching(self, qname: str) -> int:
        i = self.idx.get(qname)
        return 0 if i is None else self._reach[self._comp[i]]


class ModuleSelector:
    """File-level baseline: a test file is selected if it transitively imports the
    changed module. Importing a.b.c also runs a/__init__ and a/b/__init__."""

    def __init__(self, project: Project, items: list[str]):
        self.p = project
        deps: dict[str, set[str]] = {}

        def parents(name):
            parts = name.split(".")
            return {".".join(parts[:i]) for i in range(1, len(parts) + 1)}

        def closure(mod):
            if mod in deps:
                return deps[mod]
            deps[mod] = set()
            out = {mod}
            todo = [mod]
            while todo:
                m = todo.pop()
                mm = project.modules.get(m)
                if mm is None:
                    continue
                for imp in mm.imports | set(mm.stars):
                    for x in parents(imp):
                        if x in project.modules and x not in out:
                            out.add(x)
                            todo.append(x)
            deps[mod] = out
            return out

        by_module: dict[str, int] = defaultdict(int)
        for k, nodeid in enumerate(items):
            mod = project.module_for_file(nodeid.split("::")[0])
            if mod is None:
                continue
            for dep in closure(mod) | parents(mod):
                by_module[dep] |= 1 << k
            # conftest.py files on the path are always imported by pytest
            d = os.path.dirname(nodeid.split("::")[0])
            while d:
                c = project.module_for_file(os.path.join(d, "conftest.py"))
                if c:
                    for dep in closure(c):
                        by_module[dep] |= 1 << k
                d = os.path.dirname(d)
        self.by_module = by_module

    def items_reaching(self, qname: str) -> int:
        d = self.p.defs.get(qname)
        return 0 if d is None else self.by_module.get(d.module, 0)
