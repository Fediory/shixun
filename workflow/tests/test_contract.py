import unittest

from workflow.contracts import (
    EVENT_STATUSES,
    INVITATION_STATUSES,
    RESULT_CODES,
)
from workflow.engine_api import ENGINE_API_METHODS, validate_engine_api
from workflow.mock_engine import MockEngine
from workflow.api import transition


class ContractTests(unittest.TestCase):
    def test_status_codes_and_state_names_are_frozen(self):
        self.assertIn("OK", RESULT_CODES)
        self.assertIn("NEEDS_INPUT", RESULT_CODES)
        self.assertIn("MODEL_UNAVAILABLE", RESULT_CODES)
        self.assertIn("pending_approval", EVENT_STATUSES)
        self.assertIn("pending_transfer", EVENT_STATUSES)
        self.assertIn("invalidated", INVITATION_STATUSES)

    def test_mock_implements_engine_protocol_without_mutating_inputs(self):
        engine = MockEngine(candidates=[{"employee_id": "E2", "cost": 20}])
        self.assertTrue(validate_engine_api(engine))
        state = {"version": 1}
        gap = {"date": "2026-11-29", "start": 7, "end": 11, "role": "senior"}
        self.assertEqual(engine.find_candidates(state, gap)[0]["employee_id"], "E2")
        self.assertEqual(engine.validate_assignment(state, gap)["valid"], True)
        self.assertEqual(
            [call[0] for call in engine.calls],
            ["find_candidates", "validate_assignment"],
        )
        self.assertEqual(state, {"version": 1})
        self.assertEqual(gap["start"], 7)
        self.assertEqual(set(ENGINE_API_METHODS), {
            "validate_assignment",
            "find_candidates",
            "calculate_metrics",
            "solve_gaps",
        })

    def test_incomplete_transition_does_not_mutate_state(self):
        state = {"version": 3, "events": []}
        new_state, response = transition(state, {"type": "submit_leave"}, MockEngine())
        self.assertEqual(new_state, state)
        self.assertIsNot(new_state, state)
        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "NEEDS_INPUT")

    def test_invalid_engine_is_rejected_before_transition(self):
        with self.assertRaises(TypeError):
            transition({}, {}, object())


if __name__ == "__main__":
    unittest.main()

