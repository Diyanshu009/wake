"""pytest plugin: record which functions each test executes (dynamic ground truth).

Uses sys.monitoring (PEP 669). Each code object reports its first PY_START per test,
then disables itself until the next test, so the overhead is one callback per
(test, function) pair rather than one per call.

    python -m pytest -p wake.trace_plugin --wake-out=trace.json --wake-root=<pkg dir> ...
"""
from __future__ import annotations

import json
import os
import sys
import time

import pytest

TOOL = 3  # sys.monitoring tool id slot reserved for "optimizers"/custom tools; unlikely to clash in tests

_root = ""
_out = ""
_current: set | None = None
_per_test: dict[str, list] = {}
_durations: dict[str, float] = {}


def _on_start(code, offset):
    if _current is not None and code.co_filename.startswith(_root):
        _current.add((code.co_filename, code.co_firstlineno, code.co_qualname))
    return sys.monitoring.DISABLE


def pytest_addoption(parser):
    parser.addoption("--wake-out", default="trace.json")
    parser.addoption("--wake-root", default="")


def pytest_configure(config):
    global _root, _out
    _root = os.path.abspath(config.getoption("--wake-root") or os.getcwd())
    _out = config.getoption("--wake-out")
    sys.monitoring.use_tool_id(TOOL, "wake")
    sys.monitoring.register_callback(TOOL, sys.monitoring.events.PY_START, _on_start)
    sys.monitoring.set_events(TOOL, sys.monitoring.events.PY_START)





@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """Wrap setup, call and teardown so fixture code counts toward the test."""
    global _current
    _current = set()
    sys.monitoring.restart_events()  # re-arm code objects disabled during the previous test
    t0 = time.perf_counter()
    yield
    _durations[item.nodeid] = time.perf_counter() - t0
    _per_test[item.nodeid] = sorted(
        [os.path.relpath(f, os.path.dirname(_root)), line, q] for f, line, q in _current
    )
    _current = None


def pytest_unconfigure(config):
    sys.monitoring.set_events(TOOL, 0)
    sys.monitoring.free_tool_id(TOOL)
    with open(_out, "w") as fh:
        json.dump({**_per_test, "__durations__": _durations}, fh)
