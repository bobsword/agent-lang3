"""One AL program environment. No process-wide AL module or type cache."""

from __future__ import annotations
import __future__

import importlib
import os
import pprint
import sys
from copy import deepcopy
from pathlib import Path
from types import ModuleType
from typing import Any

from . import checker
from .frontend import Artifact, declarations, generate, parse
from .llm import Model, OpenAICompatible
from .modules import STD, al_path, imports_for, module, python_interface, stdlib
from .runtime import Agent
from .typesys import TypeRegistry, substitute


def _execute(artifact, namespace):
    code = compile(
        artifact.python,
        artifact.filename,
        "exec",
        flags=__future__.annotations.compiler_flag,
        dont_inherit=True,
    )
    exec(code, namespace)


class Session:
    def __init__(self, root=".", *, providers=None, retries=0, context_limit=None):
        if retries < 0 or (context_limit is not None and context_limit < 0):
            raise ValueError("Retries and context limit must be nonnegative")
        self.root = Path(root).resolve()
        self.providers = dict(providers or {})
        self.retries = retries
        self.context_limit = context_limit
        self.registry = TypeRegistry()
        self.registry.register({"kind": "class", "type": "Model"}, Model)
        self.modules = {}
        self.symbols = {}
        self.artifacts = {}
        self._resolving = set()
        self._packages = {}
        self._stdlib = stdlib(self)
        self._namespaces = {}
        self._locations = {}
        self._pending = set()

    @classmethod
    def from_env(cls, root=".", **options):
        providers = {}
        if url := os.environ.get("AL_BASE_URL"):
            providers[os.environ.get("AL_PROVIDER", "default")] = OpenAICompatible(
                url, os.environ.get("AL_API_KEY")
            )
        return cls(root, providers=providers, **options)

    def _interface(self, name):
        if name.startswith("std.") or name == "std":
            if name not in STD:
                raise ImportError(f"Unknown standard library {name!r}")
            return module(STD[name])
        if name in self.symbols:
            names = self._namespaces[name]["__all__"]
            return module({k: v for k, v in self.symbols[name].items() if k in names})
        if name not in self.artifacts:
            if not (path := al_path(self.root, name)):
                return module(python_interface(name, self.root), True)
            self.compile_source(path.read_text(encoding="utf-8-sig"), name, str(path))
        artifact = self.artifacts[name]
        return module({k: v for k, v in artifact.symbols.items() if k not in artifact.private})

    def compile_source(self, source, name="main", filename=None):
        filename = filename or f"<{name}.al>"
        if name in self._resolving:
            raise ImportError(f"Circular AL import of {name}")
        self._resolving.add(name)
        try:
            tree = parse(source, filename)
            imports = imports_for(tree, filename, self._interface)
            return self._compile(tree, name, filename, source, {}, imports)
        finally:
            self._resolving.remove(name)

    def compile_file(self, path):
        path = Path(path).resolve()
        return self.compile_source(path.read_text(encoding="utf-8-sig"), path.stem, str(path))

    def compile_fragment(
        self, source, module_name, agent_type, params_type, expected_type, filename
    ):
        tree = parse(source, filename, fragment=True)
        return self._compile(
            tree,
            module_name,
            filename,
            source,
            self.symbols[module_name],
            {},
            (agent_type, params_type, expected_type),
        )

    def _compile(self, tree, name, filename, source, symbols, imports, fragment=None):
        declared = list(declarations(tree))
        hidden = [key for key, n in declared if getattr(n, "private", False)]
        try:
            checked = checker.check(tree, filename, name, symbols, imports, fragment)
            python, locations = generate(tree, filename, fragment is not None)
        except SyntaxError as exc:
            lines = source.splitlines()
            if exc.lineno and 1 <= exc.lineno <= len(lines):
                exc.text = lines[exc.lineno - 1]
            raise
        artifact = Artifact(
            name,
            filename,
            source,
            python,
            imports | checked,
            hidden,
            locations,
            [k for k, _ in declared],
        )
        if fragment is None:
            self.artifacts[name] = artifact
        return artifact

    def _module(self, path):
        if path in self._stdlib:
            return self._stdlib[path]
        if path in self.modules:
            return self.modules[path]
        if path in self.artifacts:
            return self.load(self.artifacts[path])
        # Match the Python path used by static module discovery, only during import.
        original = sys.path[:]
        sys.path.insert(0, str(self.root))
        try:
            return importlib.import_module(path)
        finally:
            sys.path[:] = original

    def _bind(self, ns, path, items):
        obj = self._module(path)
        for source, alias in items:
            if source == "*":
                names = getattr(obj, "__all__", [n for n in vars(obj) if not n.startswith("_")])
                ns.update((n, getattr(obj, n)) for n in names)
            elif source is None:
                if alias or "." not in path:
                    ns[alias or path] = obj
                else:
                    parts = path.split(".")
                    for i in reversed(range(1, len(parts))):
                        parent = ".".join(parts[:i])
                        package = (
                            sys.modules.get(parent)
                            if path not in self._stdlib and path not in self.artifacts
                            else None
                        )
                        package = package or self._packages.setdefault(parent, ModuleType(parent))
                        setattr(package, parts[i], obj)
                        obj = package
                    ns[parts[0]] = obj
            else:
                if (
                    not hasattr(obj, source)
                    and path not in self.artifacts
                    and path not in self._stdlib
                ):
                    self._module(path + "." + source)
                ns[alias or source] = getattr(obj, source)

    def attach(self, name, namespace, symbols, private, dependencies=None):
        """Attach a module to this session, including standalone generated scripts."""
        for dep, data in (dependencies or {}).items():
            self.artifacts[dep] = Artifact(**data)
        self.symbols[name] = deepcopy(symbols)
        self._namespaces[name] = namespace

        class BoundAgent(Agent):
            _al_session = self
            _al_module = name

            def __init_subclass__(cls, **kwargs):
                super().__init_subclass__(**kwargs)
                cls._al_type = name + "." + cls.__name__

        def register_class(cls):
            sym = symbols[cls.__name__]
            self.registry.register(sym, cls)
            return cls

        namespace.update(
            _al_agent=BoundAgent,
            _al_specialize=substitute,
            _al_register_class=register_class,
            Any=Any,
            number=int | float,
            Model=Model,
            _al_import=lambda path, items: self._bind(namespace, path, items),
            __all__=[key for key in symbols if key not in private],
        )

    def finish(self, name):
        registry = deepcopy(self.registry)
        self._register(registry, self.symbols[name], self._namespaces[name], name)
        self.registry = registry

    @staticmethod
    def _register(registry, symbols, namespace, name):
        for key, sym in symbols.items():
            if sym["kind"] in ("class", "agent") and sym["type"] == f"{name}.{key}":
                registry.register(sym, namespace[key])

    def load(self, artifact):
        name = artifact.name
        if name in self.modules:
            return self.modules[name]
        obj = ModuleType(name)
        obj.__file__ = artifact.filename
        self.modules[name] = obj
        self.attach(name, vars(obj), artifact.symbols, artifact.private)
        self._locations[artifact.filename] = artifact.locations
        try:
            _execute(artifact, vars(obj))
            self.finish(name)
        except BaseException:
            del self.modules[name], self.symbols[name], self._namespaces[name]
            self.registry.discard_module(name)
            raise
        return obj

    def load_source(self, source, name="main", filename=None):
        return self.load(self.compile_source(source, name, filename))

    def load_fragment(self, artifact):
        """New functions must retain the live globals dictionary.

        Only the declaration prefix and a fresh entry function execute here.
        The entry is removed before the caller runs it, even on recursive queries.
        """
        name = artifact.name
        ns = self._namespaces[name]
        old = self.symbols[name]
        names = artifact.declarations
        if clash := set(names).intersection(
            old.keys() | {k for m, k in self._pending if m == name}
        ):
            raise ValueError(f"Declaration already exists: {sorted(clash)}")
        reserved = {(name, key) for key in names}
        self._pending.update(reserved)
        previous = {n: ns[n] for n in names if n in ns}
        self._locations[artifact.filename] = artifact.locations
        try:
            _execute(artifact, ns)
            entry = ns.pop("_al_entry")
            registry = deepcopy(self.registry) if names else self.registry
            new = {n: artifact.symbols[n] for n in names}
            self._register(registry, new, ns, name)
        except BaseException:
            ns.pop("_al_entry", None)
            for n in names:
                ns.pop(n, None)
            ns.update(previous)
            raise
        finally:
            self._pending.difference_update(reserved)
        self.registry = registry
        old.update(new)
        ns["__all__"].extend(n for n in names if n not in artifact.private)
        return entry

    def describe(self, module_name):
        def show(name, sym):
            kind = sym["kind"]
            if kind == "function":
                params = ", ".join(
                    f"{key}: {t}" + (" = ..." if default else "")
                    for key, t, default in sym.get("params", ())
                )
                line = f"def {name}({params}) -> {sym['return']}"
            elif kind in ("class", "agent"):
                line = f"{kind} {name} {sym.get('fields', {})}"
                for method, signature in sym.get("methods", {}).items():
                    line += "\n    " + show(method, signature)
            elif kind == "module":
                line = f"module {name}"
            else:
                line = f"{name}: {sym.get('type', 'Any')}"
            return line + (f" — {sym['doc']}" if sym.get("doc") else "")

        return "\n".join(show(key, sym) for key, sym in self.symbols[module_name].items())

    def run_file(self, path):
        module = self.load(self.compile_file(path))
        if not callable(getattr(module, "main", None)):
            raise ValueError(f"{path}: missing main()")
        return module.main()

    def emit(self, artifact):
        """A readable entry module; its AL dependencies are embedded as compiled units."""
        deps = {k: v.serialize() for k, v in self.artifacts.items() if k != artifact.name}
        return (
            "# Generated by AgentLang. Requires Python 3.12 and agentlang.\n"
            "from __future__ import annotations\n"
            "from agentlang import Session as _al_Session\n"
            "from pathlib import Path as _al_Path\n"
            "_al_session = _al_Session.from_env(_al_Path(__file__).resolve().parent)\n"
            f"_al_session.attach({artifact.name!r}, globals(), "
            f"{pprint.pformat(artifact.symbols)}, {artifact.private!r}, {deps!r})\n\n"
            f"{artifact.python}\n"
            f"_al_session.finish({artifact.name!r})\n"
            "if __name__ == '__main__':\n    main()\n"
        )
