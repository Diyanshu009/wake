# Walkthrough and interview prep

Read in this order: README → `wake/analyze.py` (`resolve_name`, `edges`, `_chain`) → `wake/select.py` → `experiments/evaluate.py` → `tests/fixture/demo` (each tricky case in ~80 lines).

## 30-second version
"Big codebases waste CI time running every test on every change. I built a static analyzer for Python that finds which tests can reach the code you changed. To evaluate it honestly, I recorded which functions each of networkx's 10,000 tests actually ran and scored the tool against that. The approach that works for Java, file-level selection, picks 99% of tests in Python because of how packages import. Function-level analysis picks 27% of tests while staying fully safe for 92% of functions, and I measured exactly which Python features cause the remaining misses."

## Concepts to explain

**Regression test selection (RTS).** Run only the tests affected by a change. *Safe* = never skips a test that could fail. *Precise* = doesn't run tests that can't fail. Dynamic RTS (Ekstazi, pytest-testmon) needs coverage from a previous run; static RTS reads the source.

**Name resolution.** `nx.shortest_path`: `nx` → module `networkx` → its `__init__` has `from networkx.algorithms import *` → that module's `__all__` includes `shortest_path` → … → `networkx.algorithms.shortest_paths.generic.shortest_path`. `resolve_name` follows that chain with memoization and a cycle guard.

**Why fallbacks exist.** `def f(G): return len(G)` — nothing in the source says what `G` is. Rule "implicit" says `len` may call any `__len__`. That's safe but imprecise. The ablation table shows the price of each rule.

**Reachability with bitsets.** Tests → entry functions → … → changed function. Instead of a graph search per change, compute once, for each node, the set of tests that can reach it, as a Python int used as a bitset. Cycles (mutual recursion) are collapsed with Tarjan's SCC algorithm. Then process components from sources to sinks: `reach[c] = own_tests[c] | OR(reach[pred])`. Each change is then one lookup.

**sys.monitoring (PEP 669).** Python 3.12+ hook API. Returning `DISABLE` from the callback turns off events for that code object until `restart_events()`, so each function costs one callback per test. That's why tracing all 10k tests cost 12–21% (136–148 s vs 122 s) rather than paying for every call.

## Questions you'll get
- *Why not just use coverage (dynamic) selection?* It's the oracle row in the table, and it's better when you have a fresh coverage map. Static works without one: on a new branch, after a refactor, or as a cross-check. And the comparison is the research question.
- *What does 91.6% safe mean in practice?* For 8.4% of functions, changing them could skip a test that would have failed. In CI you'd run the selection on every commit and the full suite nightly, or run the selection first for fast feedback.
- *Biggest remaining gap?* `exec`-generated code (networkx's `argmap`), `getattr` with computed names, and duck-typed calls the name fallback can't connect. `diagnose.py` lists them.
- *How would you make it more precise?* Lightweight type inference. If `G = nx.Graph()`, then `G.add_edge` is `Graph.add_edge`, not every `add_edge` in the package. That would shrink the attr-by-name rule's cost.
- *Complexity?* Parsing O(size of code). Reachability: O(V+E) for SCCs plus bitset ORs over E, with bitsets of length #tests.

## Exercises (do one, then you can say what you added)
1. Type inference for local variables assigned from constructors; re-run the ablation.
2. Run the whole evaluation on a second library (e.g. `jsonschema`, also installed) and compare.
3. Let `select` handle module-level changes more precisely than "run everything".

## Honest framing
"I built it with an AI pair programmer. I can walk through the resolver, the evaluation design, and each fix the diagnostic tool led to."
