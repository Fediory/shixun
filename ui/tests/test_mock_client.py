import unittest

from ui.mock_client import DATE, WEEK, MockClient, iso


class DemoFlowTests(unittest.TestCase):
    def setUp(self):
        self.client = MockClient()

    def leave(self, employee="E1", request="leave"):
        return self.client.submit_leave_event(
            request, {"employee_id": employee, "start_at": iso(9), "end_at": iso(11)}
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
                         [111700, 103700, 110700])
        self.assertEqual(order["metrics"]["replacement_increment"], 7000)
        self.assertEqual(order["metrics"]["change_from_original"], -1000)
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
        self.assertIn("周工时 41.0 > 上限 40", reasons)
        conflict = self.client.reset_demo_scenario("stale", "normal", expected_version=0)
        self.assertEqual(conflict["code"], "VERSION_CONFLICT")

    def test_saturday_leave_only_changes_saturday_payroll_and_coverage(self):
        saturday = WEEK[-2]
        original = self.client.get_dashboard_state()["data"]
        self.assertEqual(len(original["schedule_dates"]), 7)
        self.assertEqual({row["start_at"][:10] for row in original["schedule"]}, set(WEEK))
        result = self.client.submit_leave_event("saturday-leave", {
            "employee_id": "E1", "start_at": iso(9, saturday), "end_at": iso(11, saturday)
        })
        self.assertTrue(result["ok"])
        data = result["data"]
        self.assertEqual({row["start_at"][:10] for row in data["gaps"]}, {saturday})
        self.assertEqual(data["payroll_by_date"][saturday]["metrics"]["final"]["cost"], 103700)
        self.assertEqual(data["payroll_by_date"][DATE]["metrics"]["final"]["cost"], 111700)
        invitation = self.current_invitation()
        self.assertEqual(invitation["employee_id"], "E2")
        completed = self.reply(invitation, "yes", "saturday-accept")["data"]
        self.assertFalse(completed["gaps"])
        order = completed["change_orders"][0]
        self.assertEqual(order["metrics"]["final"]["cost"], 109700)
        self.assertEqual({row["start_at"][:10] for row in order["final_schedule"]}, {saturday})

    def test_business_hours_are_fully_staffed(self):
        data = self.client.get_dashboard_state()["data"]
        self.assertEqual(data["gaps"], [])
        for index, day in enumerate(WEEK):
            shifts = [row for row in data["schedule"] if row["start_at"].startswith(day)]
            periods = {(row["start_at"][11:16], row["end_at"][11:16]) for row in shifts}
            if index < 5:
                self.assertEqual(periods, {("07:00", "13:00"), ("13:00", "19:00")})
            else:
                self.assertEqual(periods, {
                    ("07:00", "09:00"), ("09:00", "11:00"), ("11:00", "14:00"),
                    ("14:00", "16:00"), ("16:00", "21:00")
                })
        self.assertTrue(all(hours <= 40 for hours in data["metrics"]["final"]["hours_by_employee"].values()))

    def test_afternoon_leave_and_cover_do_not_disturb_morning(self):
        result = self.client.submit_leave_event("afternoon", {
            "employee_id": "E1", "start_at": iso(14), "end_at": iso(16)
        })
        self.assertTrue(result["ok"])
        data = result["data"]
        self.assertEqual({row["start_at"][11:16] for row in data["gaps"]}, {"14:00", "15:00"})
        self.assertTrue(any(row["employee_id"] == "E1" and row["start_at"] == iso(9)
                            and row["end_at"] == iso(11) for row in data["schedule"]))
        completed = self.reply(self.current_invitation(), "yes", "accept-afternoon")
        self.assertEqual(completed["data"]["gaps"], [])

    def test_input_error_and_model_fallback_leave_state_intact(self):
        incomplete = self.client.submit_leave_event("missing", {"message": "明天来不了"})
        self.assertEqual(incomplete["code"], "NEEDS_INPUT")
        result = self.client.submit_leave_event(
            "model", {"message": "林小满明天9到11点请假", "context": {"simulate_unavailable": True}}
        )
        self.assertEqual(result["code"], "MODEL_UNAVAILABLE")
        bad = self.client.submit_leave_event(
            "invalid", {"employee_id": "E1", "start_at": iso(11), "end_at": iso(9)}
        )
        self.assertEqual(bad["code"], "INVALID_INPUT")
        self.assertEqual(self.client.get_dashboard_state()["version"], 0)
        self.assertTrue(self.leave()["ok"])


if __name__ == "__main__":
    unittest.main()
