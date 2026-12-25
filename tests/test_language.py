import unittest

from agentlang import Session
from agentlang.errors import QueryCompileError
from agentlang.runtime import attempts


class LanguageTests(unittest.TestCase):
    def test_reflection_and_recursive_alias(self):
        m = Session().load_source("""
from std.reflect import describe, lookup, type_id, type_of, json_schema
type Maybe[T] = T | None
class Node:
    value: int
    child: Maybe[Node]
    shared = []
    def __init__(self, n: int):
        self.value = n
        self.child = None
def main():
    node = Node(1)
    info = lookup(type_id[Node]())
    return info.id, type_of(node).id, json_schema[Node](), describe[Maybe[int]]().id
""")
        ident, instance, schema, maybe = m.main()
        self.assertEqual(ident, instance)
        self.assertEqual(ident, "main.Node")
        self.assertEqual(maybe, "None|int")
        self.assertEqual(set(schema["$defs"][ident]["properties"]), {"value", "child"})

    def test_explicit_and_inferred_type_parameters(self):
        mod = Session().load_source("""
def first[T](xs: list[T]) -> T:
    return xs[0]
def main() -> int:
    return first[int]([2]) + first([3])
""")
        self.assertEqual(mod.main(), 5)

    def test_generic_class(self):
        mod = Session().load_source("""
class Box[T]:
    value: T
    def __init__(self, x: T):
        self.value = x
    def read(self) -> T:
        return self.value
def main() -> str:
    return Box[str]("hello").read()
""")
        self.assertEqual(mod.main(), "hello")

    def test_named_query_parameter_and_result(self):
        requests = []

        def provider(name, messages):
            requests.append(messages)
            return "return params"

        s = Session(providers={"default": provider})
        m = s.load_source("""
from std.llm import model
class Data:
    n: int
    def __init__(self, n: int):
        self.n = n
agent Echo:
    model = model("echo")
    def run(self, data: Data) -> Data:
        return self.query(prompt="send", params=data)
""")
        d = m.Data(1)
        self.assertIs(m.Echo().run(d), d)
        self.assertIn("main.Data", requests[0][0]["content"])
        self.assertIn('"integer"', requests[0][-1]["content"])

    def test_expected_type_from_argument(self):
        m = Session().load_source("""
from std.llm import mock
def twice(x: int) -> int:
    return x * 2
agent A:
    model = mock(["return 'bad'"])
    def run(self) -> int:
        return twice(self.query("go"))
""")
        with self.assertRaises(QueryCompileError):
            m.A().run()

    def test_nested_function_and_nonlocal(self):
        m = Session().load_source("""
def main() -> int:
    x = 4
    def increment():
        nonlocal x
        x = x + 1
    increment()
    return x
""")
        self.assertEqual(m.main(), 5)

    def test_model_produces_agent(self):
        s = Session()
        module = s.load_source("""from std.llm import mock
agent Outer:
    model = mock(["agent Inner:\\n    model = mock(['return 3'])\\n    def run(self) -> int:\\n        return self.query('inner')\\nreturn Inner().run()"])
    def run(self) -> int:
        return self.query("outer")
""")
        a = module.Outer()
        self.assertEqual(a.run(), 3)
        self.assertEqual(len(attempts(a)), 1)
        self.assertEqual(s.registry.type_of(module.Inner()).kind, "agent")

    def test_invalid_sources(self):
        for source in [
            "print('no top-level statements')",
            "def main():\n    return not missing",
            "def main() -> int:\n    pass",
            "def main():\n    x = [1]\n    x.append('wrong')",
            "def f(x: MissingType):\n    pass",
            "def f(x: list[int,str]):\n    pass",
            "def f(x: int = 's'):\n    pass",
            "from std.no_such_module import x",
            "class Foo:\n    pass\ndef main():\n    Foo().absent()",
            "class Foo:\n    def __init__(self, x:int):\n        pass\ndef main():\n    Foo('wrong')",
            "def main():\n    x = missing[2:]",
        ]:
            with self.subTest(source=source), self.assertRaises(SyntaxError):
                Session().compile_source(source)

    def test_container_and_string_ops(self):
        m = Session().load_source("""
def main() -> str:
    xs = [3] * 2
    return "x" * len(xs)
""")
        self.assertEqual(m.main(), "xx")

    def test_dotted_reflection_import(self):
        m = Session().load_source("""
import std.reflect
def main():
    return std.reflect.type_id[list[int]]()
""")
        self.assertEqual(m.main(), "list[int]")

    def test_generic_query_infers_return_type(self):
        m = Session().load_source("""
from std.llm import mock
from std.reflect import type_id
def get_name[T](x: T) -> str:
    return type_id[T]()
agent A:
    model = mock(["return params", "return 42"])
    def echo[T](self, data: T) -> T:
        return self.query("echo", data)
def main():
    return get_name([1]), A().echo("ok")
""")
        self.assertEqual(m.main(), ("list[int]", "ok"))
        with self.assertRaises(QueryCompileError):
            m.main()

    def test_class_metadata_during_module_initialization(self):
        m = Session().load_source("""
from std.reflect import json_schema
class Data:
    value: int
schema = json_schema[Data]()
""")
        self.assertEqual(m.schema["$defs"]["main.Data"]["properties"]["value"], {"type": "integer"})
