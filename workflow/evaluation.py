"""Reproducible isolated demo runs with fixed employee reply policies."""

from copy import deepcopy
from datetime import datetime


def run_demo_evaluation(modes=("rules", "auto"), on_progress=None):
    from engine import api as engine
    from top_level import LocalDemoClient

    results = []
    for scenario in ("normal", "refusal", "partial_reply", "split", "conflict", "transfer", "extreme", "model_failure"):
        for mode in modes:
            client = LocalDemoClient(agent_mode=mode)
            response = client.reset_demo_scenario("reset", scenario, 0)
            response = client.submit_leave_event("leave", {
                "employee_id": "E1", "start_at": "2026-11-28T07:30:00+08:00",
                "end_at": "2026-11-28T11:30:00+08:00",
            }, response["version"])
            for turn in range(12):
                event = response["data"]["events"][0]
                if event["status"] in ("completed", "unresolved"):
                    break
                if event["status"] == "pending_approval":
                    response = client.approve_or_assign_transfer(f"approve-{turn}", event["id"], "approve",
                                                                  expected_version=response["version"])
                elif event["status"] == "pending_transfer":
                    candidates = event.get("transfer_candidates", [])
                    if not candidates:
                        break
                    response = client.approve_or_assign_transfer(f"transfer-{turn}", event["id"], "assign_transfer",
                                                                  {"employee_id": candidates[0], "confirmed": True}, response["version"])
                else:
                    invitation = next(row for row in response["data"]["invitations"]
                                      if row["event_id"] == event["id"] and row["status"] == "pending")
                    employee_id = invitation["employee_id"]
                    if scenario == "conflict" and turn == 0:
                        response = client.submit_leave_event("additional-leave", dict(
                            employee_id=employee_id, start_at=invitation["assignment"]["start_at"],
                            end_at=invitation["assignment"]["end_at"],
                            context={"availability_change": True}), response["version"])
                        continue
                    answer, fields = "yes", {}
                    if scenario == "refusal" and employee_id == "E2":
                        answer = "no"
                    if scenario == "partial_reply" and employee_id == "E2" and turn == 0:
                        answer = "partial"
                        fields = dict(start_at=invitation["assignment"]["start_at"], end_at="2026-11-28T09:00:00+08:00")
                    response = client.handle_candidate_reply(f"reply-{turn}", invitation["id"], employee_id,
                                                              answer, expected_version=response["version"], **fields)
            state = client._state
            event = state["events"][0]
            violations = []
            for assignment in event.get("confirmed_assignments", []):
                probe = deepcopy(state)
                probe["shifts"] = [row for row in probe["shifts"] if row["id"] != assignment["id"]]
                violations.extend(engine.validate_assignment(probe, assignment)["violations"])
            gaps = response["data"]["gaps"]
            hours_missing = sum((datetime.fromisoformat(row["end_at"]) - datetime.fromisoformat(row["start_at"])).total_seconds() / 3600
                                * row["missing"] for row in gaps)
            runs = event.get("agent_runs", [])
            results.append(dict(scenario=scenario, mode=mode, status=event["status"],
                                coverage_percent=round(max(0, 1 - hours_missing / 4) * 100, 1),
                                hard_violations=len(violations), remaining_gaps=len(gaps),
                                replacement_cost_cents=event.get("replacement_cost", 0),
                                cost_change_cents=response["data"]["metrics"]["change_from_original"],
                                invitations=len(state["invitations"]), planning_rounds=len(runs),
                                model_decisions=sum(run.get("model_tool_calls", 0) for run in runs),
                                planning_ms=sum(run["elapsed_ms"] for run in runs),
                                contingency=event.get("proposal", {}).get("type")))
            if on_progress:
                on_progress(len(results), 8 * len(modes))
    return results
