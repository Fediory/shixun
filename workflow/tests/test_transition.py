import copy
import unittest

from app import seed
from workflow.api import transition
from workflow.mock_engine import MockEngine


def submit(state, engine, **payload):
    return transition(state, {
        "type": "submit_leave",
        "payload": payload,
    }, engine)


class TransitionTests(unittest.TestCase):
    def test_a01_normal_replacement(self):
        state, result = submit(seed(), MockEngine(candidates=["E2", "E3"]),
                               employee_id="E1", date="2026-11-29", start=7, end=11)
        self.assertEqual(result["code"], "OK")
        invitation = state["invitations"][0]["id"]
        state, result = transition(state, {"type": "candidate_reply", "invitation_id": invitation,
                                            "employee_id": "E2", "answer": "yes"},
                                    MockEngine(candidates=["E2", "E3"]))
        self.assertEqual(result["code"], "OK")
        self.assertEqual(state["events"][0]["status"], "completed")
        self.assertIn("original", state["metrics"])
        self.assertIn("after_leave", state["metrics"])
        self.assertIn("final", state["metrics"])

    def test_a02_refusal_advances_without_duplicate_invitation(self):
        engine = MockEngine(candidates=["E2", "E3"])
        state, _ = submit(seed(), engine, employee_id="E1", date="2026-11-29", start=7, end=11)
        state, result = transition(state, {"type": "candidate_reply", "invitation_id": "INV1",
                                            "employee_id": "E2", "answer": "no", "reason": "class"}, engine)
        self.assertEqual(result["code"], "OK")
        self.assertEqual(state["events"][0]["candidate"], "E3")
        self.assertEqual(state["events"][0]["tried"], ["E2"])
        self.assertEqual(state["invitations"][1]["employee_id"], "E3")

    def test_a03_weekly_limit_is_excluded(self):
        engine = MockEngine(candidates=["E4"])
        state, result = submit(seed(), engine, employee_id="E1", date="2026-11-29", start=7, end=11)
        self.assertEqual(result["code"], "OK")
        self.assertEqual(state["events"][0]["status"], "pending_approval")
        reasons = str(state["events"][0]["excluded"])
        self.assertIn("weekly hours", reasons)

    def test_a04_no_candidate_enters_approval_with_gap(self):
        state, _ = submit(seed(), MockEngine(candidates=[]), employee_id="E1",
                           date="2026-11-29", start=7, end=11)
        event = state["events"][0]
        self.assertEqual(event["status"], "pending_approval")
        self.assertEqual(len(state["invitations"]), 0)
        self.assertEqual(len(state["events"]), 1)
        self.assertTrue(state["events"][0].get("proposal"))

    def test_a05_partial_leave_only_replaces_intersection(self):
        engine = MockEngine(candidates=["E2"])
        state, _ = submit(seed(), engine, employee_id="E1", date="2026-11-29", start=8, end=10)
        self.assertEqual([(x["start"], x["end"]) for x in state["shifts"]], [(7, 8), (10, 11), (7, 11), (7, 11)])
        state, result = transition(state, {"type": "reply", "invitation_id": "INV1",
                                            "employee_id": "E2", "answer": "yes"}, engine)
        self.assertEqual(result["code"], "OK")
        self.assertEqual(state["events"][0]["gap"]["start"], 8.0)
        self.assertEqual(state["events"][0]["gap"]["end"], 10.0)

    def test_a06_schedule_change_invalidates_old_invitation(self):
        engine = MockEngine(candidates=["E2", "E3"])
        state, _ = submit(seed(), engine, employee_id="E1", date="2026-11-29", start=7, end=11)
        old_state = copy.deepcopy(state)
        state, _ = submit(state, engine, employee_id="E2", date="2026-11-29", start=7, end=11)
        self.assertEqual(state["invitations"][0]["status"], "invalidated")
        self.assertEqual(state["events"][0]["candidate"], "E3")
        stale, result = transition(state, {"type": "candidate_reply", "invitation_id": "INV1",
                                            "employee_id": "E2", "answer": "yes"}, engine)
        self.assertEqual(result["code"], "STALE_INVITATION")
        self.assertEqual(stale, state)
        self.assertEqual(old_state["version"], 1)

    def test_a07_duplicate_reply_and_request_are_safe(self):
        engine = MockEngine(candidates=["E2"])
        state, first = transition(seed(), {"type": "submit_leave", "request_id": "req-1",
                                           "payload": {"employee_id": "E1", "date": "2026-11-29", "start": 7, "end": 11}}, engine)
        version = state["version"]
        replay, replay_result = transition(state, {"type": "submit_leave", "request_id": "req-1",
                                                   "payload": {"employee_id": "E1", "date": "2026-11-29", "start": 7, "end": 11}}, engine)
        self.assertEqual(replay_result, first)
        self.assertEqual(replay["version"], version)
        state, _ = transition(state, {"type": "candidate_reply", "invitation_id": "INV1",
                                       "employee_id": "E2", "answer": "yes"}, engine)
        count = len(state["schedule"])
        unchanged, result = transition(state, {"type": "candidate_reply", "invitation_id": "INV1",
                                                "employee_id": "E2", "answer": "yes"}, engine)
        self.assertEqual(result["code"], "STALE_INVITATION")
        self.assertEqual(len(unchanged["schedule"]), count)

    def test_a08_bad_input_returns_questions_without_event(self):
        original = seed()
        state, result = transition(original, {"type": "submit_leave", "payload": {"message": "小李请假"}},
                                   MockEngine())
        self.assertEqual(result["code"], "NEEDS_INPUT")
        self.assertEqual(result["missing"], ["date", "start", "end"])
        self.assertEqual(state, original)

    def test_a09_weekly_limit_is_calculated_by_natural_week(self):
        state = {
            "version": 0,
            "employees": [
                {"id": "E1", "name": "A", "role": "senior", "rate": 10},
                {"id": "E2", "name": "B", "role": "senior", "rate": 10},
            ],
            "shifts": [
                {"id": "S1", "employee_id": "E1", "date": "2026-11-23", "start": 0, "end": 38, "role": "senior"},
                {"id": "S2", "employee_id": "E1", "date": "2026-11-30", "start": 0, "end": 2, "role": "senior"},
            ],
            "rules": {"weekly_limit": 40},
        }
        engine = MockEngine(candidates=["E1"])
        state, result = submit(state, engine, employee_id="E2", date="2026-11-30", start=2, end=6, role="senior")
        self.assertEqual(result["code"], "OK")
        self.assertEqual(state["events"][0]["candidate"], "E1")

    def test_a10_approval_then_confirmed_transfer(self):
        engine = MockEngine(candidates=[])
        state, _ = submit(seed(), engine, employee_id="E1", date="2026-11-29", start=7, end=11)
        state, result = transition(state, {"type": "approve", "event_id": "EV1", "approver_id": "M1"}, engine)
        self.assertEqual(result["code"], "OK")
        self.assertEqual(state["events"][0]["status"], "pending_transfer")
        state, result = transition(state, {"type": "assign_transfer", "event_id": "EV1",
                                           "payload": {"employee_id": "X1", "source_store_id": "STORE-2", "confirmed": True}}, engine)
        self.assertEqual(result["code"], "OK")
        self.assertEqual(state["events"][0]["status"], "completed")
        self.assertTrue(state["schedule"][-1]["borrowed"])
        self.assertEqual(state["approvals"][0]["status"], "executed")

    def test_expired_invitation_is_marked_and_cannot_assign(self):
        engine = MockEngine(candidates=["E2"])
        state, _ = submit(seed(), engine, employee_id="E1", date="2026-11-29", start=7, end=11)
        state["invitations"][0]["expires_at"] = "2000-01-01T00:00:00"
        expired, response = transition(state, {"type": "candidate_reply", "invitation_id": "INV1",
                                                "employee_id": "E2", "answer": "yes"}, engine)
        self.assertEqual(response["code"], "STALE_INVITATION")
        self.assertEqual(expired["invitations"][0]["status"], "expired")
        self.assertEqual(expired["version"], state["version"] + 1)


if __name__ == "__main__":
    unittest.main()

