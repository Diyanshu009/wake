# wake

[![ci](https://github.com/Diyanshu009/wake/actions/workflows/ci.yml/badge.svg)](https://github.com/Diyanshu009/wake/actions/workflows/ci.yml)

**Which tests can a change break?** wake statically analyzes a Python package, builds a function-level dependency graph from source, and selects only the tests that can reach the code you changed.

```sh
pip install git+https://github.com/Diyanshu009/wake   # or, from a clone: pip install -e .
python -m pytest $(wake select mypkg --base main)   # run from mypkg's parent directory
wake impact mypkg mypkg.core.parse     # tests that can reach one function
```

Requires Python 3.12 or newer and git; pytest is needed only to run the tests or record traces. Not on PyPI. Note: Ackee's Solidity framework (`eth-wake`) also installs a `wake` package and command, so don't install both in one environment.

The analysis is static: no instrumented test run is needed to decide what to run. It is evaluated against dynamic ground truth on a real codebase (networkx: 583 modules, 8,108 definitions, 10,117 tests).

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

## Evaluation

**Ground truth.** `wake/trace_plugin.py` records, per test, which functions actually executed (PEP 669 `sys.monitoring`; each code object reports once per test then disables itself; the full suite ran in 136–148 s traced vs. 122 s untraced, single runs). A strategy is *safe* for function *f* if it selects every test that executed *f*. All 2,200 non-test functions executed by at least one test are evaluated.

| strategy | safe for | mean recall | tests selected | test time |
|---|---:|---:|---:|---:|
| run everything | 100.0% | 1.000 | 100.0% | 100.0% |
| file-level import graph | 99.9% | 0.999 | 98.7% | 98.7% |
| function-level, precise | 65.0% | 0.701 | 3.1% | 3.6% |
| + instance | 71.4% | 0.777 | 7.0% | 7.5% |
| + implicit | 75.7% | 0.795 | 14.5% | 14.7% |
| + attr-by-name | 80.7% | 0.864 | 17.8% | 18.3% |
| **all fallbacks** | **91.6%** | **0.949** | **26.9%** | **27.1%** |
| oracle (dynamic) | 100% | 1.000 | 1.9% | 2.5% |

**Misses are real.** For 8 sampled functions with misses under "all fallbacks", injecting `raise RuntimeError` at the top of the function made **60 of 60** missed tests fail (`experiments/confirm_misses.py`).

**What moved the numbers.** Each fix came from `experiments/diagnose.py`, which lists, for every miss, the executed functions that mention the missed name, i.e. the call sites the analyzer failed to model. Safety under all fallbacks went 77.7% → 85.1% (decorators, class-body scope, descriptors) → 85.6% (duplicate definitions; networkx defines `_dispatchable` as both a class and a docs-build function) → 91.6% (module-level dispatch tables and parametrize lists).

### Does it generalize? Partly.
Same pipeline on three more packages installed in the environment. jsonschema and referencing ran with partial suites: test modules that need a missing dependency or the external JSON-Schema-Test-Suite data were skipped.

| codebase | tests | functions | file-level: tests run | precise: safe / run | all fallbacks: safe / run | oracle: run |
|---|---:|---:|---:|---:|---:|---:|
| networkx | 10,117 | 2,200 | 98.7% | 65.0% / 3.1% | 91.6% / 26.9% | 1.9% |
| jsonschema | 425 | 182 | 88.8% | 43.4% / 22.4% | 86.8% / 58.9% | 7.8% |
| referencing | 207 | 65 | 92.3% | 24.6% / 9.3% | 100.0% / 75.2% | 6.9% |
| joblib | 1,534 | 451 | 94.2% | 8.9% / 2.1% | 94.9% / 87.1% | 8.1% |

- File-level selection degenerates on all four codebases (89–99% of tests).
- Precise resolution alone is unsafe on all four (9–65% of functions safe).
- The networkx savings do **not** carry over. With all fallbacks, wake stays 87–100% safe, but on joblib, which is built around pluggable backends, pickled callables and worker processes, it must select 87% of tests to get there. Static analysis is most useful on codebases with explicit call structure.
- joblib caveat: code that runs in worker processes is not traced, so its ground truth is understated.

### Findings (networkx)
1. File-level selection, the strong baseline for Java, degenerates in a Python package with eager package imports.
2. Precise resolution alone is very selective (3.1%) but unsafe for a third of functions.
3. Fallback rules differ sharply in cost. The *instance* rule adds 6.4 points of safety for 3.9 points of selection. *Attr-by-name* adds the most safety but costs the most.
4. A dynamic oracle needs only 1.9% of tests, so there is a lot of room left between 91.6%-safe/26.9% and that.

## Related work
- **NameRTS** (Wang, Pradel, Liu, arXiv:2605.25356, May 2026) is a closely related, mostly static Python test-selection technique that also uses some runtime evidence. It was evaluated on 500 commits from 10 projects. wake hasn't been compared with it yet; that comparison is the main open step.
- **Legunsen et al.** (FSE 2016) studied static vs. dynamic regression test selection for Java.

## Limitations
- Four codebases, all libraries; no applications or monorepos yet.
- Ground truth = tests that *executed* f. A change to f can also affect tests that don't execute it (e.g. changing a default value read elsewhere, or class attributes). Module-level edits make `select` fall back to running everything.
- Not modeled: `getattr` with computed names, `exec`/`eval` (networkx's `argmap` compiles wrappers at runtime), monkeypatching, plugin entry points, and code outside the package.
- Class-scoped fixtures executed once per class are attributed to the first test of the class only, which slightly understates ground truth for the rest.

## Reproduce
```sh
cp -r $(python -c "import networkx, os; print(os.path.dirname(networkx.__file__))") corpus/
cd corpus && PYTHONPATH=.:.. python -m pytest --rootdir=. -p wake.trace_plugin --wake-out=../trace_networkx.json --wake-root=networkx networkx
cd .. && python experiments/evaluate.py corpus/networkx trace_networkx.json results/networkx
python -m pytest tests/        # 21 tests: resolution rules on a fixture package, plus the CLI end to end
```
Measured with networkx 3.7 on Python 3.13, 2 vCPU.

## Layout
```
wake/analyze.py        name resolution and dependency edges
wake/select.py         SCC condensation + reachability bitsets; file-level baseline
wake/trace_plugin.py   per-test executed-function recorder (ground truth)
wake/cli.py            `select` (from a git diff) and `impact`
experiments/           evaluate.py, diagnose.py, confirm_misses.py
tests/                 unit tests and a fixture package with each tricky case
```

## Data and licenses
wake is MIT-licensed. `results/` and `demo/data/` contain only function and test names from networkx, jsonschema, referencing and joblib (all BSD- or MIT-licensed) with counts derived from them; no source code from those projects is included. The raw traces and the copied corpus aren't committed (they're large and reproducible with the commands above).

Built with AI pair-programming (Claude). See `NOTES.md` for a walkthrough.
