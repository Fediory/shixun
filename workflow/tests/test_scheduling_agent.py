import copy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engine import api as engine
from top_level import LocalDemoClient, SharedScheduleClient
from shared_store import SharedScheduleStore
from workflow.evaluation import run_demo_evaluation
from workflow.replies import parse_candidate_reply
from workflow.llm_client import LLMConfig, OpenAICompatibleClient


LEAVE = dict(employee_id="E1", start_at="2026-11-28T07:30:00+08:00", end_at="2026-11-28T11:30:00+08:00")


class InspectThenChoose:
    def __init__(self):
        self.calls = []

    def choose_staffing_action(self, observation, allowed):
        self.calls.append(copy.deepcopy(observation))
        if "find_split_plan" in allowed:
            return dict(tool="find_split_plan", arguments={}, summary="先比较接力方案")
        return dict(tool="select_plan", arguments={"plan_id": "whole:E21"}, summary="比较工时与费用后选择 E21")


class InvalidTool:
    def choose_staffing_action(self, observation, allowed):
        return dict(tool="commit_assignment", arguments={"employee_id": "UNKNOWN"})


class FakeResponse:
    def __init__(self, body):
        import json
        self.body = json.dumps({"choices": [{"message": {"content": json.dumps(body)}}]}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


class AgentFlowTests(unittest.TestCase):
    def setUp(self):
        self.patcher = patch("workflow.coverage_agent.get_default_model_client", return_value=None)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.client = LocalDemoClient(agent_mode="auto")

    def leave(self, scenario="normal"):
        reset = self.client.reset_demo_scenario("reset", scenario, 0)
        return self.client.submit_leave_event("leave", LEAVE, reset["version"])

    def invitation(self, response):
        return next(row for row in response["data"]["invitations"] if row["status"] == "pending")

    def test_model_can_query_tool_then_select_evaluated_option(self):
        model = InspectThenChoose()
        with patch("workflow.coverage_agent.get_default_model_client", return_value=model):
            response = self.leave()
        event = response["data"]["events"][0]
        self.assertEqual(event["candidate"], "E21")
        self.assertEqual(event["agent_runs"][-1]["source"], "model")
        self.assertEqual(len(model.calls), 2)
        tools = [row["tool"] for row in event["agent_trace"]]
        self.assertIn("find_split_plan", tools)
        self.assertLess(tools.index("evaluate_plan"), tools.index("send_simulated_invitation"))
        self.assertFalse(event.get("confirmed_assignments"))

    def test_task_analysis_uses_verified_role_instead_of_model_guess(self):
        response = self.client.submit_leave_event("leave", dict(LEAVE, context={
            "agent_intent": {"source": "model", "affected_role": "unknown", "skills_needed": ["unknown"]},
        }), 0)
        self.assertTrue(response["ok"], response)
        event = response["data"]["events"][0]
        impact = event["impact_analysis"]
        self.assertEqual(event["understood_event"]["affected_role"], "unknown")
        self.assertEqual(impact["impacted_role"], event["gap"]["role"])
        self.assertNotIn("unknown", impact["required_skills"])
        self.assertTrue(impact["required_certifications"])

    def test_model_event_understanding_uses_the_configured_openai_protocol(self):
        calls = []
        config = LLMConfig("test-key", "https://example.test/v1", "test-model", 2, 300)
        response = {"intent": "sickness", "event_type": "leave", "employee_id": "E1",
                    "date": "2026-11-28", "start": 7.5, "end": 11.5, "reason": "发烧",
                    "affected_role": "senior", "skills_needed": ["senior_barista"],
                    "urgency": "high", "confidence": 0.99, "missing_fields": [], "summary": "员工发烧请假"}
        client = OpenAICompatibleClient(config, opener=lambda request, timeout: (calls.append(request) or FakeResponse(response)))
        understood = client.understand_leave_event("小李发烧，明早七点半到十一点半请假", {"employees": []})
        self.assertEqual(understood["employee_id"], "E1")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("test-key", calls[0].data.decode())

    def test_model_result_explanation_is_checked_against_executor_totals(self):
        from workflow.coverage_agent import explain_result

        class Explainer:
            def explain_staffing_result(self, evidence):
                return dict(summary="两段班次都完成确认。", reasons=["工时合规"],
                            cost_summary=evidence["cost_summary"], status=evidence["status"])

        event = dict(status="completed", cost_summary={"replacement_increment": 12000}, agent_trace=[])
        result = explain_result(event, Explainer())
        self.assertEqual(result["source"], "model")
        self.assertEqual(result["cost_summary"], event["cost_summary"])

    def test_invalid_model_tool_falls_back_without_writing_a_shift(self):
        with patch("workflow.coverage_agent.get_default_model_client", return_value=InvalidTool()):
            response = self.leave()
        event = response["data"]["events"][0]
        self.assertEqual(event["candidate"], "E2")
        self.assertEqual(event["agent_runs"][-1]["source"], "rules")
        self.assertTrue(any(row["tool"] == "model_fallback" for row in event["agent_trace"]))
        self.assertFalse(event.get("confirmed_assignments"))

    def test_partial_reply_needs_remaining_coverage_and_replay_is_safe(self):
        response = self.leave()
        invitation = self.invitation(response)
        parsed = parse_candidate_reply("九点之前可以", invitation)
        self.assertTrue(parsed["ok"])
        args = parsed["fields"]
        response = self.client.handle_candidate_reply("partial", invitation["id"], invitation["employee_id"],
                                                      expected_version=response["version"], **args)
        event = response["data"]["events"][0]
        self.assertEqual(event["status"], "negotiating")
        self.assertEqual(len(event["confirmed_assignments"]), 1)
        self.assertEqual(self.invitation(response)["assignment"]["start_at"], "2026-11-28T09:00:00+08:00")
        self.assertNotEqual(self.invitation(response)["employee_id"], invitation["employee_id"])
        self.assertFalse(response["data"]["change_orders"])
        next_invitation = self.invitation(response)
        final = self.client.handle_candidate_reply("complete", next_invitation["id"], next_invitation["employee_id"],
                                                   "yes", expected_version=response["version"])
        self.assertEqual(final["data"]["events"][0]["status"], "completed")
        self.assertEqual(final["data"]["gaps"], [])
        replay = self.client.handle_candidate_reply("complete", next_invitation["id"], next_invitation["employee_id"],
                                                    "yes", expected_version=response["version"])
        self.assertEqual(replay, final)
        self.assertEqual(len(final["data"]["events"][0]["confirmed_assignments"]), 2)
        self.assertIn("result_explanation", final["data"]["events"][0])
        self.assertIn("agent_trace", final["data"]["change_orders"][0])

    def test_invalid_partial_or_wrong_employee_does_not_mutate_state(self):
        response = self.leave()
        invitation = self.invitation(response)
        before = copy.deepcopy(self.client._state)
        invalid = self.client.handle_candidate_reply("invalid", invitation["id"], invitation["employee_id"],
                                                     "partial", start_at="2026-11-28T06:00:00+08:00",
                                                     end_at=LEAVE["end_at"], expected_version=response["version"])
        self.assertFalse(invalid["ok"])
        self.assertEqual(before, self.client._state)
        wrong = self.client.handle_candidate_reply("wrong", invitation["id"], "E21", "yes",
                                                   expected_version=response["version"])
        self.assertFalse(wrong["ok"])
        self.assertEqual(before, self.client._state)

    def test_additional_leave_invalidates_invitation_and_replans(self):
        response = self.leave()
        old = self.invitation(response)
        changed = self.client.submit_leave_event("new-leave", dict(LEAVE, employee_id=old["employee_id"],
                                                                                context={"availability_change": True}), response["version"])
        self.assertNotEqual(self.invitation(changed)["employee_id"], old["employee_id"])
        before = copy.deepcopy(self.client._state)
        stale = self.client.handle_candidate_reply("stale", old["id"], old["employee_id"], "yes",
                                                   expected_version=changed["version"])
        self.assertEqual(stale["code"], "STALE_INVITATION")
        self.assertEqual(before, self.client._state)

    def test_contingency_confirmation_keeps_gap_visible(self):
        response = self.leave("extreme")
        event = response["data"]["events"][0]
        self.assertEqual(event["status"], "unresolved")
        self.assertEqual(event["proposal"]["type"], "operational_contingency")
        confirmed = self.client.approve_or_assign_transfer("contingency", event["id"], "confirm_contingency",
                                                           {"option_id": "delay_service"}, response["version"])
        self.assertTrue(confirmed["ok"])
        self.assertEqual(confirmed["data"]["events"][0]["status"], "unresolved")
        self.assertTrue(confirmed["data"]["gaps"])
        self.assertFalse(confirmed["data"]["change_orders"])

    def test_reply_interpretation_rejects_ambiguity_and_out_of_bounds(self):
        invitation = self.invitation(self.leave())
        for text in ("可以吗？", "可能可以", "我和小陈各顶两小时", "只能补6点到9点", ""):
            self.assertFalse(parse_candidate_reply(text, invitation)["ok"], text)
        for text, answer in (("可以", "yes"), ("明天有课，来不了", "no"), ("我得晚半小时到", "partial")):
            parsed = parse_candidate_reply(text, invitation)
            self.assertTrue(parsed["ok"], text)
            self.assertEqual(parsed["fields"]["answer"], answer)

    def test_all_fixed_scenarios_preserve_hard_constraints(self):
        results = run_demo_evaluation(("rules",))
        self.assertEqual(len(results), 8)
        for row in results:
            self.assertEqual(row["hard_violations"], 0, row)
            if row["scenario"] == "extreme":
                self.assertEqual(row["status"], "unresolved")
                self.assertEqual(row["contingency"], "operational_contingency")
            else:
                self.assertEqual(row["status"], "completed", row)
                self.assertEqual(row["coverage_percent"], 100, row)

    def test_transfer_travel_is_checked(self):
        response = self.leave("transfer")
        event = response["data"]["events"][0]
        assignment = event["agent_plan"]["assignments"][0]
        state = copy.deepcopy(self.client._state)
        employee = next(row for row in state["employees"] if row["id"] == assignment["employee_id"])
        employee["availability"] = [{key: assignment[key] for key in ("start_at", "end_at")}]
        checked = engine.validate_assignment(state, assignment)
        self.assertIn("TRANSFER_TRAVEL_CONFLICT", [row["code"] for row in checked["violations"]])

    def test_expiry_resumes_with_a_new_candidate(self):
        response = self.leave()
        old = self.invitation(response)
        self.client._state["invitations"][0]["expires_at"] = "2000-01-01T00:00:00+08:00"
        refreshed = self.client.expire_invitations("tick", response["version"])
        self.assertTrue(refreshed["ok"])
        self.assertNotEqual(self.invitation(refreshed)["employee_id"], old["employee_id"])
        self.assertEqual(refreshed["data"]["invitations"][0]["status"], "expired")
        self.assertEqual(refreshed["data"]["events"][0]["agent_runs"][-1]["trigger"], "invitation expired")

    def test_shared_restart_resumes_partial_assignment_with_trace(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "shared.sqlite3"
            first = SharedScheduleClient(SharedScheduleStore(sqlite_path=path))
            response = first.submit_leave_event("leave", dict(
                LEAVE, start_at="2026-11-28T09:00:00+08:00", end_at="2026-11-28T11:00:00+08:00",
                context={"coverage_planning": True}), 0)
            invitation = self.invitation(response)
            response = first.handle_candidate_reply("partial", invitation["id"], invitation["employee_id"],
                                                     "partial", expected_version=response["version"],
                                                     start_at="2026-11-28T09:00:00+08:00", end_at="2026-11-28T10:00:00+08:00")
            second = SharedScheduleClient(SharedScheduleStore(sqlite_path=path))
            reopened = second.get_dashboard_state()
            self.assertEqual(response["data"]["events"], reopened["data"]["events"])
            invitation = self.invitation(reopened)
            final = second.handle_candidate_reply("finish", invitation["id"], invitation["employee_id"],
                                                   "yes", expected_version=reopened["version"])
            self.assertEqual(final["data"]["events"][0]["status"], "completed")
            self.assertEqual(final["data"]["gaps"], [])
            self.assertTrue(final["data"]["change_orders"][0]["agent_trace"])

    def test_old_invitation_without_agent_metadata_remains_usable(self):
        response = self.leave()
        invitation = self.invitation(response)
        self.client._state["invitations"][0].pop("assignment")
        event = self.client._state["events"][0]
        for key in ("agent_runs", "agent_trace", "agent_plan", "remaining_gaps"):
            event.pop(key, None)
        response = self.client.handle_candidate_reply("old-reply", invitation["id"], invitation["employee_id"],
                                                      "yes", expected_version=response["version"])
        self.assertTrue(response["ok"])
        self.assertEqual(response["data"]["gaps"], [])


if __name__ == "__main__":
    unittest.main()
