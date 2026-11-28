import unittest

from ui.mock_client import MockClient, iso


class DemoFlowTests(unittest.TestCase):
    def setUp(self):
        self.client = MockClient()

    def leave(self, employee="E1", request="leave"):
        return self.client.submit_leave_event(
            request, {"employee_id": employee, "start_at": iso(7), "end_at": iso(11)}
        )

    def current_invitation(self):
        return next(row for row in self.client.get_dashboard_state()["data"]["invitations"]
                    if row["status"] == "pending")

    def reply(self, invitation, answer, request):
        return self.client.handle_candidate_reply(
            request, invitation["id"], invitation["employee_id"], answer, "有课" if answer == "no" else ""
        )

    def test_refusal_then_replacement_and_report(self):
        self.assertTrue(self.leave()["data"]["gaps"])
        first = self.current_invitation()
        self.assertEqual(first["employee_id"], "E2")
        self.reply(first, "no", "decline")
        second = self.current_invitation()
        self.assertEqual(second["employee_id"], "E3")
        completed = self.reply(second, "yes", "accept")
        self.assertEqual(completed["data"]["gaps"], [])
        order = completed["data"]["change_orders"][0]
        self.assertEqual([order["metrics"][key]["cost"] for key in ("original", "after_leave", "final")],
                         [32800, 16800, 30800])
        self.assertEqual(order["metrics"]["replacement_increment"], 14000)
        self.assertEqual(order["metrics"]["change_from_original"], -2000)
        self.assertTrue(completed["data"]["history"][0]["gaps"])
        self.assertEqual(completed, self.reply(second, "yes", "accept"))
        self.assertEqual(self.reply(second, "yes", "accept-again")["code"], "STALE_INVITATION")
        self.assertEqual(self.client.get_dashboard_state()["version"], completed["version"])

    def test_new_leave_invalidates_old_invitation(self):
        self.leave()
        previous = self.current_invitation()
        self.leave("E2", "second-leave")
        self.assertEqual(self.current_invitation()["employee_id"], "E3")
        self.assertEqual(self.reply(previous, "yes", "old-reply")["code"], "STALE_INVITATION")

    def test_approval_preserves_gap_until_transfer(self):
        self.client.reset_demo_scenario("reset", "transfer", expected_version=0)
        data = self.leave()["data"]
        event = data["events"][0]
        self.assertEqual(event["status"], "pending_approval")
        approved = self.client.approve_or_assign_transfer("approve", event["id"], "approve")
        self.assertEqual(approved["data"]["events"][0]["status"], "pending_transfer")
        self.assertTrue(approved["data"]["gaps"])
        assigned = self.client.approve_or_assign_transfer(
            "assign", event["id"], "assign_transfer", {"employee_id": "T1"}
        )
        self.assertEqual(assigned["data"]["gaps"], [])
        self.assertEqual(assigned["data"]["approvals"][0]["status"], "assigned")

    def test_overtime_and_stale_version(self):
        self.client.reset_demo_scenario("reset", "overtime", expected_version=0)
        result = self.leave()
        exclusions = result["data"]["events"][0]["exclusions"]
        reasons = next(row["reasons"] for row in exclusions if row["employee"] == "E4")
        self.assertIn("周工时 43.0 > 上限 40", reasons)
        conflict = self.client.reset_demo_scenario("stale", "normal", expected_version=0)
        self.assertEqual(conflict["code"], "VERSION_CONFLICT")

    def test_input_error_and_model_fallback_leave_state_intact(self):
        incomplete = self.client.submit_leave_event("missing", {"message": "明天来不了"})
        self.assertEqual(incomplete["code"], "NEEDS_INPUT")
        result = self.client.submit_leave_event(
            "model", {"message": "小李明天7到11点请假", "context": {"simulate_unavailable": True}}
        )
        self.assertEqual(result["code"], "MODEL_UNAVAILABLE")
        bad = self.client.submit_leave_event(
            "invalid", {"employee_id": "E1", "start_at": iso(11), "end_at": iso(7)}
        )
        self.assertEqual(bad["code"], "INVALID_INPUT")
        self.assertEqual(self.client.get_dashboard_state()["version"], 0)
        self.assertTrue(self.leave()["ok"])


if __name__ == "__main__":
    unittest.main()
