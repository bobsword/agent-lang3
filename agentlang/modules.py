"""Resolve module interfaces without importing Python user code."""

from __future__ import annotations

import ast
import sys
from importlib.machinery import BuiltinImporter, FrozenImporter, PathFinder
from pathlib import Path
from types import ModuleType

from . import errors, llm, runtime
from .frontend import fail, import_specs
from .typesys import TypeInfo


def function(result, *params, **flags):
    return dict(
        kind="function",
        params=[[name.rstrip("?"), t, name.endswith("?")] for name, t in params],
        generics=[],
        **{"return": result},
        **flags,
    )


ANY = {"kind": "var", "type": "Any"}
ERROR_NAMES = [
    n
    for n, obj in vars(errors).items()
    if isinstance(obj, type) and issubclass(obj, errors.QueryError)
]
STD = {
    "std.llm": {
        "mock": function("Model", ("responses", "list[str]"), ("name?", "str")),
        "model": function("Model", ("name", "str"), ("provider?", "str")),
        "Model": {"kind": "alias", "type": "Model"},
    },
    "std.history": {
        "attempts": function("list[Any]", ("agent", "Any")),
        "Attempt": ANY,
    },
    "std.errors": {name: ANY for name in ERROR_NAMES},
    "std.reflect": {
        "TypeId": {"kind": "alias", "type": "str"},
        "TypeInfo": ANY,
        "lookup": function("Any", ("id", "str")),
        "type_of": function("Any", ("value", "Any")),
        **{
            name: function(ret, reflect=name)
            for name, ret in [
                ("json_schema", "dict[str,Any]"),
                ("describe", "Any"),
                ("type_id", "str"),
            ]
        },
    },
}


def stdlib(session):
    result = {}
    for path, interface in STD.items():
        mod = result[path] = ModuleType(path)
        if path == "std.reflect":
            mod.TypeId, mod.TypeInfo = str, TypeInfo
            for name in interface.keys() - {"TypeId", "TypeInfo"}:
                # Resolve the current table even after a fragment commits a new one.
                setattr(
                    mod,
                    name,
                    lambda *a, _name=name, **kw: getattr(session.registry, _name)(*a, **kw),
                )
        else:
            impl = {"std.llm": llm, "std.errors": errors, "std.history": runtime}[path]
            for name in interface:
                setattr(mod, name, getattr(impl, name))
        mod.__all__ = list(interface)
    return result


def al_path(root, name):
    base = root.joinpath(*name.split("."))
    for p in (base.with_suffix(".al"), base / "__init__.al"):
        if p.is_file():
            return p


def python_spec(name, root):
    paths = [str(root), *sys.path]
    spec = None
    prefix = []
    for part in name.split("."):
        prefix.append(part)
        key = ".".join(prefix)
        spec = (
            BuiltinImporter.find_spec(key)
            or FrozenImporter.find_spec(key)
            or PathFinder.find_spec(key, paths)
        )
        if not spec:
            return None
        paths = spec.submodule_search_locations or []
    return spec


def python_interface(name, root):
    """Use simple .pyi/.py annotations and leave dynamic signatures as Any."""
    spec = python_spec(name, root)
    stub = root.joinpath(*name.split(".")).with_suffix(".pyi")
    if spec is None and not stub.exists() and name not in sys.modules:
        raise ImportError(f"No module named {name!r}")
    origin = getattr(spec, "origin", None)
    path = Path(origin) if origin else stub
    if path.with_suffix(".pyi").is_file():
        path = path.with_suffix(".pyi")
    members = {}
    if path.suffix not in (".py", ".pyi") or not path.is_file():
        return members
    try:
        tree = ast.parse(path.read_bytes(), str(path))
    except (UnicodeError, SyntaxError, OSError):
        return members

    def annotation(expr):
        if expr is None:
            return "Any"
        names = [n.id for n in ast.walk(expr) if isinstance(n, ast.Name)]
        if any(
            n not in ("bool", "str", "int", "float", "dict", "list", "tuple", "Any") for n in names
        ):
            return "Any"
        return ast.unparse(expr).replace(" ", "").strip("'\"")

    for item in tree.body:
        if isinstance(item, ast.FunctionDef):
            args = item.args
            pos = args.posonlyargs + args.args
            params = [
                (
                    a.arg + ("?" if i >= len(pos) - len(args.defaults) else ""),
                    annotation(a.annotation),
                )
                for i, a in enumerate(pos)
            ]
            if not any(a.annotation for a in pos) and not item.returns:
                members[item.name] = ANY
            else:
                members[item.name] = function(
                    annotation(item.returns),
                    *params,
                    variadic=bool(
                        args.vararg or args.kwarg or args.kwonlyargs or item.decorator_list
                    ),
                )
        elif isinstance(item, ast.ClassDef):
            members[item.name] = ANY
        elif isinstance(item, (ast.AnnAssign, ast.Assign)):
            for t in item.targets if isinstance(item, ast.Assign) else [item.target]:
                if isinstance(t, ast.Name):
                    members[t.id] = {
                        "kind": "var",
                        "type": annotation(getattr(item, "annotation", None)),
                    }
    return members


def module(members, dynamic=False):
    return {"kind": "module", "members": members, "open": dynamic}


def imports_for(tree, filename, resolve):
    imports = {}
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for path, items in import_specs(node):
            try:
                interface = resolve(path)
            except ImportError as exc:
                fail(node, filename, str(exc))
            members = interface["members"]
            for source, alias in items:
                if source == "*":
                    imports.update(members)
                elif source is None:
                    if alias or "." not in path:
                        imports[alias or path] = interface
                    else:
                        parts = path.split(".")
                        parent = imports.setdefault(parts[0], module({}))
                        for p in parts[1:-1]:
                            parent = parent["members"].setdefault(p, module({}))
                        parent["members"][parts[-1]] = interface
                else:
                    if source not in members and not interface["open"]:
                        fail(node, filename, f"{path} has no public export {source!r}")
                    imports[alias or source] = members.get(source, ANY)
    return imports
