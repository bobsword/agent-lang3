"""Static analysis and query lowering for the AL Python backend."""

from __future__ import annotations

import ast
import copy

from .typesys import compatible, split_type, substitute, union_of

ANY = "Any"
NONE = "None"


def annotation(node):
    return ast.unparse(node).replace(" ", "") if node is not None else ANY


def variable(t=ANY):
    return {"kind": "var", "type": t}


def sig(params, ret=ANY, generics=()):
    return {"kind": "function", "params": params, "return": ret, "generics": list(generics)}


def join(types):
    ts = list(dict.fromkeys(types))
    return union_of(ts) if ts else ANY


def as_type(s):
    return s.get("type", ANY) if s.get("kind") in ("var", "class", "agent", "alias") else ANY


class Checker:
    def __init__(self, filename, module_name, symbols, imports):
        self.filename = filename
        self.module = module_name
        self.symbols = copy.deepcopy(symbols)
        self.imports = copy.deepcopy(imports)
        self.scopes = [self.symbols, {}]
        self.classes = {}
        self.current_class = None
        self.expected_return = None
        self.globals = set()
        self.nonlocals = set()
        self.assigned = set()
        self.loop = 0
        self.type_names = {}
        self.type_params = set()
        self.active_generics = ()
        self.type_arities = {"list": 1, "dict": 2}
        self.inferred = {}
        self._collect_classes(self.symbols)
        self._collect_classes(self.imports)

    def _collect_classes(self, syms):
        for s in syms.values():
            if s.get("kind") in ("class", "agent"):
                self.classes[s.get("type", ANY)] = s
            elif s.get("kind") == "module":
                self._collect_classes(s.get("members", {}))

    def error(self, node, message):
        raise SyntaxError(
            message,
            (self.filename, getattr(node, "lineno", 1), getattr(node, "col_offset", 0) + 1, ""),
        )

    def lookup(self, name, node, missing=True):
        for scope in reversed(self.scopes):
            if name in scope:
                if scope[name].get("uninitialized") and missing:
                    if scope is self.scopes[-1]:
                        self.error(node, f"Local '{name}' read before assignment")
                return scope[name]
        if name in self.imports:
            return self.imports[name]
        if name in BUILTINS:
            return BUILTINS[name]
        if missing:
            self.error(node, f"Undefined name '{name}'")
        return variable()

    def require(self, node, actual, expected):
        if not compatible(actual, expected):
            self.error(node, f"Expected {expected}, got {actual}")

    def ann(self, node):
        if node is None:
            return ANY
        if isinstance(node, ast.Constant):
            return str(node.value) if node.value is not None else NONE
        if isinstance(node, ast.Name):
            if node.id in self.type_params:
                return node.id
            if node.id == "number":
                return "float|int"
            if node.id in self.type_names:
                return self.type_names[node.id]
            if not any(node.id in s for s in [*self.scopes, self.imports, BUILTINS]):
                self.error(node, f"Unknown type '{node.id}'")
            sym = self.lookup(node.id, node, False)
            return (
                sym.get("type", node.id)
                if sym.get("kind") in ("class", "agent", "alias")
                else node.id
            )
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            mod = self.lookup(node.value.id, node, False)
            member = mod.get("members", {}).get(node.attr, {})
            if member.get("kind") in ("class", "agent", "alias"):
                return member["type"]
        if isinstance(node, ast.Subscript):
            args = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            values = [self.ann(a) for a in args]
            if isinstance(node.value, ast.Name):
                sym = self.lookup(node.value.id, node, False)
                arity = self.type_arities.get(node.value.id)
                if arity is None and sym.get("kind") in ("class", "agent", "alias"):
                    arity = len(sym.get("generics", []))
                if arity is not None and arity != len(values):
                    self.error(node, f"{node.value.id} takes {arity} type arguments")
                if sym.get("kind") == "alias":
                    return substitute(sym["type"], dict(zip(sym.get("generics", []), values)))
            return self.ann(node.value) + "[" + ",".join(values) + "]"
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return union_of([self.ann(node.left), self.ann(node.right)])
        if isinstance(node, ast.Tuple):
            return "tuple[" + ",".join(self.ann(a) for a in node.elts) + "]"
        return annotation(node)

    def signature(self, node, method=False):
        args = node.args
        defaults = len(args.defaults)
        allargs = args.posonlyargs + args.args
        params = [
            [a.arg, self.ann(a.annotation), i >= len(allargs) - defaults]
            for i, a in enumerate(allargs)
        ]
        if method and params and params[0][0] == "self":
            params = params[1:]
        s = sig(params, self.ann(node.returns), [p.name for p in getattr(node, "type_params", [])])
        s["doc"] = ast.get_docstring(node) or ""
        return s

    def declare(self, node, dynamic=False):
        if isinstance(node, ast.TypeAlias):
            return node.name.id, {
                "kind": "alias",
                "type": self.ann(node.value),
                "generics": [p.name for p in node.type_params],
            }
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node.name, self.signature(node)
        if isinstance(node, ast.ClassDef):
            typ = f"{self.module}.{node.name}"
            s = {
                "kind": "agent" if getattr(node, "is_agent", False) else "class",
                "type": typ,
                "fields": {},
                "methods": {},
                "attrs": {},
                "generics": [p.name for p in getattr(node, "type_params", [])],
                "doc": ast.get_docstring(node) or "",
            }
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    s["methods"][item.name] = self.signature(item, True)
                    for sub in ast.walk(item):
                        if isinstance(sub, ast.Assign):
                            for t in sub.targets:
                                if (
                                    isinstance(t, ast.Attribute)
                                    and isinstance(t.value, ast.Name)
                                    and t.value.id == "self"
                                ):
                                    s["fields"].setdefault(t.attr, ANY)
                        if (
                            isinstance(sub, ast.AnnAssign)
                            and isinstance(sub.target, ast.Attribute)
                            and isinstance(sub.target.value, ast.Name)
                            and sub.target.value.id == "self"
                        ):
                            s["fields"][sub.target.attr] = self.ann(sub.annotation)
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    if item.value is None:
                        s["fields"][item.target.id] = self.ann(item.annotation)
                    else:
                        s["attrs"][item.target.id] = self.ann(item.annotation)
                elif isinstance(item, ast.Assign):
                    for t in item.targets:
                        if isinstance(t, ast.Name):
                            s["attrs"][t.id] = ANY
            self.classes[typ] = s
            return node.name, s
        return None

    def collect(self, body, scope, strict=False):
        for node in body:
            result = self.declare(node)
            if result:
                name, symbol = result
                if strict and (name in scope or name in self.imports):
                    self.error(node, f"Symbol '{name}' is already defined")
                scope[name] = symbol

    def check(self, tree, fragment=None):
        entry = None
        body = tree.body
        self.scopes = [self.symbols]
        for node in ast.walk(tree):
            self.type_params.update(p.name for p in getattr(node, "type_params", []))
        for node in body:
            if isinstance(node, ast.ClassDef):
                self.type_arities[node.name] = len(node.type_params)
                self.type_names[node.name] = f"{self.module}.{node.name}"
            if isinstance(node, ast.TypeAlias):
                self.type_arities[node.name.id] = len(node.type_params)
        for node in body:
            if isinstance(node, ast.ClassDef) and node.name not in self.symbols:
                self.type_names[node.name] = f"{self.module}.{node.name}"
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name) and target.id not in self.symbols:
                        typ = (
                            self.ann(node.annotation)
                            if isinstance(node, ast.AnnAssign)
                            else literal_type(node.value)
                        )
                        self.symbols[target.id] = variable(typ)
        if fragment is not None:
            if body and isinstance(body[-1], ast.FunctionDef) and body[-1].name == "_al_entry":
                entry = body[-1]
                body = body[:-1]
            self.collect(body, self.symbols, True)
        else:
            self.collect(body, self.symbols)
        self.scopes = [self.symbols]
        for n in body:
            self.statement(n)
        if entry:
            agent, params, expected = fragment
            self.function(
                entry,
                sig(
                    [["self", agent, False], ["prompt", "str", False], ["params", params, False]],
                    expected,
                ),
            )
        return {**self.imports, **self.symbols}

    def runtime_type(self, typ):
        """Specialize reflection and query metadata at a generic call site."""
        if not self.active_generics:
            return ast.Constant(typ)
        return ast.Call(
            ast.Name("_al_specialize", ast.Load()),
            [ast.Constant(typ), ast.Name("_al_types", ast.Load())],
            [],
        )

    def function(self, node, symbol=None):
        s = symbol or self.signature(node)
        args = node.args.posonlyargs + node.args.args
        for param, default in zip(args[len(args) - len(node.args.defaults) :], node.args.defaults):
            self.require(
                default, self.expr(default, self.ann(param.annotation)), self.ann(param.annotation)
            )
        for param, default in zip(node.args.kwonlyargs, node.args.kw_defaults):
            if default is not None and param.annotation:
                self.require(
                    default,
                    self.expr(default, self.ann(param.annotation)),
                    self.ann(param.annotation),
                )
        saved = self.expected_return, self.globals, self.nonlocals, self.assigned, self.loop
        self.expected_return = s.get("return", ANY)
        self.globals = set()
        self.nonlocals = set()
        self.assigned = set()
        self.loop = 0
        local = {}
        args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        for i, a in enumerate(args):
            t = self.ann(a.annotation)
            if a.arg == "self" and self.current_class:
                t = self.current_class
            elif a.arg in {p[0] for p in s.get("params", [])}:
                t = next(p[1] for p in s["params"] if p[0] == a.arg)
            local[a.arg] = variable(t)

        def statements(nodes):
            for child in nodes:
                if not isinstance(child, (ast.FunctionDef, ast.ClassDef)):
                    yield child
                    yield from statements(ast.iter_child_nodes(child))

        declarations = list(statements(node.body))
        declared_globals = {x for n in declarations if isinstance(n, ast.Global) for x in n.names}
        declared_nonlocals = {
            x for n in declarations if isinstance(n, ast.Nonlocal) for x in n.names
        }
        for global_name in declared_globals:
            if global_name not in self.symbols and global_name not in self.imports:
                self.error(node, f"Undeclared global '{global_name}'")
        self.globals.update(declared_globals)
        self.nonlocals.update(declared_nonlocals)
        for name in local_names(node.body) - set(local) - declared_globals - declared_nonlocals:
            local[name] = {**variable(), "uninitialized": True}
        outer_generics = self.active_generics
        if type_parameters := s.get("generics"):
            self.active_generics = tuple(type_parameters)
            node.args.kwonlyargs.append(ast.arg("_al_types"))
            node.args.kw_defaults.append(
                ast.Dict(
                    [ast.Constant(x) for x in type_parameters],
                    [ast.Constant(ANY) for _ in type_parameters],
                )
            )
        self.scopes.append(local)
        self.collect(node.body, local)
        for n in node.body:
            self.statement(n)
        if not terminates(node.body) and self.expected_return not in (ANY, NONE):
            self.require(node, NONE, self.expected_return)
        self.scopes.pop()
        self.active_generics = outer_generics
        self.expected_return, self.globals, self.nonlocals, self.assigned, self.loop = saved

    def assign(self, target, typ, node, declared=None):
        if isinstance(target, ast.Name):
            name = target.id
            scope = self.scopes[0] if name in self.globals else self.scopes[-1]
            if name in self.nonlocals:
                scope = next((s for s in reversed(self.scopes[1:-1]) if name in s), scope)
            old = scope.get(name)
            if declared:
                self.require(node, typ, declared)
                scope[name] = variable(declared)
            elif old and old.get("uninitialized"):
                scope[name] = variable(typ)
            elif old and old.get("kind") == "var":
                self.require(node, typ, old["type"])
                if old["type"] == ANY:
                    scope[name] = variable(typ)
            else:
                scope[name] = variable(typ)
            self.assigned.add(name)
        elif isinstance(target, (ast.Attribute, ast.Subscript)):
            self.require(node, typ, self.expr(target))
        elif isinstance(target, (ast.Tuple, ast.List)):
            base, args = split_type(typ)
            for i, item in enumerate(target.elts):
                self.assign(item, args[i] if base == "tuple" and i < len(args) else ANY, node)

    def statement(self, n):
        if isinstance(n, ast.TypeAlias):
            return
        if isinstance(n, ast.FunctionDef):
            self.function(n, self.lookup(n.name, n))
        elif isinstance(n, ast.ClassDef):
            s = self.lookup(n.name, n)
            old = self.current_class
            self.current_class = s["type"]
            for item in n.body:
                if isinstance(item, ast.FunctionDef):
                    self.function(item, s["methods"][item.name])
                elif isinstance(item, ast.Assign):
                    t = self.expr(item.value)
                    for target in item.targets:
                        if isinstance(target, ast.Name):
                            s["attrs"][target.id] = t
                elif isinstance(item, ast.AnnAssign) and item.value:
                    self.require(item, self.expr(item.value), self.ann(item.annotation))
            self.current_class = old
        elif isinstance(n, ast.AnnAssign):
            t = self.ann(n.annotation)
            if n.value is not None:
                self.assign(n.target, self.expr(n.value, t), n, t)
            elif isinstance(n.target, ast.Name):
                self.scopes[-1][n.target.id] = variable(t)
        elif isinstance(n, ast.Assign):
            expected = ANY
            if len(n.targets) == 1:
                target = n.targets[0]
                if isinstance(target, ast.Name):
                    scope = self.scopes[0] if target.id in self.globals else self.scopes[-1]
                    expected = scope.get(target.id, {}).get("type", ANY)
                elif isinstance(target, (ast.Attribute, ast.Subscript)):
                    expected = self.expr(target)
            t = self.expr(n.value, expected)
            for target in n.targets:
                self.assign(target, t, n)
        elif isinstance(n, ast.Return):
            t = self.expr(n.value, self.expected_return or ANY) if n.value else NONE
            if self.expected_return is not None:
                self.require(n, t, self.expected_return)
        elif isinstance(n, ast.Expr):
            self.expr(n.value)
        elif isinstance(n, (ast.If, ast.While)):
            self.expr(n.test)
            for item in n.body + n.orelse:
                self.statement(item)
        elif isinstance(n, (ast.For, ast.AsyncFor)):
            typ = self.expr(n.iter)
            base, args = split_type(typ)
            self.assign(n.target, args[0] if args else "str" if typ == "str" else ANY, n)
            for item in n.body + n.orelse:
                self.statement(item)
        elif isinstance(n, ast.Try):
            for item in n.body + n.orelse + n.finalbody:
                self.statement(item)
            for h in n.handlers:
                if h.type:
                    self.expr(h.type)
                if h.name:
                    self.scopes[-1][h.name] = variable("Exception")
                for item in h.body:
                    self.statement(item)
        elif isinstance(n, ast.Raise):
            if n.exc:
                self.expr(n.exc)
        elif isinstance(n, ast.Global):
            self.globals.update(n.names)
        elif isinstance(n, ast.Nonlocal):
            self.nonlocals.update(n.names)
        elif isinstance(n, (ast.Import, ast.ImportFrom, ast.Pass, ast.Break, ast.Continue)):
            pass
        else:
            self.error(n, f"Unsupported statement {type(n).__name__}")

    def expr(self, n, expected=ANY):
        # A receiver may be queried both for its value and for method dispatch.
        # Do not lower a generic invocation or inject Query arguments twice.
        if n not in self.inferred:
            self.inferred[n] = self._expr(n, expected)
        return self.inferred[n]

    def _expr(self, n, expected):
        if isinstance(n, ast.Constant):
            return NONE if n.value is None else type(n.value).__name__
        if isinstance(n, ast.Name):
            s = self.lookup(n.id, n)
            return as_type(s)
        if isinstance(n, ast.List):
            base, args = split_type(expected)
            if not n.elts:
                return expected if base == "list" else "list[Any]"
            ts = [self.expr(e, args[0] if base == "list" and args else ANY) for e in n.elts]
            return "list[" + join(ts) + "]"
        if isinstance(n, ast.Tuple):
            return "tuple[" + ",".join(self.expr(e) for e in n.elts) + "]"
        if isinstance(n, ast.Dict):
            keys = [self.expr(k) for k in n.keys if k is not None]
            vals = [self.expr(v) for v in n.values]
            base, args = split_type(expected)
            if not keys and base == "dict":
                return expected
            return f"dict[{join(keys)},{join(vals)}]"
        if isinstance(n, ast.Attribute):
            obj = self.expr(n.value)
            base, typeargs = split_type(obj)
            s = self.classes.get(base)
            if s:
                if n.attr in s.get("fields", {}):
                    return substitute(
                        s["fields"][n.attr], dict(zip(s.get("generics", []), typeargs))
                    )
                if n.attr in s.get("attrs", {}):
                    return s["attrs"][n.attr]
                if n.attr in s.get("methods", {}):
                    return "Callable"
                if s["kind"] == "agent" and n.attr == "model":
                    return "Model"
                if s["kind"] == "agent" and n.attr == "query":
                    return "Callable"
                self.error(n, f"{obj} has no member '{n.attr}'")
            sym = self.resolve(n)
            return as_type(sym) if sym else ANY
        if isinstance(n, ast.Subscript):
            typ = self.expr(n.value)
            if isinstance(n.slice, ast.Slice):
                for bound in (n.slice.lower, n.slice.upper, n.slice.step):
                    if bound is not None:
                        self.expr(bound)
                return typ
            index = self.expr(n.slice)
            base, args = split_type(typ)
            if base == "dict" and len(args) == 2:
                self.require(n.slice, index, args[0])
                return args[1]
            if base in ("list", "tuple", "str"):
                self.require(n.slice, index, "int")
            if (
                base == "tuple"
                and isinstance(n.slice, ast.Constant)
                and isinstance(n.slice.value, int)
            ):
                try:
                    return args[n.slice.value]
                except IndexError:
                    return ANY
            return args[0] if args else "str" if typ == "str" else ANY
        if isinstance(n, ast.Call):
            return self.call(n, expected)
        if isinstance(n, ast.BinOp):
            a, b = self.expr(n.left), self.expr(n.right)
            if isinstance(n.op, ast.Mult):
                for seq, factor in ((a, b), (b, a)):
                    if split_type(seq)[0] in ("str", "list", "tuple") and factor in ("int", "bool"):
                        return seq
            if isinstance(n.op, ast.Mod) and a == "str":
                return "str"
            if isinstance(n.op, ast.Add) and split_type(a)[0] == split_type(b)[0] == "list":
                return "list[" + join(split_type(a)[1] + split_type(b)[1]) + "]"
            if isinstance(n.op, ast.Div):
                return "float" if a in ("int", "float") and b in ("int", "float") else ANY
            if a == b:
                if a == "str" and not isinstance(n.op, ast.Add):
                    self.error(n, "Invalid string operator")
                if split_type(a)[0] == "list" and not isinstance(n.op, ast.Add):
                    self.error(n, "Invalid list operator")
                return a
            if a in ("int", "float", "bool") and b in ("int", "float", "bool"):
                return "float" if "float" in (a, b) else "int"
            if "Any" not in (a, b):
                self.error(n, f"Unsupported operator for {a} and {b}")
            return ANY
        if isinstance(n, ast.UnaryOp):
            operand = self.expr(n.operand)
            return "bool" if isinstance(n.op, ast.Not) else operand
        if isinstance(n, ast.Compare):
            self.expr(n.left)
            for x in n.comparators:
                self.expr(x)
            return "bool"
        if isinstance(n, ast.BoolOp):
            return join([self.expr(x) for x in n.values])
        if isinstance(n, ast.IfExp):
            self.expr(n.test)
            return join([self.expr(n.body, expected), self.expr(n.orelse, expected)])
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                if isinstance(v, ast.FormattedValue):
                    self.expr(v.value)
            return "str"
        if isinstance(n, ast.Slice):
            return ANY
        self.error(n, f"Unsupported expression {type(n).__name__}")

    def resolve(self, n):
        if isinstance(n, ast.Name):
            return self.lookup(n.id, n)
        if isinstance(n, ast.Attribute):
            if isinstance(n.value, (ast.Name, ast.Attribute)):
                base = self.resolve(n.value)
                if base and base.get("kind") == "module":
                    members = base.get("members", {})
                    if n.attr not in members and not base.get("open"):
                        self.error(n, f"Module has no member '{n.attr}'")
                    return members.get(n.attr, variable())
            base, typeargs = split_type(self.expr(n.value))
            if base == "list" and typeargs:
                element = typeargs[0]
                if n.attr in ("append", "remove"):
                    return sig([["value", element, False]], NONE)
                if n.attr == "insert":
                    return sig([["index", "int", False], ["value", element, False]], NONE)
                if n.attr == "pop":
                    return sig([["index", "int", True]], element)
            cls = self.classes.get(base)
            if cls:
                method = cls.get("methods", {}).get(n.attr)
                bindings = dict(zip(cls.get("generics", []), typeargs))
                if method:
                    method = copy.deepcopy(method)
                    method["params"] = [
                        [p, substitute(t, bindings), d] for p, t, d in method.get("params", [])
                    ]
                    method["return"] = substitute(method.get("return", ANY), bindings)
                    return method
                if n.attr in cls.get("fields", {}) or n.attr in cls.get("attrs", {}):
                    return variable(substitute(cls.get("fields", {}).get(n.attr, ANY), bindings))
                if cls["kind"] == "agent" and n.attr == "query":
                    return variable()
                self.error(n, f"{base} has no member '{n.attr}'")
        return None

    def call(self, n, expected):
        if isinstance(n.func, ast.Attribute) and n.func.attr == "query":
            receiver = self.expr(n.func.value)
            receiver = split_type(receiver)[0]
            if receiver in self.classes and self.classes[receiver].get("kind") == "agent":
                if len(n.args) > 2 or any(k.arg not in ("prompt", "params") for k in n.keywords):
                    self.error(n, "query accepts prompt and params")
                supplied = ["prompt", "params"][: len(n.args)] + [k.arg for k in n.keywords]
                if len(supplied) != len(set(supplied)) or "prompt" not in supplied:
                    self.error(n, "query requires one prompt and at most one params")
                if n.args:
                    self.require(n.args[0], self.expr(n.args[0]), "str")
                for kw in n.keywords:
                    if kw.arg == "prompt":
                        self.require(kw.value, self.expr(kw.value), "str")
                pt = self.expr(n.args[1]) if len(n.args) > 1 else NONE
                for kw in n.keywords:
                    if kw.arg == "params":
                        pt = self.expr(kw.value)
                n.keywords.extend(
                    [
                        ast.keyword(arg="_al_expected", value=self.runtime_type(expected)),
                        ast.keyword(arg="_al_params", value=self.runtime_type(pt)),
                    ]
                )
                return expected
        generic_args = []
        f = n.func
        if isinstance(f, ast.Subscript):
            sl = f.slice
            generic_args = [self.ann(x) for x in (sl.elts if isinstance(sl, ast.Tuple) else [sl])]
            f = f.value
        s = self.resolve(f)
        if s and s.get("reflect"):
            if len(generic_args) != 1 or n.args or n.keywords:
                self.error(n, "Expected one type argument and no value arguments")
            n.func = f
            n.args.insert(0, self.runtime_type(generic_args[0]))
            return {"json_schema": "dict[str,Any]", "type_id": "str", "describe": "Any"}.get(
                s["reflect"], ANY
            )
        constructor = s and s.get("kind") in ("class", "agent")
        if constructor:
            parameters = s.get("generics", [])
            init = s.get("methods", {}).get("__init__", {})
            result = s["type"] + ("[" + ",".join(parameters) + "]" if parameters else "")
            s = sig(init.get("params", []), result, parameters)
        if isinstance(f, ast.Name) and f.id in (
            "int",
            "float",
            "str",
            "bool",
            "list",
            "dict",
            "tuple",
        ):
            for a in n.args:
                self.expr(a)
            for kw in n.keywords:
                self.expr(kw.value)
            return {"list": "list[Any]", "dict": "dict[Any,Any]", "tuple": "tuple"}.get(f.id, f.id)
        if not s or s.get("kind") != "function":
            if not s:
                self.expr(f)
            for a in n.args:
                self.expr(a)
            for kw in n.keywords:
                self.expr(kw.value)
            return ANY
        if s.get("variadic"):
            for a in n.args:
                self.expr(a)
            for kw in n.keywords:
                self.expr(kw.value)
            return s.get("return", ANY)
        params = s.get("params", [])
        generics = s.get("generics", [])
        if generic_args and len(generic_args) != len(generics):
            self.error(n, f"Expected {len(generics)} type arguments")
        bindings = dict(zip(generics, generic_args))
        values = list(n.args)
        named = {kw.arg: kw.value for kw in n.keywords}
        if len(values) > len(params):
            self.error(n, "Too many arguments")
        for i, (name, typ, default) in enumerate(params):
            if i < len(values):
                if name in named:
                    self.error(n, f"Multiple values for '{name}'")
                arg = values[i]
            elif name in named:
                arg = named.pop(name)
            elif default:
                continue
            else:
                self.error(n, f"Missing argument '{name}'")
            exp = substitute(typ, bindings)
            actual = self.expr(arg, exp)
            infer_bindings(typ, actual, generics, bindings)
            self.require(arg, actual, substitute(typ, bindings))
        if named:
            self.error(n, f"Unexpected argument '{next(iter(named))}'")
        if generic_args and not constructor:
            n.func = f
        for param in generics:
            bindings.setdefault(param, ANY)
        if generics and not constructor:
            values = ast.Dict(
                [ast.Constant(x) for x in generics],
                [self.runtime_type(bindings[x]) for x in generics],
            )
            n.keywords.append(ast.keyword(arg="_al_types", value=values))
        return substitute(s.get("return", ANY), bindings)


