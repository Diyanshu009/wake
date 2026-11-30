"""wake command line.

    python -m wake select PKG_DIR [--base REV] [--precise]   # tests affected by your git diff
    python -m wake impact PKG_DIR QUALNAME                    # tests that can reach one function

`select` prints pytest node ids, one per line, so it composes:
    python -m pytest $(python -m wake select mypkg --base main)
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

from .analyze import ALL, Project
from .select import Selector

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_lines(diff: str) -> dict[str, set[int]]:
    """Parse `git diff -U0` output into {path: {changed line numbers in the new file}}.
    Pure deletions are recorded as the line where the deletion happened."""
    out: dict[str, set[int]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            p = line[4:].strip()
            path = None if p == "/dev/null" else p[2:] if p.startswith("b/") else p
        elif path and (m := HUNK.match(line)):
            start, count = int(m.group(1)), int(m.group(2) or 1)
            out.setdefault(path, set()).update(range(start, start + max(count, 1)))
    return out


def changed_defs(project: Project, changes: dict[str, set[int]]) -> tuple[set[str], set[str]]:
    """Map changed lines to the innermost enclosing defs. Lines outside every def are
    module-level changes; those modules are returned separately (handled conservatively)."""
    defs, modules = set(), set()
    for path, lines in changes.items():
        rel = os.path.relpath(os.path.abspath(path), project.base)
        if not rel.endswith(".py"):
            continue
        mod = project.module_for_file(rel)
        if mod is None:
            continue
        for ln in lines:
            d = project.def_at(rel, ln)
            if d is None:
                modules.add(mod)
            else:
                defs.add(d.qname)
    return defs, modules


def collect_items(pkg_dir: str) -> list[str]:
    """Collect pytest node ids relative to the package's parent directory, which is how the
    static analysis names test files. --rootdir pins that; otherwise pytest may anchor ids at a
    pyproject.toml higher up (e.g. src/ layouts) and no id would match."""
    parent = os.path.dirname(os.path.abspath(pkg_dir))
    r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                        f"--rootdir={parent}", os.path.basename(os.path.abspath(pkg_dir))],
                       capture_output=True, text=True, cwd=parent)
    items = sorted(line for line in r.stdout.splitlines() if "::" in line)
    # pytest exits 5 when it collects nothing, and non-zero on collection errors. Either way an empty
    # or partial list would read as "no affected tests", and a CI job would skip tests it needed.
    if r.returncode not in (0, 5) or not items:
        tail = "\n".join((r.stdout + r.stderr).strip().splitlines()[-15:])
        raise CollectionError(f"pytest collection failed (exit {r.returncode}) in {parent}:\n{tail}")
    return items


class CollectionError(RuntimeError):
    """pytest could not collect the package's tests, so no selection can be trusted."""


def main(argv=None):
    ap = argparse.ArgumentParser(prog="wake", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select", help="tests affected by the working-tree diff")
    s.add_argument("pkg")
    s.add_argument("--base", default="HEAD")
    s.add_argument("--precise", action="store_true", help="no fallback rules: smaller but may miss tests")
    i = sub.add_parser("impact", help="tests that can reach one function")
    i.add_argument("pkg")
    i.add_argument("qualname")
    i.add_argument("--precise", action="store_true")
    a = ap.parse_args(argv)

    project = Project(a.pkg)
    try:
        items = collect_items(a.pkg)
    except CollectionError as e:
        print(f"wake: {e}", file=sys.stderr)
        return 2
    sel = Selector(project, items, fallback=0 if a.precise else ALL)

    if a.cmd == "impact":
        targets, modules = {a.qualname}, set()
    else:
        diff = subprocess.run(["git", "diff", "-U0", a.base, "--", a.pkg], capture_output=True, text=True).stdout
        targets, modules = changed_defs(project, changed_lines(diff))

    if modules:  # module-level code changed: anything importing it may be affected
        print(f"# module-level change in {', '.join(sorted(modules))}: selecting all tests", file=sys.stderr)
        print("\n".join(items))
        return 0
    bits = 0
    for q in targets:
        bits |= sel.items_reaching(q)
    # Safety net: a test the analysis has no entry point for can't be ruled out, so it is selected.
    unknown = [k for k, it in enumerate(items) if project.test_entry(it) is None]
    for k in unknown:
        bits |= 1 << k
    if unknown:
        print(f"# {len(unknown)} collected tests are not in the analysis; selecting them anyway", file=sys.stderr)
    chosen = [items[k] for k in range(len(items)) if (bits >> k) & 1]
    print(f"# {len(targets)} changed definitions -> {len(chosen)} of {len(items)} tests", file=sys.stderr)
    print("\n".join(chosen))
    return 0
