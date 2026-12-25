"""Exercise the network adapter locally without transmitting any requests."""

import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch

from agentlang import Session
from agentlang.errors import ModelError

PROGRAM = """from std.llm import model
agent Calculator:
    model = model("example", provider="team")
    def start(self, x: int) -> int:
        return self.query("double", x)
"""


class ProviderTests(unittest.TestCase):
    @patch("agentlang.llm.urlopen")
    def test_completion_runs_through_the_compiler(self, urlopen):
        urlopen.return_value = BytesIO(
            json.dumps({"choices": [{"message": {"content": "return params * 2"}}]}).encode()
        )
        with patch.dict(
            os.environ,
            {
                "AL_BASE_URL": "https://example.invalid/v1/",
                "AL_PROVIDER": "team",
                "AL_API_KEY": "demo-secret",
            },
        ):
            session = Session.from_env()
            obj = session.load_source(PROGRAM).Calculator()
            urlopen.assert_not_called()
            self.assertEqual(obj.start(21), 42)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer demo-secret")
        body = json.loads(request.data)
        self.assertNotIn("demo-secret", request.data.decode())
        self.assertEqual(body["model"], "example")
        self.assertIn("Expected return type: int", body["messages"][0]["content"])
        self.assertIn("21", body["messages"][-1]["content"])

    def test_unknown_provider_fails_on_first_query(self):
        obj = Session().load_source(PROGRAM).Calculator()
        with self.assertRaises(ModelError) as err:
            obj.start(2)
        self.assertEqual(err.exception.stage, "request")
        self.assertEqual(err.exception.attempt, 1)
