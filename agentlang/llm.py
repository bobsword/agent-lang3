import json
from dataclasses import dataclass, field
from urllib.request import Request, urlopen

from .errors import ModelError


@dataclass
class Model:
    name: str
    provider: str = "default"
    _responses: list[str] | None = field(default=None, repr=False)
    _position: int = field(default=0, repr=False)

    def complete(self, messages, providers):
        if self._responses is not None:
            if self._position >= len(self._responses):
                raise ModelError("Mock responses exhausted")
            result = self._responses[self._position]
            self._position += 1
            return result
        try:
            provider = providers[self.provider]
            result = provider(self.name, messages)
            if not isinstance(result, str):
                raise TypeError("Provider must return source text")
            return result
        except ModelError:
            raise
        except Exception as exc:
            raise ModelError(f"Model provider {self.provider}: {exc}") from exc


def model(name: str, provider: str = "default") -> Model:
    return Model(name, provider)


def mock(responses: list[str], name: str = "mock") -> Model:
    return Model(name, "mock", responses)


class OpenAICompatible:
    """Explicit host-configured chat completions provider."""

    def __init__(self, base_url: str, api_key: str | None = None, *, timeout=60):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def __call__(self, name, messages):
        if not self.api_key:
            raise ModelError("Missing API key")
        request = Request(
            self.base_url + "/chat/completions",
            data=json.dumps({"model": name, "messages": messages}).encode(),
            headers={"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=self.timeout) as response:
            return json.load(response)["choices"][0]["message"]["content"]