def terminates(body):
    for n in body:
        if isinstance(n, (ast.Return, ast.Raise)):
            return True
        if isinstance(n, ast.If) and n.orelse and terminates(n.body) and terminates(n.orelse):
            return True
        if isinstance(n, ast.Try):
            if n.finalbody and terminates(n.finalbody):
                return True
            if terminates(n.body) and all(terminates(h.body) for h in n.handlers):
                return True
    return False


BUILTINS = {
    n: variable(n)
    for n in (
        "int",
        "float",
        "bool",
        "str",
        "list",
        "dict",
        "tuple",
        "number",
        "Any",
        "Exception",
        "ValueError",
        "TypeError",
        "RuntimeError",
        "KeyError",
        "IndexError",
        "AttributeError",
        "ImportError",
        "ZeroDivisionError",
        "Model",
    )
}
for _n, _r in {
    "print": "None",
    "len": "int",
    "range": "Any",
    "abs": "Any",
    "min": "Any",
    "max": "Any",
    "sum": "Any",
    "round": "Any",
    "enumerate": "Any",
    "zip": "Any",
    "sorted": "Any",
    "all": "bool",
    "any": "bool",
    "repr": "str",
    "isinstance": "bool",
    "type": "Any",
}.items():
    BUILTINS[_n] = {
        "kind": "function",
        "params": [],
        "return": _r,
        "generics": [],
        "variadic": True,
    }


def check(tree, filename, module_name, symbols, imports, fragment=None):
    """Check and lower a module in place, returning the updated symbol table."""
    return Checker(filename, module_name, symbols, imports).check(tree, fragment)


def literal_type(n):
    if isinstance(n, ast.Constant):
        return "None" if n.value is None else type(n.value).__name__
    if isinstance(n, ast.List):
        return "list[Any]"
    if isinstance(n, ast.Dict):
        return "dict[Any,Any]"
    return ANY


def local_names(body):
    names = set()

    def visit(n):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            names.add(n.id)
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                names.add(a.asname or a.name.split(".")[0])
        for child in ast.iter_child_nodes(n):
            visit(child)

    for n in body:
        visit(n)
    return names


def infer_bindings(t, actual, generics, bindings):
    if t in generics:
        bindings.setdefault(t, actual)
        return
    tb, ta = split_type(t)
    ab, aa = split_type(actual)
    if tb == ab:
        for x, y in zip(ta, aa):
            infer_bindings(x, y, generics, bindings)
