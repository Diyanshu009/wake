import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURE = os.path.join(ROOT, "tests", "fixture")
PKG = os.path.join(FIXTURE, "demo")
sys.path.insert(0, ROOT)

from wake.analyze import ALL, Project  # noqa: E402
from wake.select import ModuleSelector, Selector  # noqa: E402


@pytest.fixture(scope="module")
def project():
    return Project(PKG)


@pytest.fixture(scope="module")
def trace(tmp_path_factory):
    out = tmp_path_factory.mktemp("t") / "trace.json"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([FIXTURE, ROOT]))
    subprocess.run(
        # --rootdir pins node ids to the fixture dir; without it pytest walks up to the repo's
        # pyproject.toml and prefixes every node id with tests/fixture/.
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "wake.trace_plugin", f"--rootdir={FIXTURE}",
         f"--wake-out={out}", f"--wake-root={PKG}", "demo"],
        cwd=FIXTURE, env=env, check=True, capture_output=True,
    )
    data = json.loads(out.read_text())
    data.pop("__durations__", None)
    return data


def test_star_reexport_respects_all(project):
    assert project.resolve_name("demo", "shortest") == ("def", "demo.sub.algos.shortest")
    assert project.resolve_name("demo", "hidden") is None


def test_alias_and_relative_imports(project):
    edges = project.edges(project.defs["demo.sub.algos.shortest"], 0)
    assert "demo.core.helper" in edges  # `from demo.core import helper as _h`


def test_function_local_import(project):
    assert "demo.core.local_only" in project.edges(project.defs["demo.sub.algos.fast"], 0)


def test_module_level_dispatch_table(project):
    edges = project.edges(project.defs["demo.core.steiner"], 0)
    assert {"demo.core.kou", "demo.core.mehlhorn"} <= edges


def test_descriptor_set(project):
    assert "demo.core.Resetter.__set__" in project.edges(project.defs["demo.core.Graph.__init__"], 0)


def test_self_and_super(project):
    assert "demo.core.Graph._touch" in project.edges(project.defs["demo.core.Graph.add"], 0)
    assert "demo.core.Graph.add" in project.edges(project.defs["demo.core.Sub.add"], 0)


def test_decorator_class_call_alias(project):
    edges = project.edges(project.defs["demo.dispatch.dispatched"], 0)
    assert {"demo.dispatch.Dispatcher._plain", "demo.dispatch.Dispatcher._backend"} <= edges


def test_duplicate_definitions_are_both_kept(project):
    assert "demo.dispatch.twice" in project.defs and "demo.dispatch.twice#2" in project.defs
    assert "demo.dispatch.twice#2" in project.alias_group["demo.dispatch.twice"]


def test_test_entry_includes_setup_and_fixtures(project):
    entry = project.test_entry("demo/tests/test_demo.py::TestSub::test_add")
    assert "demo.tests.test_demo.TestSub.setup_method" in entry
    entry = project.test_entry("demo/tests/test_demo.py::test_graph_len")
    assert "demo.tests.conftest.graph" in entry


def test_selection_is_safe_on_fixture(project, trace):
    """Every function a test really executed must select that test."""
    items = sorted(trace)
    sel = Selector(project, items, fallback=ALL)
    exact = {(d.file, d.line): d.qname for lst in project.by_file.values() for d in lst}
    checked = 0
    for k, nodeid in enumerate(items):
        for f, line, _ in trace[nodeid]:
            q = exact.get((f, line)) or getattr(project.def_at(f, line), "qname", None)
            if q is None or "tests" in f.split(os.sep):
                continue
            assert (sel.items_reaching(q) >> k) & 1, f"{nodeid} executed {q} but was not selected"
            checked += 1
    assert checked > 10


def test_precise_selection_is_narrow(project, trace):
    items = sorted(trace)
    sel = Selector(project, items, fallback=0)
    picked = sel.items_reaching("demo.core.kou")
    names = {items[k] for k in range(len(items)) if (picked >> k) & 1}
    assert names == {"demo/tests/test_demo.py::test_steiner[kou]", "demo/tests/test_demo.py::test_steiner[mehlhorn]"}


