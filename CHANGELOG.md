# Changelog

## Unreleased
- Fixed: when pytest could not collect a package's tests (a missing dependency, a syntax error in a test module), `collect_items` returned an empty list and `wake select` printed no tests, which a CI job reads as "nothing affected". The CLI now exits with status 2 and prints the end of pytest's output. Regression test `test_cli_fails_loudly_when_collection_breaks`.
- Fixed: `examples/github-actions.yml` installed `wake-tia` from PyPI, where it isn't published; it now installs from GitHub.
- README reorganized around using the tool; the full evaluation moved to `docs/EVALUATION.md`.
- Removed `NOTES.md`, which was personal study material rather than project documentation.

## 0.1.0 (2026-11-28, not yet tagged)
- `wake select` and `wake impact`, packaged as `wake-tia` with a console script.
- Fixed: the CLI selected no tests when pytest anchored node ids at a different rootdir.
- Evaluation on networkx, jsonschema, referencing and joblib against PEP 669 traces.
- Related work section (NameRTS, Legunsen et al.).
