import ast
import unittest

from agentlang.checker import check


class CheckerTests(unittest.TestCase):
    def test_function(self):
        symbols = check(ast.parse("def f(x:int)->int:\n    return x*x"), "test", "test", {}, {})
        self.assertEqual(symbols["f"]["return"], "int")

    def test_unknown(self):
        with self.assertRaises(SyntaxError):
            check(ast.parse("def f()->int:\n    return missing"), "test", "test", {}, {})

    def test_wrong_return(self):
        with self.assertRaises(SyntaxError):
            check(ast.parse("def f()->str:\n    return 1"), "test", "test", {}, {})

    def test_fragment(self):
        tree = ast.parse(
            "def square(x:int)->int:\n    return x*x\ndef _al_entry(self,prompt,params):\n    return square(params)"
        )
        symbols = check(tree, "test", "test", {}, {}, ("Any", "int", "int"))
        self.assertIn("square", symbols)
        self.assertNotIn("_al_entry", symbols)

    def test_query(self):
        tree = ast.parse("class A:\n    def start(self)->int:\n        return self.query('x', 1)")
        tree.body[0].is_agent = True
        check(tree, "test", "test", {}, {})
        call = tree.body[0].body[0].body[0].value
        self.assertEqual(
            {k.arg: k.value.value for k in call.keywords},
            {"_al_expected": "int", "_al_params": "int"},
        )

    def test_uninitialized(self):
        with self.assertRaises(SyntaxError):
            check(ast.parse("def f()->int:\n    x = x+1\n    return x"), "test", "test", {}, {})


if __name__ == "__main__":
    unittest.main()
