import unittest

from agentlang import Session
from agentlang.errors import ContextLimitError, ModelError, QueryCompileError


class RuntimeTests(unittest.TestCase):
    def run_program(self, source, **options):
        session = Session(**options)
        module = session.load_source(source, name="main")
        return session, module

    def test_dynamic_declaration_survives_execution_error(self):
        source = """from std.llm import mock
from std.history import attempts
agent A:
    model = mock(["def square(x: int) -> int:\\n    return x * x\\nraise ValueError('failed')", "return square(params)"])
    def start(self) -> int:
        try:
            x: int = self.query("first")
        except ValueError:
            pass
        y: int = self.query("second", 4)
        return y
def main():
    return A().start()
"""
        _, mod = self.run_program(source)
        self.assertEqual(mod.main(), 16)

    def test_shared_mutation(self):
        source = """from std.llm import mock
agent A:
    model = mock(["params['x'] = 2\\nreturn None"])
    def start(self, data: dict[str, int]) -> None:
        return self.query("modify", data)
def main():
    data = {"x": 1}
    A().start(data)
    return data["x"]
"""
        _, mod = self.run_program(source)
        self.assertEqual(mod.main(), 2)

    def test_compile_retry_records_failure(self):
        source = """from std.llm import mock
from std.history import attempts
agent A:
    model = mock(["return missing", "return 42"])
    def start(self) -> int:
        return self.query("answer")
def main():
    a = A()
    result = a.start()
    statuses = []
    for item in attempts(a):
        statuses.append(item.status)
    return result, statuses
"""
        _, mod = self.run_program(source, retries=1)
        self.assertEqual(mod.main(), (42, ["failed", "succeeded"]))

    def test_context_limit(self):
        source = """from std.llm import mock
agent A:
    model = mock(["return 1"])
    def start(self) -> int:
        return self.query("answer")
def main():
    return A().start()
"""
        _, mod = self.run_program(source, context_limit=1)
        with self.assertRaises(ContextLimitError):
            mod.main()

    def test_model_exhausted(self):
        source = """from std.llm import mock
agent A:
    model = mock([])
    def start(self) -> int:
        return self.query("answer")
def main():
    return A().start()
"""
        _, mod = self.run_program(source)
        with self.assertRaises(ModelError):
            mod.main()

    def test_caller_local_is_not_visible(self):
        source = """from std.llm import mock
agent A:
    model = mock(["return budget"])
    def start(self) -> int:
        budget = 10
        return self.query("answer")
def main():
    return A().start()
"""
        _, mod = self.run_program(source)
        with self.assertRaises(QueryCompileError):
            mod.main()

    def test_nested_compile_error_does_not_replay_parent(self):
        source = """from std.llm import mock
from std.history import attempts
from std.errors import QueryCompileError
agent A:
    model = mock(["return self.query('child')", "return missing", "return 7"])
    def start(self) -> int:
        try:
            return self.query("parent")
        except QueryCompileError:
            return 9
def main():
    a = A()
    result = a.start()
    return result, attempts(a)
"""
        _, mod = self.run_program(source)
        result, history = mod.main()
        self.assertEqual(result, 9)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[1].parent_id, history[0].query_id)
        self.assertEqual(history[0].status, "failed")
        self.assertEqual(history[1].stage, "compile")

    def test_history_snapshot_and_context_order(self):
        source = """from std.llm import mock
from std.history import attempts
agent A:
    model = mock(["return self.query('child')", "return 4", "return 8"])
    def start(self) -> int:
        first: int = self.query("parent")
        second: int = self.query("sibling")
        return first + second
def main():
    a = A()
    result = a.start()
    return result, attempts(a)
"""
        _, mod = self.run_program(source)
        result, history = mod.main()
        self.assertEqual(result, 12)
        self.assertEqual(len(history), 3)
        self.assertEqual(history[1].parent_id, history[0].query_id)
        self.assertIsNone(history[2].parent_id)
        self.assertTrue(all(a.status == "succeeded" for a in history))

    def test_nested_compile_retry_is_local(self):
        source = """from std.llm import mock
from std.history import attempts
agent A:
    model = mock(["return self.query('child')", "return missing", "return 4"])
    def start(self) -> int:
        return self.query("parent")
def main():
    a = A()
    result = a.start()
    return result, attempts(a)
"""
        _, mod = self.run_program(source, retries=1)
        result, history = mod.main()
        self.assertEqual(result, 4)
        self.assertEqual(len(history), 3)
        self.assertEqual(history[1].query_id, history[2].query_id)
        self.assertEqual(history[2].attempt, 2)


if __name__ == "__main__":
    unittest.main()