def test_file_level_selects_everything_through_package_import(project, trace):
    items = sorted(trace)
    sel = ModuleSelector(project, items)
    assert bin(sel.items_reaching("demo.core.kou")).count("1") == len(items)


def test_diff_parsing_and_mapping(project):
    from wake.cli import changed_defs, changed_lines
    diff = """diff --git a/demo/core.py b/demo/core.py
--- a/demo/core.py
+++ b/demo/core.py
@@ -9,0 +10,1 @@ def kou(x):
+    x = x + 0
@@ -18 +19 @@
-ALGORITHMS = {}
+ALGORITHMS = {"kou": kou}
"""
    lines = changed_lines(diff)
    assert lines == {"demo/core.py": {10, 19}}
    old = os.getcwd()
    os.chdir(FIXTURE)
    try:
        defs, modules = changed_defs(project, lines)
    finally:
        os.chdir(old)
    assert defs == {"demo.core.kou"} and modules == {"demo.core"}


def test_cli_impact_matches_selector():
    # End to end: pytest collection + node-id matching. Regression test for node ids being
    # anchored at the repo's pyproject.toml instead of the package's parent directory.
    r = subprocess.run([sys.executable, "-m", "wake", "impact", "demo", "demo.core.kou"],
                       cwd=FIXTURE, env=dict(os.environ, PYTHONPATH=ROOT), capture_output=True, text=True, check=True)
    assert r.stdout.split() == ["demo/tests/test_demo.py::test_steiner[kou]", "demo/tests/test_demo.py::test_steiner[mehlhorn]"]


def test_cli_fails_loudly_when_collection_breaks(tmp_path):
    """A package whose tests can't be collected must not look like "no affected tests"."""
    import subprocess, sys
    pkg = tmp_path / "broken"
    (pkg / "tests").mkdir(parents=True)
    (pkg / "__init__.py").write_text("def f():\n    return 1\n")
    (pkg / "tests" / "__init__.py").write_text("")
    (pkg / "tests" / "test_x.py").write_text("import module_that_does_not_exist\n\ndef test_x():\n    pass\n")
    r = subprocess.run([sys.executable, "-m", "wake", "impact", str(pkg), "broken.f"],
                       capture_output=True, text=True,
                       env={**__import__("os").environ, "PYTHONPATH": str(__import__("pathlib").Path(__file__).resolve().parents[1])})
    assert r.returncode == 2
    assert "collection failed" in r.stderr
    assert r.stdout.strip() == ""


def _src_layout_repo(tmp_path):
    """A git repo with the fixture package under src/, and one committed change to demo.core.kou."""
    import shutil
    src = tmp_path / "repo" / "src"
    shutil.copytree(PKG, src / "demo")
    git = lambda *a: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a],
                                    cwd=tmp_path / "repo", check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    core = src / "demo" / "core.py"
    text = core.read_text()
    assert "def kou(" in text
    head, rest = text.split("def kou(", 1)
    sig, body = rest.split("\n", 1)
    core.write_text(head + "def kou(" + sig + "\n    _unused = 1\n" + body)
    return src


def test_cli_select_from_a_subdirectory_of_the_repo(tmp_path):
    # Regression: git prints diff paths relative to the repo root; they were resolved against the
    # working directory, so running from src/ (the package's parent) silently selected no tests.
    src = _src_layout_repo(tmp_path)
    r = subprocess.run([sys.executable, "-m", "wake", "select", "demo", "--base", "HEAD"],
                       cwd=src, env=dict(os.environ, PYTHONPATH=ROOT), capture_output=True, text=True, check=True)
    assert r.stdout.split() == ["demo/tests/test_demo.py::test_steiner[kou]", "demo/tests/test_demo.py::test_steiner[mehlhorn]"]


def test_cli_select_fails_loudly_on_a_bad_base(tmp_path):
    # Regression: a failed `git diff` (here a mistyped branch) used to read as "nothing changed".
    src = _src_layout_repo(tmp_path)
    r = subprocess.run([sys.executable, "-m", "wake", "select", "demo", "--base", "no-such-branch"],
                       cwd=src, env=dict(os.environ, PYTHONPATH=ROOT), capture_output=True, text=True)
    assert r.returncode == 2
    assert r.stdout == ""
    assert "git diff no-such-branch failed" in r.stderr
