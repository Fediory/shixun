import unittest

from top_level import LocalDemoClient


class OfflineIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.client = LocalDemoClient()

    def _leave(self, version):
        return self.client.submit_leave_event("leave", {
            "message": "店长，我是小李，今晚发烧，明天早上七点半到十一点半的班来不了。"
        }, version)

    def _reply(self, response, answer):
        invitation, = [row for row in response["data"]["invitations"] if row["status"] == "pending"]
        return self.client.handle_candidate_reply(answer, invitation["id"], invitation["employee_id"],
                                                  answer, expected_version=response["version"])

    def test_half_hour_refusal_and_confirmation(self):
        initial = self.client.get_dashboard_state()
        self.assertEqual(len(initial["data"]["employees"]), 400)
        self.assertEqual(initial["data"]["gaps"], [])
        self.assertEqual(initial["data"]["schedule_dates"], ["2026-11-28", "2026-11-29", "2026-11-30"])
        daily = initial["data"]["payroll_by_date"]
        self.assertEqual(len(daily["2026-11-29"]["scope"]["periods"]), 3)
        self.assertGreater(daily["2026-11-28"]["metrics"]["final"]["cost"],
                           initial["data"]["metrics"]["final"]["cost"])
        first = self._leave(initial["version"])
        self.assertTrue(first["ok"], first["message"])
        gap, = first["data"]["gaps"]
        self.assertEqual(gap["start_at"], "2026-11-28T07:30:00+08:00")
        event, = first["data"]["events"]
        self.assertEqual(event["candidate"], "E2")
        self.assertIn("WEEKLY_HOURS_EXCEEDED", {item["code"] for row in event["excluded"]
                                               if row["employee_id"] == "E3"
                                               for item in row["violations"]})
        second = self._reply(first, "no")
        self.assertNotEqual(second["data"]["events"][0]["candidate"], "E2")
        complete = self._reply(second, "yes")
        self.assertTrue(complete["ok"])
        self.assertEqual(complete["data"]["gaps"], [])
        order, = complete["data"]["change_orders"]
        metrics = complete["data"]["metrics"]
        self.assertEqual(metrics, order["metrics"])
        self.assertEqual(metrics["replacement_increment"], 13200)
        daily = complete["data"]["payroll_by_date"]
        self.assertEqual(daily["2026-11-28"]["metrics"]["replacement_increment"], 13200)
        self.assertEqual(daily["2026-11-29"]["metrics"]["replacement_increment"], 0)
        self.assertEqual(metrics["change_from_original"], -2800)
        self.assertEqual(self._reply(second, "yes"), complete)

    def test_cross_store_transfer_requires_confirmation(self):
        reset = self.client.reset_demo_scenario("reset", "transfer", 0)
        leave = self._leave(reset["version"])
        event, = leave["data"]["events"]
        self.assertEqual(event["status"], "pending_approval")
        approved = self.client.approve_or_assign_transfer("approve", event["id"], "approve",
                                                          expected_version=leave["version"])
        event, = approved["data"]["events"]
        self.assertTrue(approved["data"]["gaps"])
        candidate = event["transfer_candidates"][0]
        unconfirmed = self.client.approve_or_assign_transfer("unconfirmed", event["id"], "assign_transfer",
                                                             {"employee_id": candidate}, approved["version"])
        self.assertEqual(unconfirmed["code"], "NEEDS_INPUT")
        done = self.client.approve_or_assign_transfer("assign", event["id"], "assign_transfer",
                                                      {"employee_id": candidate, "confirmed": True},
                                                      approved["version"])
        self.assertTrue(done["ok"])
        self.assertEqual(done["data"]["gaps"], [])
        shift = next(row for row in done["data"]["schedule"] if row["id"].startswith("transfer-"))
        self.assertEqual(shift["store_id"], "S1")
        self.assertNotEqual(shift["source_store_id"], "S1")
