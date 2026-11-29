# wake

**Timeline:** originally developed Jan–Apr 2026; rebuilt and extended in Nov 2026.

Static test selection for Python. Point it at a package and a git diff, and it prints the pytest tests that can reach the code you changed, without running anything first.

```console
$ wake impact demo demo.core.kou
# 1 changed definitions -> 2 of 7 tests
demo/tests/test_demo.py::test_steiner[kou]
demo/tests/test_demo.py::test_steiner[mehlhorn]
```

That output is from the fixture package in `tests/fixture`. `demo.core.kou` is never called by name from a test; it's reached through a dispatch dict in `steiner()`, so a resolver that only follows direct calls would miss it.

## Usage

```sh
pip install git+https://github.com/Diyanshu009/wake   # Python 3.12+, git; not on PyPI
python -m pytest $(wake select mypkg --base main)   # tests affected by your diff, run from mypkg's parent
wake impact mypkg mypkg.core.parse                 # tests that can reach one function
wake select mypkg --base main --precise            # no fallback rules: fewer tests, less safe
```

A change at module level (outside any function) makes `select` fall back to running everything, since wake can't tell what reads module state.

Note: Ackee's Solidity framework `eth-wake` also installs a `wake` command, so don't install both in one environment.

## Why this is hard in Python

In Java, static test selection works at the class level: Legunsen et al. (FSE 2016) found class-level static selection about as good as dynamic tools across 985 revisions. That doesn't carry over to Python packages:

- `import networkx as nx` executes every subpackage's `__init__`, so a file-level import graph says every test depends on every module. **On networkx it selects 98.7% of tests.**
- Calls go through re-exports (`nx.shortest_path` → `from .algorithms import *` → `__all__` → the real function), decorators that replace functions with objects (`@nx._dispatchable`), descriptors, dispatch dicts (`ALGORITHMS[method](G)`), and duck-typed protocol calls (`len(G)`, `for n in G`, `G[u]`).

## How it works

```mermaid
flowchart LR
    src["package source<br/>(.py files)"] --> ast["parse with ast"]
    ast --> res["name resolution<br/>imports, re-exports,<br/>decorators, descriptors"]
    tests["pytest items<br/>+ fixtures, conftest"] --> graph
    res --> graph["function-level<br/>dependency graph"]
    fb["fallback rules<br/>implicit · instance · attr-by-name"] -.-> graph
    graph --> scc["SCC condensation"]
    scc --> bits["per-node bitset of<br/>tests that reach it"]
    diff["git diff → changed<br/>functions"] --> sel{{"lookup"}}
    bits --> sel
    sel --> run["tests to run"]
```

`wake/analyze.py` parses every module with `ast` and resolves names through:
imports, relative imports and aliases · `from x import *` honoring `__all__` · package re-exports · function-local imports · class hierarchies, `self.`/`cls.`/`super()` · decorators (a decorator class's `__call__`/`__get__`) · class-body method aliases (`__call__ = a if cond else b`) · descriptors assigned in class bodies · module-level variables whose values hold functions · duplicate definitions in different branches (both kept).

pytest items enter the graph through the test function, inherited class setup methods, and fixtures from the module and `conftest.py` files.

What resolution can't prove is handled by three optional fallback rules:

| rule | meaning |
|---|---|
| implicit | `len(x)`, `for`, `in`, `x[i]`, `with`, operators → matching dunder methods |
| instance | referencing a class → all of its dunder methods (its instances may flow anywhere) |
| attr-by-name | `x.foo` with unresolved `x` → every method named `foo` |

`wake/select.py` computes, for every node, the bitset of tests that can reach it (DP over the SCC condensation), so selecting for any change is a lookup. On networkx, parsing takes ~2 s and building the full-fallback graph with all reachability sets ~5 s (2 vCPU).

## How well it works

Graded against per-test execution traces of networkx (10,117 tests, 2,200 functions):

| strategy | safe for | tests selected |
|---|---:|---:|
| file-level import graph | 99.9% | 98.7% |
| wake, precise | 65.0% | 3.1% |
| **wake, all fallbacks (default)** | **91.6%** | **26.9%** |
| dynamic oracle | 100% | 1.9% |

"Safe for f" means every test that executed f was selected. A sample of 60 misses were all confirmed as real by fault injection. On joblib the savings mostly disappear (87% of tests selected), because its calls go through pluggable backends and pickled callables. It isn't sound, so the right use is fast feedback on each change with the full suite still run before merging.

Full method, per-library tables and how to reproduce them: [docs/EVALUATION.md](docs/EVALUATION.md).

## Related work
- **NameRTS** (Wang, Pradel, Liu, arXiv:2605.25356, May 2026) is a closely related, mostly static Python test-selection technique that also uses some runtime evidence. It was evaluated on 500 commits from 10 projects. wake hasn't been compared with it yet; that comparison is the main open step.
- **Legunsen et al.** (FSE 2016) studied static vs. dynamic regression test selection for Java.

## Development

```sh
pip install -e . pytest
python -m pytest tests/    # resolution rules on a fixture package, plus the CLI end to end
```

```
wake/analyze.py        name resolution and dependency edges
wake/select.py         SCC condensation + reachability bitsets; file-level baseline
wake/trace_plugin.py   per-test executed-function recorder (ground truth)
wake/cli.py            `select` (from a git diff) and `impact`
experiments/           evaluate.py, diagnose.py, confirm_misses.py
tests/fixture/demo     a small package with one example of each hard case
```

## Data and licenses
wake is MIT-licensed. `results/` and `demo/data/` contain only function and test names from networkx, jsonschema, referencing and joblib (all BSD- or MIT-licensed) with counts derived from them; no source code from those projects is included. The raw traces and the copied corpus aren't committed (they're large and reproducible with the commands above).

wake was built with an AI pair programmer (Claude), which is why most commits are authored by Claude.
