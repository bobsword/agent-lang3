import copy
import unittest

from agentlang.typesys import TypeInfo, TypeRegistry, compatible, split_type, substitute, union_of


class TypeTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(
            split_type("dict[str,list[int|None]]"), ("dict", ["str", "list[int|None]"])
        )
        self.assertEqual(union_of(["str", "int|str"]), "int|str")
        self.assertEqual(substitute("list[T]", {"T": "int"}), "list[int]")
        self.assertFalse(compatible("list[int]", "list[str]"))
        self.assertTrue(compatible("bool", "int"))

    def test_registry(self):
        class Node:
            pass

        registry = TypeRegistry()
        registry.register(
            {
                "kind": "class",
                "type": "mod.Node",
                "fields": {"value": "int", "next": "None|mod.Node"},
                "methods": {},
                "generics": [],
            },
            Node,
        )
        info = registry.type_of(Node())
        self.assertIsInstance(info, TypeInfo)
        self.assertEqual(info.id, "mod.Node")
        self.assertTrue(registry.conforms(Node(), "mod.Node"))
        self.assertFalse(registry.conforms(["x"], "list[int]"))
        schema = registry.json_schema("mod.Node")
        self.assertIn("mod.Node", schema["$defs"])
        self.assertEqual(copy.deepcopy(registry).lookup("mod.Node").kind, "class")

    def test_generic_recursive_snapshot(self):
        registry = TypeRegistry()
        registry.register(
            {
                "kind": "class",
                "type": "mod.Tree",
                "fields": {"value": "T", "children": "list[mod.Tree[T]]"},
                "methods": {},
                "generics": ["T"],
            }
        )
        info = registry.describe("mod.Tree[int]")
        self.assertEqual(info.fields["value"], "int")
        self.assertEqual(info.fields["children"], "list[mod.Tree[int]]")
        info.fields["value"] = "str"
        self.assertEqual(registry.describe("mod.Tree[int]").fields["value"], "int")
        schema = registry.json_schema("mod.Tree[int]")
        self.assertIn("mod.Tree[int]", schema["$defs"])
        self.assertEqual(
            schema["$defs"]["mod.Tree[int]"]["properties"]["children"]["items"]["$ref"],
            "#/$defs/mod.Tree[int]",
        )


if __name__ == "__main__":
    unittest.main()
