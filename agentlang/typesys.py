"""AL type identities, reflection and runtime checks."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass


def split_type(t: str) -> tuple[str, list[str]]:
    t = t.strip()
    depth = 0
    parts = []
    start = 0
    for i, c in enumerate(t):
        if c in "[(":
            depth += 1
        elif c in "])":
            depth -= 1
        elif c == "|" and depth == 0:
            parts.append(t[start:i].strip())
            start = i + 1
    if parts:
        return "union", parts + [t[start:].strip()]
    if "[" in t and t.endswith("]"):
        base, rest = t.split("[", 1)
        rest = rest[:-1]
    elif t.startswith("(") and t.endswith(")"):
        base, rest = "tuple", t[1:-1]
    else:
        return t, []
    parts, depth, start = [], 0, 0
    for i, c in enumerate(rest):
        if c in "[(":
            depth += 1
        elif c in "])":
            depth -= 1
        elif c == "," and depth == 0:
            if rest[start:i].strip():
                parts.append(rest[start:i].strip())
            start = i + 1
    if rest[start:].strip():
        parts.append(rest[start:].strip())
    return base.strip(), parts


def union_of(items: list[str]) -> str:
    flat = set()
    for t in items:
        b, a = split_type(t)
        flat.update(a if b == "union" else [t])
    if "Any" in flat:
        return "Any"
    if not flat:
        return "None"
    return "|".join(sorted(flat))


def substitute(t: str, bindings: dict[str, str]) -> str:
    if t in bindings:
        return bindings[t]
    base, args = split_type(t)
    if not args:
        return t
    args = [substitute(a, bindings) for a in args]
    if base == "union":
        return union_of(args)
    return base + "[" + ",".join(args) + "]"


def compatible(actual: str, expected: str) -> bool:
    if actual == expected or "Any" in (actual, expected):
        return True
    a, aa = split_type(actual)
    e, ea = split_type(expected)
    if a == "union":
        return all(compatible(x, expected) for x in aa)
    if e == "union":
        return any(compatible(actual, x) for x in ea)
    if actual == "bool" and expected == "int":
        return True
    if actual == "int" and expected == "float":
        return True
    if expected == "number":
        return actual in ("int", "float", "bool", "number")
    if a == e and len(aa) == len(ea):
        if a in ("list", "dict", "set"):
            return all(x == y or "Any" in (x, y) for x, y in zip(aa, ea))
        return all(compatible(x, y) for x, y in zip(aa, ea))
    return False


@dataclass
class TypeInfo:
    id: str
    name: str
    kind: str
    args: list[str]
    fields: dict[str, str]
    methods: dict
    doc: str | None = None

    def __getitem__(self, key):
        return getattr(self, key)


class TypeRegistry:
    def __init__(self):
        self.symbols: dict[str, dict] = {}
        self.python_types: dict[type, str] = {}
        self.ids: dict[str, str] = {}
        for name in (
            "Any",
            "None",
            "bool",
            "int",
            "float",
            "str",
            "list",
            "dict",
            "tuple",
            "number",
        ):
            self.ids[name] = name

    def register(self, symbol: dict, python_type=None):
        name = symbol["type"]
        if name in self.symbols and self.symbols[name] != symbol:
            raise ValueError(f"Conflicting type: {name}")
        self.symbols[name] = deepcopy(symbol)
        self.ids[self.type_id(name)] = name
        if python_type is not None:
            self.python_types[python_type] = name

    def discard_module(self, module: str):
        for name in tuple(self.symbols):
            if name.rpartition(".")[0] == module:
                del self.symbols[name]
                self.ids.pop(name, None)
        self.python_types = {
            cls: name for cls, name in self.python_types.items() if name in self.symbols
        }

    def type_id(self, t: str) -> str:
        if t == "number":
            return "float|int"
        b, args = split_type(t)
        if b == "union":
            return union_of([self.type_id(x) for x in args])
        if args:
            return b + "[" + ",".join(self.type_id(x) for x in args) + "]"
        return b

    def describe(self, t: str) -> TypeInfo:
        b, args = split_type(t)
        sym = self.symbols.get(b, {})
        bindings = dict(zip(sym.get("generics", []), args))
        fields = {k: substitute(v, bindings) for k, v in sym.get("fields", {}).items()}
        methods = deepcopy(sym.get("methods", {}))
        for method in methods.values():
            method["params"] = [
                [k, substitute(t, bindings), optional]
                for k, t, optional in method.get("params", [])
            ]
            method["return"] = substitute(method.get("return", "Any"), bindings)
        return TypeInfo(
            **{
                "id": self.type_id(t),
                "name": t,
                "kind": sym.get(
                    "kind", b if b in ("union", "list", "dict", "tuple") else "primitive"
                ),
                "args": [self.type_id(x) for x in args],
                "fields": fields,
                "methods": methods,
                "doc": sym.get("doc"),
            }
        )

    def lookup(self, id: str) -> TypeInfo:
        b, args = split_type(id)
        for arg in args:
            self.lookup(arg)
        if id not in self.ids and b not in self.symbols and b not in self.ids and b != "union":
            raise KeyError(id)
        return self.describe(id)

    def type_of(self, value) -> TypeInfo:
        cls = type(value)
        t = self.python_types.get(cls)
        if t is None:
            t = {
                type(None): "None",
                bool: "bool",
                int: "int",
                float: "float",
                str: "str",
                list: "list[Any]",
                dict: "dict[Any,Any]",
                tuple: "tuple",
            }.get(cls, "Any")
        return self.describe(t)

    def conforms(self, value, t: str) -> bool:
        b, args = split_type(t)
        if b == "Any":
            return True
        if b == "union":
            return any(self.conforms(value, x) for x in args)
        if b == "number":
            return isinstance(value, (int, float))
        primitives = {"None": type(None), "bool": bool, "int": int, "float": float, "str": str}
        if b in primitives:
            return isinstance(value, primitives[b]) or b == "float" and isinstance(value, int)
        if b == "list":
            return isinstance(value, list) and (
                not args or all(self.conforms(x, args[0]) for x in value)
            )
        if b == "dict":
            return isinstance(value, dict) and (
                not args
                or all(
                    self.conforms(k, args[0]) and self.conforms(v, args[1])
                    for k, v in value.items()
                )
            )
        if b == "tuple":
            return isinstance(value, tuple) and (
                not args
                or len(value) == len(args)
                and all(self.conforms(x, y) for x, y in zip(value, args))
            )
        for cls in type(value).__mro__:
            if self.python_types.get(cls) == b:
                return True
        return False

    def json_schema(self, t: str) -> dict:
        defs = {}

        def visit(name):
            b, args = split_type(name)
            primitive = {
                "None": "null",
                "bool": "boolean",
                "int": "integer",
                "float": "number",
                "str": "string",
            }
            if b in primitive:
                return {"type": primitive[b]}
            if b == "number":
                return {"type": "number"}
            if b == "union":
                return {"anyOf": [visit(x) for x in args]}
            if b == "list":
                return {"type": "array", "items": visit(args[0]) if args else {}}
            if b == "tuple":
                return {
                    "type": "array",
                    "prefixItems": [visit(x) for x in args],
                    "minItems": len(args),
                    "maxItems": len(args),
                }
            if b == "dict":
                return (
                    {"type": "object", "additionalProperties": visit(args[1])}
                    if len(args) == 2 and args[0] == "str"
                    else {}
                )
            if b not in self.symbols:
                return {}
            key = name
            if key in defs:
                return {"$ref": "#/$defs/" + key.replace("~", "~0").replace("/", "~1")}
            defs[key] = {}
            desc = self.describe(name)
            fields = desc["fields"]
            result = {
                "type": "object",
                "properties": {k: visit(v) for k, v in fields.items()},
                "required": list(fields),
            }
            if desc["doc"]:
                result["description"] = desc["doc"]
            defs[key] = result
            return {"$ref": "#/$defs/" + key.replace("~", "~0").replace("/", "~1")}

        result = visit(t)
        if defs:
            result["$defs"] = defs
        return result
