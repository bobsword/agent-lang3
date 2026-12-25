import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agentlang import Session
from agentlang.errors import QueryCompileError, QueryLoadError, QueryResultError
from agentlang.runtime import attempts

ROOT = Path(__file__).resolve().parents[1]


def program(*responses, prelude=""):
    return f"""from std.llm import mock
{prelude}
agent A:
    model = mock({list(responses)!r})
    def run(self, data: int) -> int:
        return self.query("compute", data)
"""


class FragmentTests(unittest.TestCase):
    def test_load_failure_is_atomic(self):
        s = Session()
        m = s.load_source(
            program(
                "class Valid:\n    n: int\nclass Invalid:\n    x = 1 / 0\nreturn 0",
                "class Valid:\n    n: int\nreturn 1",
            )
        )
        a = m.A()
        with self.assertRaises(QueryLoadError) as failed:
            a.run(1)
        self.assertIsInstance(failed.exception.__cause__, ZeroDivisionError)
        for name in ("Valid", "Invalid"):
            self.assertNotIn(name, vars(m))
            self.assertNotIn(name, s.symbols["main"])
            with self.assertRaises(KeyError):
                s.registry.lookup("main." + name)
        self.assertEqual(a.run(2), 1)
        self.assertEqual(s.registry.lookup("main.Valid").fields, {"n": "int"})

    def test_live_globals_nested_entry_and_conflict(self):
        s = Session()
        m = s.load_source(
            program(
                "def f() -> int:\n    return count\nreturn self.query('nested')",
                "global count\ncount = 5\nreturn f()",
                "def f() -> int:\n    return 6\nreturn f()",
                "return f()",
                prelude="count = 0",
            )
        )
        a = m.A()
        self.assertEqual(a.run(1), 5)
        self.assertEqual(attempts(a)[1].parent_id, attempts(a)[0].query_id)
        self.assertNotIn("_al_entry", vars(m))
        with self.assertRaises(QueryCompileError):
            a.run(2)
        m.count = 7
        self.assertEqual(m.A().run(0), 7)
        self.assertEqual(len(attempts(a)), 3)

    def test_no_capture_and_no_leaking_declarations(self):
        s = Session()
        a = s.load_source(
            program(
                "def f() -> int:\n    return params\nreturn f()",
                "def g() -> int:\n    return 0\nreturn budget",
                "return 42",
            )
        ).A()
        for key in ["f", "g"]:
            with self.assertRaises(QueryCompileError):
                a.run(1)
            self.assertNotIn(key, s.symbols["main"])
        self.assertEqual(a.run(1), 42)

    def test_dynamic_registration_is_per_session(self):
        s = Session()
        m = s.load_source(program("def f() -> int:\n    return 1\nreturn f()"))
        self.assertEqual(m.A().run(0), 1)
        with self.assertRaises(QueryCompileError):
            Session().load_source(program("return f()")).A().run(0)

    def test_result_checked_after_foreign_call(self):
        s = Session()
        m = s.load_source(program("return json.loads('\"wrong\"')", prelude="import json"))
        with self.assertRaises(QueryResultError):
            m.A().run(7)

    def test_type_mismatch_before_side_effect(self):
        s = Session()
        m = s.load_source(program("values.append(1)\nreturn 'oops'", prelude="values = []"))
        with self.assertRaises(QueryCompileError):
            m.A().run(2)
        self.assertEqual(m.values, [])

    def test_rebind_and_mutate(self):
        source = """from std.llm import mock
agent A:
    model = mock(["params.append(1)\\nparams = [2]\\nraise ValueError('stop')"])
    def run(self, xs: list[int]) -> None:
        return self.query("mutate", xs)
"""
        xs = []
        with self.assertRaises(ValueError):
            Session().load_source(source).A().run(xs)
        self.assertEqual(xs, [1])

    def test_static_code_cannot_assume_dynamic_name(self):
        with self.assertRaises(SyntaxError):
            Session().compile_source(program("pass") + "def main():\n    return f(1)\n")


class ProjectTests(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)

    def write(self, name, code):
        f = self.root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(code, encoding="utf-8")
        return f

    def test_check_does_not_import_or_run_initializers(self):
        self.write("al_fixture.py", "raise RuntimeError('loaded')\ndef f(x: int) -> str: pass\n")
        s = Session(self.root)
        s.compile_source("import al_fixture\nx = 1 / 0\n")
        self.assertNotIn("al_fixture", sys.modules)
        with self.assertRaises(SyntaxError):
            s.compile_source("from al_fixture import f\nx = f('bad')\n")

    def test_visibility_aliases_and_cache(self):
        self.write(
            "ops/helpers.al", "private n = 3\npublic def add(x: int) -> int:\n    return x+n\n"
        )
        s = Session(self.root)
        with self.assertRaises(SyntaxError):
            s.compile_source("from ops.helpers import n\n")
        m = s.load_source(
            "from ops.helpers import add as plus\nimport ops.helpers as op\ndef main():\n    return plus(1), op.add(2)\n"
        )
        self.assertEqual(m.main(), (4, 5))
        self.assertIs(m.op.add, m.plus)
        self.assertEqual(len(s.modules), 2)

    def test_circular_import(self):
        self.write("a.al", "import b\n")
        self.write("b.al", "import a\n")
        with self.assertRaisesRegex(SyntaxError, "Circular"):
            Session(self.root).compile_source("import a\n")

    def test_emitted_program_contains_dependencies(self):
        self.write("tools.al", "def answer() -> int:\n    return 42\n")
        path = self.write(
            "app.al",
            program("return answer()", prelude="from tools import answer")
            + "\ndef main():\n    print(A().run(0))\n",
        )
        s = Session(self.root)
        artifact = s.compile_file(path)
        text = s.emit(artifact)
        self.assertIn("class A(_al_agent)", text)
        self.write("tools.al", "def answer():\n    return 0\n")
        script = self.write("app.py", text)
        run = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "42")

    def test_cli_creates_output_directory(self):
        result = self.root / "build" / "demo.py"
        src = ROOT / "examples" / "calculator.al"
        subprocess.run(
            [sys.executable, "-m", "agentlang", "compile", str(src), "-o", str(result)],
            capture_output=True,
            check=True,
        )
        out = subprocess.check_output([sys.executable, str(result)], text=True)
        self.assertEqual(out.strip(), "25")

    def test_cli_diagnostics(self):
        path = self.write("bad.al", "# comment\n\ndef main() -> int:\n    return missing\n")
        run = subprocess.run(
            [sys.executable, "-m", "agentlang", "check", str(path)], capture_output=True, text=True
        )
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("line 4", run.stderr)
        self.assertIn("missing", run.stderr)

    def test_documented_examples(self):
        for file, output in [
            ("calculator", "25"),
            ("failure", "failed\n100\n16"),
            ("interop", "3.0\n[9, 16]"),
        ]:
            with self.subTest(example=file), contextlib.redirect_stdout(io.StringIO()) as buf:
                s = Session(ROOT / "examples")
                s.run_file(ROOT / "examples" / (file + ".al"))
                self.assertEqual(buf.getvalue().strip(), output)
