"""Deterministic engine mock for workflow tests and local demonstrations."""

from copy import deepcopy

from .engine_api import EngineAPI, copy_call_arguments


class MockEngine(EngineAPI):
    """Configurable, side-effect-free implementation of ``EngineAPI``.

    Each method records a defensive copy of its arguments in ``calls``.  A
    test can provide fixed responses without importing or depending on the
    unfinished ``engine/`` package.
    """

    def __init__(self, candidates=None, validation=None, metrics=None, solved=None):
        self.candidates = list(candidates or [])
        self.validation = deepcopy(validation or {"valid": True, "violations": []})
        self.metrics = deepcopy(metrics or {})
        self.solved = deepcopy(solved)
        self.calls = []

    def validate_assignment(self, state, assignment):
        self.calls.append(("validate_assignment",) + copy_call_arguments(state, assignment))
        return deepcopy(self.validation)

    def find_candidates(self, state, gap):
        self.calls.append(("find_candidates",) + copy_call_arguments(state, gap))
        return deepcopy(self.candidates)

    def calculate_metrics(self, state):
        self.calls.append(("calculate_metrics",) + copy_call_arguments(state))
        return deepcopy(self.metrics)

    def solve_gaps(self, state, gaps):
        self.calls.append(("solve_gaps",) + copy_call_arguments(state, gaps))
        if self.solved is not None:
            return deepcopy(self.solved)
        return {"gaps": deepcopy(gaps), "candidates": deepcopy(self.candidates)}

