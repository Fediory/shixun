"""The dependency-injected engine protocol used by workflow.

Workflow must depend on these method names and return shapes only.  The real
rules implementation belongs to ``engine/`` and will be connected later by
the integration layer.
"""

from copy import deepcopy


ENGINE_API_METHODS = (
    "validate_assignment",
    "find_candidates",
    "calculate_metrics",
    "solve_gaps",
)


class EngineAPI(object):
    """Small Python 3.7-compatible protocol base class.

    Subclasses may implement these methods directly; no engine internals are
    imported by workflow.
    """

    def validate_assignment(self, state, assignment):
        raise NotImplementedError

    def find_candidates(self, state, gap):
        raise NotImplementedError

    def calculate_metrics(self, state):
        raise NotImplementedError

    def solve_gaps(self, state, gaps):
        raise NotImplementedError


def validate_engine_api(engine_api):
    """Validate an injected object without invoking or mutating it."""

    missing = [
        name
        for name in ENGINE_API_METHODS
        if not callable(getattr(engine_api, name, None))
    ]
    if missing:
        raise TypeError("engine_api is missing methods: %s" % ", ".join(missing))
    return True


def copy_call_arguments(*values):
    """Return defensive copies for mock call history."""

    return tuple(deepcopy(value) for value in values)

