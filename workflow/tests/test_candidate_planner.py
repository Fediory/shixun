import unittest
from unittest.mock import patch

from app import seed
from workflow.api import transition
from workflow.candidate_planner import plan_candidates
from workflow.mock_engine import MockEngine


class ReversePlanner:
    def rank_candidates(self, evidence):
        return {
            "ranking": [
                {"employee_id": row["employee_id"], "reason": "近期工时与费用综合考虑"}
                for row in reversed(evidence["candidates"])
            ],
            "summary": "优先安排近期负担较轻的员工",
        }


class InvalidPlanner:
    def rank_candidates(self, evidence):
        return {"ranking": [{"employee_id": "UNKNOWN", "reason": "推荐"}]}


class CandidatePlannerTests(unittest.TestCase):
    def test_model_order_is_used_and_refusal_replans(self):
        engine = MockEngine(candidates=["E2", "E3"])
        with patch("workflow.candidate_planner.get_default_model_client", return_value=ReversePlanner()):
            state, response = transition(seed(), {
                "type": "submit_leave", "payload": {
                    "employee_id": "E1", "date": "2026-11-29", "start": 7, "end": 11,
                },
            }, engine)
            self.assertTrue(response["ok"])
            event = state["events"][0]
            self.assertEqual(event["candidate"], "E3")
            self.assertEqual(event["decision_history"][0]["source"], "model")
            self.assertEqual(event["decision_history"][0]["baseline_ids"], ["E2", "E3"])
            state, response = transition(state, {
                "type": "candidate_reply", "invitation_id": "INV1",
                "employee_id": "E3", "answer": "no",
            }, engine)
        self.assertTrue(response["ok"])
        self.assertEqual(state["events"][0]["candidate"], "E2")
        self.assertEqual(len(state["events"][0]["decision_history"]), 2)

    def test_unknown_candidate_falls_back_to_rules(self):
        state = seed()
        gap = {"date": "2026-11-29", "start": 7, "end": 11, "role": "senior"}
        candidates = [{"employee_id": "E3", "cost": 30, "weekly_hours": 8},
                      {"employee_id": "E2", "cost": 20, "weekly_hours": 12}]
        ordered, plan = plan_candidates(state, gap, candidates, InvalidPlanner())
        self.assertEqual([row["employee_id"] for row in ordered], ["E2", "E3"])
        self.assertEqual(plan["source"], "rules")
        self.assertEqual(plan["model_error"], "ValueError")


if __name__ == "__main__":
    unittest.main()
