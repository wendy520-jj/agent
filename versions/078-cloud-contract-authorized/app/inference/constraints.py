"""Per-call schema hints for the local provider; never normalize model text."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

local_response_schema = ContextVar("local_response_schema", default=None)


@contextmanager
def constrained_response(schema):
    token = local_response_schema.set(deepcopy(schema))
    try:
        yield
    finally:
        local_response_schema.reset(token)
