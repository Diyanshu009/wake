"""Static dependency analysis for a Python package.

Builds a graph whose nodes are functions, methods, classes and pytest items, and
whose edges mean "may cause this code to run". Names are resolved through
imports, relative imports, aliases, `from x import *` with `__all__`, package
re-exports, class hierarchies, `self.` / `cls.` / `super()`.

Two levels of precision:
  precise   only edges the resolver can prove
  fallback  also: an attribute it can't resolve (x.foo) links to every method named
            foo; implicit protocol calls (len(x), `for` loops, `in`, x[i], with,
            operators) link to every matching dunder method.
"""
from __future__ import annotations

import ast
import os
from collections import defaultdict
from dataclasses import dataclass, field

FIXTURE_HINTS = ("fixture",)

# Fallback rules (bit flags) for what static resolution can't prove.
ATTR_BY_NAME = 1   # x.foo with unknown x -> every method named foo
IMPLICIT = 2       # len(x), for, in, x[i], with, operators -> matching dunder methods
INSTANCE = 4       # referencing a class -> all of its dunder methods (instances flow anywhere)
ALL = ATTR_BY_NAME | IMPLICIT | INSTANCE
SETUP_NAMES = ("setup_method", "setup_class", "setUp", "setUpClass", "setup", "teardown",
               "teardown_method", "teardown_class", "tearDown", "tearDownClass")
IMPLICIT_CALLS = {
    "len": ("__len__",), "bool": ("__bool__", "__len__"), "hash": ("__hash__",),
    "iter": ("__iter__",), "next": ("__next__",), "reversed": ("__reversed__", "__len__", "__getitem__"),
    "repr": ("__repr__",), "str": ("__str__", "__repr__"), "format": ("__format__",),
    "list": ("__iter__",), "tuple": ("__iter__",), "set": ("__iter__",), "frozenset": ("__iter__",),
    "dict": ("__iter__", "keys", "__getitem__"), "sorted": ("__iter__",), "sum": ("__iter__",),
    "min": ("__iter__",), "max": ("__iter__",), "any": ("__iter__",), "all": ("__iter__",),
    "enumerate": ("__iter__",), "zip": ("__iter__",), "map": ("__iter__",), "filter": ("__iter__",),
    "copy": ("__copy__",), "deepcopy": ("__deepcopy__",), "pickle": ("__reduce__", "__getstate__"),
}
BINOP_DUNDERS = {
    ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.Div: "truediv", ast.FloorDiv: "floordiv",
    ast.Mod: "mod", ast.Pow: "pow", ast.BitOr: "or", ast.BitAnd: "and", ast.BitXor: "xor",
    ast.LShift: "lshift", ast.RShift: "rshift", ast.MatMult: "matmul",
}
CMP_DUNDERS = {ast.Eq: "__eq__", ast.NotEq: "__ne__", ast.Lt: "__lt__", ast.LtE: "__le__",
               ast.Gt: "__gt__", ast.GtE: "__ge__"}


@dataclass
class Def:
    qname: str          # module + "." + co_qualname, e.g. pkg.mod.Graph.add_edge
    kind: str           # function | class
    module: str
    file: str           # path relative to the package's parent directory
    line: int           # first line incl. decorators (matches code.co_firstlineno)
    end: int
    node: ast.AST
    cls: str | None     # qname of the enclosing class, for methods
    is_fixture: bool = False
    autouse: bool = False


@dataclass
class Module:
    name: str
    file: str
    is_pkg: bool
    tree: ast.Module
    ns: dict = field(default_factory=dict)
    stars: list = field(default_factory=list)
    all: list | None = None
    imports: set = field(default_factory=set)


