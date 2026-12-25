import json
from contextvars import ContextVar
from dataclasses import dataclass, replace
from itertools import count

from .errors import (
    ContextLimitError,
    ModelError,
    QueryCompileError,
    QueryLoadError,
    QueryResultError,
)
from .llm import Model

_active = ContextVar("al_active_queries", default=())
_ids = count(1)


def summary(value, registry=None):
    try:
        if registry is not None and type(value) in registry.python_types:
            fields = registry.type_of(value).fields
            if fields:
                data = vars(value)
                return repr({name: data[name] for name in fields if name in data})
        return repr(value)
    except Exception:
        return "<unrepresentable>"


@dataclass
class Attempt:
    query_id: str
    parent_id: str | None
    attempt: int
    prompt: str
    params_summary: str
    source: str | None = None
    status: str = "running"
    stage: str = "request"
    error: str | None = None
    result_summary: str | None = None


def attempts(agent):
    return [replace(a) for a in agent._al_history()]


class Agent:
    def _al_history(self):
        return self.__dict__.setdefault("_al_attempts", [])

    def _al_events(self):
        return self.__dict__.setdefault("_al_event_log", [])

    def query(self, prompt, params=None, *, _al_expected="Any", _al_params="Any"):
        session = self._al_session
        stack = _active.get()
        parent = next((qid for obj, qid in reversed(stack) if obj is self), None)
        qid = str(next(_ids))
        history = self._al_history()
        token = _active.set(stack + ((self, qid),))
        try:
            for index in range(1, session.retries + 2):
                # Build before inserting this attempt so the current request occurs once.
                previous = list(self._al_events())
                record = Attempt(qid, parent, index, prompt, summary(params, session.registry))
                history.append(record)
                try:
                    record.stage = "context"
                    messages = self._al_messages(previous, record, _al_expected, _al_params)
                    self._al_events().append(
                        (
                            "user",
                            f"Query {qid} parent {parent} attempt {index}: {prompt}\nParams: {record.params_summary}",
                        )
                    )
                    size = len(json.dumps(messages, ensure_ascii=False))
                    if session.context_limit is not None and size > session.context_limit:
                        raise ContextLimitError(
                            "Context exceeds configured character limit",
                            stage="context",
                            query_id=qid,
                            attempt=index,
                        )
                    record.stage = "request"
                    model = getattr(self, "model", None)
                    if not isinstance(model, Model):
                        raise ModelError(
                            "Agent requires a Model", stage="request", query_id=qid, attempt=index
                        )
                    record.source = model.complete(messages, session.providers)
                    self._al_events().append(("assistant", record.source))
                    record.stage = "compile"
                    try:
                        artifact = session.compile_fragment(
                            record.source,
                            self._al_module,
                            self._al_type,
                            _al_params,
                            _al_expected,
                            f"<query {qid} attempt {index}>",
                        )
                    except (SyntaxError, ValueError) as exc:
                        raise QueryCompileError(
                            str(exc), stage="compile", query_id=qid, attempt=index
                        ) from exc
                    record.stage = "load"
                    try:
                        entry = session.load_fragment(artifact)
                    except Exception as exc:
                        raise QueryLoadError(
                            str(exc), stage="load", query_id=qid, attempt=index
                        ) from exc
                    record.stage = "execute"
                    result = entry(self, prompt, params)
                    record.stage = "result"
                    if not session.registry.conforms(result, _al_expected):
                        raise QueryResultError(
                            f"Expected {_al_expected}, got {type(result).__name__}",
                            stage="result",
                            query_id=qid,
                            attempt=index,
                        )
                    record.status = "succeeded"
                    record.result_summary = summary(result)
                    self._al_events().append(
                        ("user", f"Query {qid} succeeded: {record.result_summary}")
                    )
                    return result
                except Exception as exc:
                    record.status = "failed"
                    record.error = f"{type(exc).__name__}: {exc}"
                    self._al_events().append(
                        (
                            "user",
                            f"Query {qid} attempt {index} failed at {record.stage}: {record.error}",
                        )
                    )
                    if record.stage in ("context", "request") and isinstance(
                        exc, (ModelError, ContextLimitError)
                    ):
                        exc.query_id = qid
                        exc.attempt = index
                        exc.stage = exc.stage or record.stage
                    if (
                        record.stage == "compile"
                        and isinstance(exc, QueryCompileError)
                        and index <= session.retries
                    ):
                        continue
                    raise
        finally:
            _active.reset(token)

    def _al_messages(self, previous, record, expected, params_type):
        session = self._al_session
        system = (
            "You are an AgentLang programmer. Return only AL code. "
            "Use Python-style indentation and annotations, without Markdown, imports, or a main wrapper. "
            "You receive self, prompt: str and params. Caller locals are unavailable. "
            "You may begin with def, class, or agent declarations. These persist at module scope "
            "and cannot capture the three arguments or replace existing declarations. "
            "Follow declarations with the function body, for example: return params * 2. "
            "Return a value of the requested type. Use self.query for further tasks.\n"
            f"Available declarations:\n{session.describe(self._al_module)}\n"
            f"Expected return type: {expected}\nParameter type: {params_type}"
        )
        messages = [{"role": "system", "content": system}]
        for role, content in previous:
            messages.append({"role": role, "content": content})
        try:
            schema = json.dumps(session.registry.json_schema(params_type), ensure_ascii=False)
        except (ValueError, KeyError, TypeError, AttributeError):
            schema = "{}"
        messages.append(
            {
                "role": "user",
                "content": f"Query: {record.prompt}\nParams ({params_type}): {record.params_summary}\nSchema: {schema}",
            }
        )
        return messages
