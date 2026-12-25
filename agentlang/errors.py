class QueryError(Exception):
    def __init__(self, message, *, stage=None, query_id=None, attempt=None):
        super().__init__(message)
        self.stage = stage
        self.query_id = query_id
        self.attempt = attempt


class ModelError(QueryError):
    pass


class ContextLimitError(QueryError):
    pass


class QueryCompileError(QueryError):
    pass


class QueryLoadError(QueryError):
    pass


class QueryResultError(QueryError):
    pass