class Project:
    def __init__(self, pkg_dir: str):
        self.pkg_dir = os.path.abspath(pkg_dir)
        self.base = os.path.dirname(self.pkg_dir)
        self.modules: dict[str, Module] = {}
        self.defs: dict[str, Def] = {}
        self.class_members: dict[str, dict[str, str]] = defaultdict(dict)
        self.methods_by_name: dict[str, list[str]] = defaultdict(list)
        self.by_file: dict[str, list[Def]] = defaultdict(list)
        self.alias_group: dict[str, set[str]] = defaultdict(set)  # qname -> other methods bound to the same name
        self._memo: dict = {}
        self.var_values: dict[tuple[str, str], list] = {}
        self._var_targets: dict = {}
        self._base_cache: dict[str, list[str]] = {}
        self._load()

    # ---------------- loading ----------------

    def _load(self):
        for d, _, files in os.walk(self.pkg_dir):
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(d, fn)
                rel = os.path.relpath(path, self.base)
                parts = rel[:-3].split(os.sep)
                is_pkg = parts[-1] == "__init__"
                if is_pkg:
                    parts = parts[:-1]
                name = ".".join(parts)
                try:
                    with open(path, encoding="utf-8") as fh:
                        tree = ast.parse(fh.read(), filename=rel)
                except (SyntaxError, UnicodeDecodeError):
                    continue
                self.modules[name] = Module(name, rel, is_pkg, tree)
        for m in self.modules.values():
            self._collect_defs(m, m.tree.body, "", None)
            self._build_ns(m, m.tree.body)
        self._class_aliases()
        for lst in self.by_file.values():
            lst.sort(key=lambda d: (d.line, -d.end))

    def _collect_defs(self, m: Module, body, prefix: str, cls: str | None):
        for st in body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = prefix + st.name
                line = min([st.lineno] + [dec.lineno for dec in st.decorator_list])
                kind = "class" if isinstance(st, ast.ClassDef) else "function"
                qname = f"{m.name}.{qual}"
                if qname in self.defs:
                    # Same name defined twice (e.g. in different `if` branches): either may be
                    # live at runtime, so keep both and link them.
                    k = 2
                    while f"{qname}#{k}" in self.defs:
                        k += 1
                    alt = f"{qname}#{k}"
                    self.alias_group[qname].add(alt)
                    self.alias_group[alt].add(qname)
                    qname = alt
                d = Def(qname, kind, m.name, m.file, line, st.end_lineno, st, cls)
                if kind == "function":
                    for dec in st.decorator_list:
                        src = ast.unparse(dec)
                        if any(h in src for h in FIXTURE_HINTS):
                            d.is_fixture = True
                            d.autouse = "autouse=True" in src
                self.defs[d.qname] = d
                self.by_file[m.file].append(d)
                if cls is not None:
                    self.class_members[cls][st.name] = d.qname
                    if kind == "function":
                        self.methods_by_name[st.name].append(d.qname)
                if kind == "class":
                    self._collect_defs(m, st.body, qual + ".", d.qname)
                else:
                    self._collect_defs(m, st.body, qual + ".<locals>.", None)
            elif isinstance(st, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                for block in _blocks(st):
                    self._collect_defs(m, block, prefix, cls)

    def _class_aliases(self):
        """`__call__ = a if cond else b` in a class body binds __call__ to a and/or b."""
        for cls_q, members in list(self.class_members.items()):
            d = self.defs.get(cls_q)
            if d is None or not isinstance(d.node, ast.ClassDef):
                continue
            for st in d.node.body:
                if isinstance(st, ast.Assign):
                    targets, value = st.targets, st.value
                elif isinstance(st, ast.AnnAssign) and st.value is not None:
                    targets, value = [st.target], st.value
                else:
                    continue
                bound = [members[n.id] for n in ast.walk(value)
                         if isinstance(n, ast.Name) and n.id in members and self.defs[members[n.id]].kind == "function"]
                for t in targets:
                    if isinstance(t, ast.Name) and bound and t.id not in members:
                        members[t.id] = bound[0]
                        self.alias_group[bound[0]].update(bound)
                        self.methods_by_name[t.id].extend(bound)

    def _abs_module(self, m: Module, module: str | None, level: int) -> str:
        if not level:
            return module or ""
        base = m.name.split(".") if m.is_pkg else m.name.split(".")[:-1]
        base = base[: len(base) - (level - 1)] if level > 1 else base
        return ".".join(base + ([module] if module else []))

    def _build_ns(self, m: Module, body):
        for st in body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                m.ns[st.name] = ("def", f"{m.name}.{st.name}")
            elif isinstance(st, ast.Import):
                for a in st.names:
                    m.imports.add(a.name)
                    if a.asname:
                        m.ns[a.asname] = ("mod", a.name)
                    else:
                        m.ns[a.name.split(".")[0]] = ("mod", a.name.split(".")[0])
            elif isinstance(st, ast.ImportFrom):
                src = self._abs_module(m, st.module, st.level)
                m.imports.add(src)
                for a in st.names:
                    if a.name == "*":
                        m.stars.append(src)
                    else:
                        m.ns[a.asname or a.name] = ("ref", src, a.name)
                        if f"{src}.{a.name}" in self.modules:
                            m.imports.add(f"{src}.{a.name}")
            elif isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = st.targets if isinstance(st, ast.Assign) else [st.target]
                for t in targets:
                    if not isinstance(t, ast.Name) or st.value is None:
                        continue
                    if t.id == "__all__" and isinstance(st.value, (ast.List, ast.Tuple)):
                        names = [e.value for e in st.value.elts if isinstance(e, ast.Constant)]
                        m.all = (m.all or []) + names if isinstance(st, ast.AugAssign) else names
                    elif isinstance(st.value, (ast.Name, ast.Attribute)) and not isinstance(st, ast.AugAssign):
                        m.ns[t.id] = ("expr", st.value)
                    elif t.id != "__all__":
                        # a module-level variable (dict of functions, list of test inputs, ...)
                        prev = self.var_values.get((m.name, t.id))
                        self.var_values[(m.name, t.id)] = (prev or []) + [st.value]
                        m.ns.setdefault(t.id, ("var", t.id))
            elif isinstance(st, (ast.If, ast.Try, ast.With)):
                for block in _blocks(st):
                    self._build_ns(m, block)

    # ---------------- name resolution ----------------

    def resolve_name(self, modname: str, name: str, seen=None):
        key = (modname, name)
        if key in self._memo:
            return self._memo[key]
        seen = seen or set()
        if key in seen:
            return None
        seen.add(key)
        m = self.modules.get(modname)
        r = None
        if m is not None:
            t = m.ns.get(name)
            if t is not None:
                if t[0] == "def":
                    r = t
                elif t[0] == "mod":
                    r = t if t[1] in self.modules else None
                elif t[0] == "ref":
                    r = self.resolve_member(("mod", t[1]), t[2], seen)
                elif t[0] == "expr":
                    r = self.resolve_expr(modname, t[1], frozenset(), seen)
                elif t[0] == "var":
                    r = ("var", modname, t[1])
            if r is None:
                for s in m.stars:
                    sm = self.modules.get(s)
                    if sm is None:
                        continue
                    exported = name in sm.all if sm.all is not None else not name.startswith("_")
                    if exported and (r := self.resolve_name(s, name, seen)):
                        break
            if r is None and f"{modname}.{name}" in self.modules:
                r = ("mod", f"{modname}.{name}")
        self._memo[key] = r
        return r

    def resolve_member(self, target, attr: str, seen=None):
        if target is None:
            return None
        if target[0] == "mod":
            return self.resolve_name(target[1], attr, seen) if target[1] in self.modules else None
        d = self.defs.get(target[1])
        if d is not None and d.kind == "class":
            q = self.class_member(d.qname, attr)
            return ("def", q) if q else None
        return None

    def bases(self, cls_q: str) -> list[str]:
        if cls_q in self._base_cache:
            return self._base_cache[cls_q]
        self._base_cache[cls_q] = []
        d = self.defs.get(cls_q)
        if d is None or not isinstance(d.node, ast.ClassDef):
            return []  # name reused for a non-class (e.g. defined in different `if` branches)
        out = []
        for b in d.node.bases:
            r = self.resolve_expr(d.module, b, frozenset())
            if r and r[0] == "def" and self.defs.get(r[1]) and self.defs[r[1]].kind == "class":
                out.append(r[1])
        self._base_cache[cls_q] = out
        return out

    def class_member(self, cls_q: str, attr: str, depth=0) -> str | None:
        if depth > 30:
            return None
        q = self.class_members.get(cls_q, {}).get(attr)
        if q:
            return q
        for b in self.bases(cls_q):
            if q := self.class_member(b, attr, depth + 1):
                return q
        return None

    def resolve_expr(self, modname: str, expr, local_names, seen=None, trail=None, overlay=None):
        """Resolve a Name/Attribute chain. Appends every resolved prefix to `trail`.
        `overlay` maps names imported inside the current function to their targets."""
        if isinstance(expr, ast.Name):
            if overlay and expr.id in overlay:
                r = overlay[expr.id]
            elif expr.id in local_names:
                return None
            else:
                r = self.resolve_name(modname, expr.id, seen)
        elif isinstance(expr, ast.Attribute):
            base = self.resolve_expr(modname, expr.value, local_names, seen, trail, overlay)
            r = self.resolve_member(base, expr.attr, seen)
        else:
            return None
        if r is not None and trail is not None:
            trail.append(r)
        return r

    # ---------------- edges ----------------

    def def_at(self, file: str, line: int) -> Def | None:
        """Innermost def whose line range contains `line` (maps traced code objects)."""
        best = None
        for d in self.by_file.get(file, ()):
            if d.line <= line <= d.end and (best is None or d.line >= best.line):
                best = d
        return best

    def edges(self, d: Def, fallback: int) -> set[str]:
        out: set[str] = set()
        m = d.module
        node = d.node
        if d.kind == "class":
            for e in node.bases + node.decorator_list + [k.value for k in node.keywords]:
                self._refs(e, m, frozenset(), None, out, fallback)
            out |= self._decorator_extras(d)
            # names bound in the class body are visible to the rest of the class body
            scope = {name: ("def", q) for name, q in self.class_members.get(d.qname, {}).items()}
            for st in node.body:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for e in _defaults(st):
                        self._refs(e, m, frozenset(), d.qname, out, fallback, overlay=scope)
                elif not isinstance(st, ast.ClassDef):
                    self._refs(st, m, frozenset(), d.qname, out, fallback, overlay=scope)
            out |= self.ctor_methods(d.qname)
            return out
        # A decorated function is replaced by whatever the decorator returns, so
        # running it runs the decorator's wrapper too.
        outer_scope = {}
        if d.cls:
            outer_scope = {n: ("def", q) for n, q in self.class_members.get(d.cls, {}).items()}
        for e in node.decorator_list:
            self._refs(e, m, frozenset(), None, out, fallback, overlay=outer_scope)
        out |= self._decorator_extras(d)
        local_names = _locals(node)
        overlay = self._local_imports(d)
        for t in overlay.values():
            self._add_target(t, out, fallback)
        for st in node.body:
            self._refs(st, m, local_names, d.cls, out, fallback, first_arg=_first_arg(node), overlay=overlay)
        # nested defs belong to this function's execution
        for sub in self.by_file[d.file]:
            if sub is not d and sub.qname.startswith(d.qname + ".<locals>."):
                rest = sub.qname[len(d.qname) + len(".<locals>."):]
                if ".<locals>." not in rest and "." not in rest:
                    out.add(sub.qname)
        return out

    def _decorator_extras(self, d: Def) -> set[str]:
        """If a decorator is a class (or a call that builds one), its instance stands in
        for the decorated object: calling or accessing it runs __call__ / __get__."""
        out = set()
        for dec in d.node.decorator_list:
            target = dec.func if isinstance(dec, ast.Call) else dec
            r = self.resolve_expr(d.module, target, frozenset())
            if r and r[0] == "def" and self.defs[r[1]].kind == "class":
                for name in ("__call__", "__get__", "__set_name__"):
                    if q := self.class_member(r[1], name):
                        out.add(q)
                        out.update(self.alias_group.get(q, ()))
        return out

    def descriptor_methods(self) -> dict[str, set[str]]:
        """attribute name -> __get__/__set__/__delete__ of descriptor objects stored
        under that name in some class body (e.g. `_node = _CachedPropertyResetterNode()`)."""
        if hasattr(self, "_descr"):
            return self._descr
        self._descr = defaultdict(set)
        for d in list(self.defs.values()):
            if d.kind != "class" or not isinstance(d.node, ast.ClassDef):
                continue
            for st in d.node.body:
                if not (isinstance(st, ast.Assign) and isinstance(st.value, ast.Call)):
                    continue
                r = self.resolve_expr(d.module, st.value.func, frozenset())
                if not (r and r[0] == "def" and self.defs[r[1]].kind == "class"):
                    continue
                ms = {q for name in ("__get__", "__set__", "__delete__")
                      if (q := self.class_member(r[1], name))}
                if ms:
                    for t in st.targets:
                        if isinstance(t, ast.Name):
                            self._descr[t.id] |= ms
        return self._descr

    def _var_deps(self, modname: str, name: str, fallback: int) -> set[str]:
        """Everything a module-level variable's value refers to (computed once, cycle-safe)."""
        key = (modname, name, fallback)
        if key in self._var_targets:
            return self._var_targets[key]
        self._var_targets[key] = set()
        out: set[str] = set()
        for value in self.var_values.get((modname, name), ()):
            self._refs(value, modname, frozenset(), None, out, fallback)
        self._var_targets[key] = out
        return out

    def ctor_methods(self, cls_q: str) -> set[str]:
        out = {cls_q}
        for name in ("__init__", "__new__", "__post_init__", "__init_subclass__", "__set_name__"):
            if q := self.class_member(cls_q, name):
                out.add(q)
        return out

    def _add_target(self, r, out: set, fallback: int):
        if r is not None and r[0] == "var":
            out |= self._var_deps(r[1], r[2], fallback)
            return
        if r is None or r[0] != "def":
            return
        d = self.defs.get(r[1])
        if d is None:
            return
        out.add(d.qname)
        out.update(self.alias_group.get(d.qname, ()))
        if d.kind == "class":
            out |= self.ctor_methods(d.qname)
            if fallback & INSTANCE:  # an instance may flow anywhere: its protocol methods may run
                for name, q in self.class_members.get(d.qname, {}).items():
                    if name.startswith("__") and name.endswith("__"):
                        out.add(q)

    def _local_imports(self, d: Def) -> dict:
        mod = self.modules[d.module]
        overlay = {}
        stack = list(d.node.body)
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(n, ast.Import):
                for a in n.names:
                    full = a.name if a.asname else a.name.split(".")[0]
                    if full in self.modules:
                        overlay[a.asname or full] = ("mod", full)
            elif isinstance(n, ast.ImportFrom):
                src = self._abs_module(mod, n.module, n.level)
                for a in n.names:
                    if a.name != "*" and (r := self.resolve_member(("mod", src), a.name)):
                        overlay[a.asname or a.name] = r
            stack.extend(ast.iter_child_nodes(n))
        return overlay

    def _refs(self, tree, m, local_names, cls, out, fallback, first_arg=None, overlay=None):
        stack = [tree]
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n is not tree:
                stack.extend(n.decorator_list)
                if not isinstance(n, ast.ClassDef):
                    stack.extend(_defaults(n))
                else:
                    stack.extend(n.bases)
                continue
            if isinstance(n, ast.Attribute):
                out.update(self.descriptor_methods().get(n.attr, ()))
            if isinstance(n, (ast.Name, ast.Attribute)) and isinstance(n.ctx, ast.Load):
                self._chain(n, m, local_names, cls, out, fallback, first_arg, stack, overlay)
                continue
            if isinstance(n, ast.Attribute):  # store / del: property setters and deleters
                if isinstance(n.value, ast.Name) and cls and n.value.id == first_arg:
                    if q := self.class_member(cls, n.attr):
                        self._add_target(("def", q), out, fallback)
                elif fallback & ATTR_BY_NAME:
                    self._by_name(n.attr, out)
                stack.append(n.value)
                continue
            if fallback & IMPLICIT:
                self._implicit(n, out)
            stack.extend(ast.iter_child_nodes(n))

    def _chain(self, n, m, local_names, cls, out, fallback, first_arg, stack, overlay=None):
        # self.x / cls.x inside a method: look up the enclosing class hierarchy
        if (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and cls
                and n.value.id == first_arg):
            q = self.class_member(cls, n.attr)
            if q:
                self._add_target(("def", q), out, fallback)
            elif fallback & ATTR_BY_NAME:
                self._by_name(n.attr, out)
            return
        # super().x
        if (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Call)
                and isinstance(n.value.func, ast.Name) and n.value.func.id == "super" and cls):
            for b in self.bases(cls):
                if q := self.class_member(b, n.attr):
                    self._add_target(("def", q), out, fallback)
                    break
            else:
                if fallback & ATTR_BY_NAME:
                    self._by_name(n.attr, out)
            return
        trail: list = []
        r = self.resolve_expr(m, n, local_names, None, trail, overlay)
        for t in trail:
            self._add_target(t, out, fallback)
        if r is None and isinstance(n, ast.Attribute):
            if fallback & ATTR_BY_NAME:
                self._by_name(n.attr, out)
            stack.append(n.value)

    def _by_name(self, attr: str, out: set):
        out.update(self.methods_by_name.get(attr, ()))
        for cls_q, members in self.class_members.items():
            q = members.get(attr)
            if q and self.defs[q].kind == "class":
                out.add(q)

    def _implicit(self, n, out):
        names: tuple = ()
        if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute)):
            fname = n.func.id if isinstance(n.func, ast.Name) else n.func.attr
            names = IMPLICIT_CALLS.get(fname, ()) + ("__call__",)
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            names = ("__iter__", "__next__")
        elif isinstance(n, ast.Compare):
            names = tuple(CMP_DUNDERS.get(type(op), "__contains__") if not isinstance(op, (ast.Is, ast.IsNot))
                          else "__eq__" for op in n.ops)
            if any(isinstance(op, (ast.In, ast.NotIn)) for op in n.ops):
                names += ("__contains__", "__iter__")
        elif isinstance(n, ast.Subscript):
            names = {ast.Load: ("__getitem__", "__class_getitem__"), ast.Store: ("__setitem__",),
                     ast.Del: ("__delitem__",)}[type(n.ctx)]
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            names = ("__enter__", "__exit__")
        elif isinstance(n, (ast.BinOp, ast.AugAssign)):
            op = BINOP_DUNDERS.get(type(n.op))
            if op:
                names = (f"__{op}__", f"__r{op}__", f"__i{op}__")
        elif isinstance(n, ast.UnaryOp):
            names = {ast.Not: ("__bool__", "__len__"), ast.USub: ("__neg__",), ast.Invert: ("__invert__",)}.get(
                type(n.op), ())
        elif isinstance(n, (ast.If, ast.While, ast.IfExp, ast.BoolOp)):
            names = ("__bool__", "__len__")
        elif isinstance(n, ast.FormattedValue):
            names = ("__format__", "__str__", "__repr__")
        for name in names:
            out.update(self.methods_by_name.get(name, ()))

    # ---------------- tests ----------------

    def test_entry(self, nodeid: str) -> set[str] | None:
        """Defs a pytest item starts from: the test itself, class setup, fixtures."""
        path, _, rest = nodeid.partition("::")
        parts = [p.split("[")[0] for p in rest.split("::")]
        mod = self.module_for_file(path)
        if mod is None:
            return None
        if len(parts) == 1:
            r = self.resolve_name(mod, parts[0])
            cls_q = None
        else:
            r0 = self.resolve_name(mod, parts[0])
            if not r0 or r0[0] != "def":
                return None
            cls_q = r0[1]
            q = self.class_member(cls_q, parts[-1])
            r = ("def", q) if q else None
        if not r or r[0] != "def":
            return None
        entry = {r[1]}
        if cls_q:
            for s in SETUP_NAMES:
                if q := self.class_member(cls_q, s):
                    entry.add(q)
        test_def = self.defs[r[1]]
        args = [a.arg for a in test_def.node.args.args if a.arg not in ("self", "cls")] \
            if test_def.kind == "function" else []
        for fx in self.fixtures_visible(path):
            if fx.node.name in args or fx.autouse:
                entry.add(fx.qname)
        return entry

    def module_for_file(self, rel: str) -> str | None:
        rel = rel.replace("/", os.sep)
        for m in self.modules.values():
            if m.file == rel:
                return m.name
        return None

    def fixtures_visible(self, rel: str):
        d = os.path.dirname(rel)
        files = [rel]
        while d.startswith(os.path.basename(self.pkg_dir)):
            files.append(os.path.join(d, "conftest.py"))
            d = os.path.dirname(d)
        for f in files:
            for x in self.by_file.get(f, ()):
                if x.is_fixture:
                    yield x


def _blocks(st):
    if isinstance(st, ast.If):
        return [st.body, st.orelse]
    if isinstance(st, ast.Try):
        return [st.body, st.orelse, st.finalbody] + [h.body for h in st.handlers]
    if isinstance(st, (ast.With, ast.For, ast.While)):
        return [st.body] + ([st.orelse] if hasattr(st, "orelse") else [])
    return []


def _defaults(fn):
    a = fn.args
    return [x for x in a.defaults + a.kw_defaults if x is not None]


def _first_arg(fn):
    a = fn.args.posonlyargs + fn.args.args
    return a[0].arg if a else None


def _locals(fn) -> frozenset:
    names = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}
    if fn.args.vararg:
        names.add(fn.args.vararg.arg)
    if fn.args.kwarg:
        names.add(fn.args.kwarg.arg)
    declared_global = set()
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
            continue
        if isinstance(n, ast.Global):
            declared_global.update(n.names)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            names.add(n.id)
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                names.add((a.asname or a.name).split(".")[0])
        stack.extend(ast.iter_child_nodes(n))
    return frozenset(names - declared_global)
