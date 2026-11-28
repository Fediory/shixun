"""Bounded tool-using staffing agent. All writes remain in the workflow executor."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from time import monotonic

from .candidate_planner import candidate_evidence
from .llm_client import get_default_model_client


def window(row):
    return tuple(datetime.fromisoformat(row[key]) for key in ("start_at", "end_at"))


def clipped(row, start, end):
    return dict(row, start_at=start.isoformat(), end_at=end.isoformat())


def remaining_gaps(state, event, engine):
    start, end = window(event["gap"])
    result = []
    for gap in engine.detect_gaps(state):
        left, right = window(gap)
        if (gap["store_id"], gap["role"]) == (event["gap"]["store_id"], event["gap"]["role"]) and left < end and start < right:
            result.append(dict(clipped(gap, max(start, left), min(end, right)), missing=1))
    return sorted(result, key=lambda row: row["start_at"])


def event_state(state, event):
    """Apply employee replies only to this event; never change their roster profile."""
    working = deepcopy(state)
    for employee in working["employees"]:
        offered = event.get("reply_windows", {}).get(employee["id"])
        if offered:
            start, end = window(offered)
            employee["availability"] = [clipped(row, max(start, left), min(end, right))
                                        for row in employee["availability"]
                                        for left, right in [window(row)] if left < end and start < right]
    return working


def record_step(event, tool, arguments, result, summary, source="executor"):
    item = dict(time=datetime.now(timezone.utc).isoformat(), tool=tool,
                arguments=deepcopy(arguments), result=deepcopy(result), summary=summary, source=source)
    event.setdefault("agent_trace", []).append(item)
    return item


def event_costs(state, event, engine):
    scope = {key: event["gap"][key] for key in ("store_id", "start_at", "end_at")}
    metrics = engine.calculate_metrics(dict(state, snapshots=dict(state["snapshots"], scope=scope)))
    summary = {stage: metrics[stage]["cost"] for stage in ("original", "after_leave", "final")}
    summary.update(replacement_increment=metrics["replacement_increment"],
                   change_from_original=metrics["change_from_original"])
    event["cost_summary"] = summary
    return summary


def explain_result(event, model_client=None):
    costs = event.get("cost_summary", {})
    status = event.get("status", "unresolved")
    evidence = dict(status=status, cost_summary=costs,
                    assignments=event.get("confirmed_assignments", []),
                    current_plan=event.get("agent_plan"),
                    invitations=[dict(assignment=row["arguments"], invitation_id=row["result"].get("invitation_id"))
                                 for row in event.get("agent_trace", []) if row.get("tool") == "send_simulated_invitation"],
                    replies=event.get("replies", []),
                    remaining_gaps=event.get("remaining_gaps", []),
                    decisions=event.get("decision_history", []),
                    proposal=event.get("proposal"))
    client = model_client if model_client is not None else get_default_model_client()
    if client is not None:
        try:
            response = client.explain_staffing_result(evidence)
            if (isinstance(response.get("summary"), str) and isinstance(response.get("reasons"), list)
                    and response.get("cost_summary") == costs and response.get("status") == status):
                result = dict(response, source="model")
                record_step(event, "explain_result", evidence, result, response["summary"][:300], "model")
                event["result_explanation"] = result
                return result
        except Exception as error:
            record_step(event, "explanation_fallback", {}, {"error": type(error).__name__},
                        "使用工具执行记录和核算结果生成说明")
    result = dict(summary=(event.get("proposal") or {}).get("message", "排班调整已复核"),
                  reasons=[row.get("summary", "") for row in event.get("agent_trace", [])[-8:]],
                  cost_summary=costs, status=status, source="rules")
    record_step(event, "explain_result", evidence, result, result["summary"], "executor")
    event["result_explanation"] = result
    return result


class SchedulingAgent:
    """Observe -> request tools -> evaluate a plan -> yield for employee/manager input."""

    def __init__(self, engine, model_client=None):
        self.engine = engine
        self.model = model_client

    def plan(self, state, event, trigger):
        began = monotonic()
        trace_offset = len(event.get("agent_trace", []))
        self.state = event_state(state, event)
        self.event = event
        self.options = {}
        self.alternative_evidence = {}
        self.observations = {}
        self.queried = set()
        self.remaining = remaining_gaps(state, event, self.engine)
        costs = event_costs(state, event, self.engine)
        self.observations["cost_summary"] = costs
        event["remaining_gaps"] = self.remaining
        event["agent_goal"] = "在工时和岗位约束内补齐请假产生的缺口，并等待员工逐段确认"
        record_step(event, "detect_gaps", event["gap"], self.remaining,
                    f"重新扫描班表，发现 {len(self.remaining)} 段待补缺口")
        record_step(event, "calculate_costs", event["gap"], costs, "计算请假前、请假后和当前班表的计划工资")
        if not self.remaining:
            return {"kind": "covered"}
        intent = event.get("understood_event") or {}
        impact = self._analyse_impact(intent)
        event["impact_analysis"] = impact
        self.observations["impact_analysis"] = impact
        record_step(event, "analyse_task", {"role": impact["impacted_role"]}, impact, impact["summary"])
        self.target = self.remaining[0]
        event["agent_target"] = deepcopy(self.target)
        candidates = self._candidates(self.target)
        self.baseline = [row["employee_id"] for row in candidates]
        self.facts = candidate_evidence(self.state, self.target, candidates)
        self.facts["impact_analysis"] = self.observations.get("impact_analysis", {})
        event["ranking"] = candidates
        for candidate in candidates:
            self._add_option("whole:" + candidate["employee_id"], "local", [candidate["assignment"]])
        self.observations["candidate_evidence"] = self.facts
        record_step(event, "get_employee_profiles", {"employee_ids": self.baseline}, self.facts,
                    f"读取 {len(candidates)} 位合规候选人的成本、工时、休息和岗位经历")
        if state.get("agent_simulate_failure"):
            self.model = None
            record_step(event, "model_fallback", {}, {"error": "SimulatedTimeout"}, "演示模型故障，继续执行默认工具流程")
        elif state.get("agent_mode") == "rules":
            self.model = None
        elif self.model is None:
            self.model = get_default_model_client()
        model_used = False
        selected = None
        model_summary = "按可执行方案处理缺口"
        # Every iteration either executes a new read tool, selects a validated plan,
        # or disables an invalid model response. No external messages are sent here.
        for _ in range(6):
            allowed = self._allowed()
            action = None
            if self.model is not None and hasattr(self.model, "choose_staffing_action"):
                try:
                    observation = dict(goal=event["agent_goal"], trigger=trigger,
                                       gap=self.target, observations=self.observations,
                                       options=list(self.options.values()),
                                       replies=event.get("replies", [])[-5:],
                                       allowed_actions=allowed)
                    action = self.model.choose_staffing_action(observation, allowed)
                    if not isinstance(action, dict) or action.get("tool") not in allowed:
                        raise ValueError("不允许的工具")
                    args = action.get("arguments", {})
                    if not isinstance(args, dict):
                        raise ValueError("工具参数必须是对象")
                    if action["tool"] == "select_plan" and args.get("plan_id") not in self.options:
                        raise ValueError("方案编号不存在")
                    if action["tool"] != "select_plan" and args:
                        raise ValueError("查询工具无需参数")
                    model_summary = str(action.get("summary", "模型选择下一步工具"))[:300]
                    record_step(event, "model_decision", {}, action, model_summary, "model")
                except Exception as error:
                    record_step(event, "model_fallback", {}, {"error": type(error).__name__},
                                "模型调用或工具参数无效，执行默认规划流程")
                    self.model = None
            if action is None or self.model is None:
                action = self._default_action()
                model_summary = "根据合规工具结果，优先覆盖缺口并比较费用"
            tool = action["tool"]
            if tool == "select_plan":
                selected = self.options[action["arguments"]["plan_id"]]
                model_used = self.model is not None and hasattr(self.model, "choose_staffing_action")
                break
            if tool == "find_split_plan":
                self._split_plan()
            elif tool == "find_transfer_candidates":
                self._transfers()
            else:
                break
        if selected is None and self.options:
            selected = min(self.options.values(), key=lambda row: (row["kind"] != "local", -row["covered_hours"], row["cost_cents"]))
        if selected:
            # Revalidate the exact proposal before yielding an executable action.
            checked = self._evaluate(selected["assignments"])
            record_step(event, "evaluate_plan", {"plan_id": selected["id"]}, checked,
                        "复核方案岗位资格、空闲时段、周工时和班次冲突")
            if not checked["valid"]:
                selected = None
        source = "model" if model_used else "rules"
        duration_ms = round((monotonic() - began) * 1000)
        run = dict(trigger=trigger, state_version=state["version"], source=source,
                   summary=model_summary, elapsed_ms=duration_ms, options=list(self.options.values()),
                   selected_plan=deepcopy(selected), remaining_gaps=deepcopy(self.remaining),
                   candidate_evidence=self.facts,
                   alternative_evidence=self.alternative_evidence,
                   model_tool_calls=sum(step["source"] == "model" for step in event["agent_trace"][trace_offset:]))
        event.setdefault("agent_runs", []).append(run)
        if selected:
            ordered = [row["employee_id"] for row in selected["assignments"]]
            event.setdefault("decision_history", []).append(dict(
                source=source, time=datetime.now(timezone.utc).isoformat(), trigger=trigger,
                state_version=state["version"], reason=model_summary,
                candidate_ids=ordered, baseline_ids=self.baseline,
                evidence=self.facts, plan_type=selected["kind"]))
            event["agent_plan"] = selected
            return {"kind": selected["kind"], "plan": selected}
        proposal = dict(type="operational_contingency", gap=deepcopy(self.target),
                        unresolved_gaps=deepcopy(self.remaining),
                        message="本店整班、分段补班和跨店候选均无法覆盖当前缺口",
                        options=[dict(id="delay_service", title="延迟受影响业务或缩小服务范围",
                                      detail="在缺口时段暂停依赖缺失岗位的业务，等待合规人员到岗"),
                                 dict(id="qualified_manager", title="寻找具备资格的管理人员支援",
                                      detail="将支援人员录入员工档案并通过相同工时与岗位校验后再入班")],
                        approved=False)
        if self.model is not None and hasattr(self.model, "generate_contingency"):
            try:
                response = self.model.generate_contingency(dict(
                    current_proposal=proposal, tool_trace=event.get("agent_trace", [])[-12:],
                    cost_summary=costs, failed_attempts=event.get("tried", []),
                    allowed_option_ids=[row["id"] for row in proposal["options"]]))
                options = response.get("options")
                allowed_ids = {row["id"] for row in proposal["options"]}
                if (not isinstance(options, list) or not options
                        or {row.get("id") for row in options if isinstance(row, dict)} != allowed_ids
                        or any(not all(isinstance(row.get(key), str) for key in ("title", "detail"))
                               for row in options)):
                    raise ValueError("应急方案选项无效")
                proposal["message"] = str(response.get("summary", proposal["message"]))[:500]
                proposal["options"] = [{"id": row["id"], "title": row["title"][:100],
                                         "detail": row["detail"][:400]} for row in options]
                proposal["source"] = "model"
                record_step(event, "model_emergency_proposal", {}, response,
                            proposal["message"], "model")
            except Exception as error:
                proposal["source"] = "rules"
                record_step(event, "emergency_fallback", {}, {"error": type(error).__name__},
                            "模型应急方案不可用，使用已校验的运营预案模板")
        else:
            proposal["source"] = "rules"
        event["proposal"] = proposal
        record_step(event, "build_contingency", {}, proposal, "生成具体运营预案，缺口继续保留")
        explain_result(event, self.model)
        return {"kind": "contingency"}

    def _allowed(self):
        allowed = {}
        if self.options:
            allowed["select_plan"] = "选择已评估方案，参数为 plan_id；借调方案需要店长审批"
        if "split" not in self.queried:
            allowed["find_split_plan"] = "查询多人接力补班方案，无参数"
        if "transfer" not in self.queried:
            allowed["find_transfer_candidates"] = "查询跨店候选并检查原班表冲突及通勤，无参数"
        if not self.options and len(self.queried) == 2:
            allowed["build_contingency"] = "生成未覆盖时段的运营预案，无参数"
        return allowed

    def _analyse_impact(self, intent):
        role = self.event["gap"]["role"]
        requirements = self.state["rules"]["role_requirements"].get(role, {})
        return dict(impacted_role=role, required_skills=requirements.get("skills", []),
                    required_certifications=requirements.get("certifications", []),
                    model_summary=intent.get("summary"), matching_gaps=deepcopy(self.remaining),
                    summary=f"{role} 岗位有 {len(self.remaining)} 段待补时段，资格要求来自排班规则")

    def _default_action(self):
        if self.options:
            best = min(self.options.values(), key=lambda row: (row["kind"] != "local", -row["covered_hours"], row["cost_cents"]))
            return dict(tool="select_plan", arguments={"plan_id": best["id"]})
        if "split" not in self.queried:
            return dict(tool="find_split_plan")
        if "transfer" not in self.queried:
            return dict(tool="find_transfer_candidates")
        return dict(tool="build_contingency")

    def _candidates(self, gap, state=None):
        found = self.engine.find_candidates(state or self.state, gap)
        rows = [row for row in found["candidates"] if row["employee_id"] not in self.event.get("tried", [])]
        if state is None:
            self.event["excluded"] = found["excluded"]
            record_step(self.event, "find_eligible_candidates", gap,
                        {"candidate_ids": [row["employee_id"] for row in rows], "excluded_count": len(found["excluded"])},
                        f"规则校验后有 {len(rows)} 位候选")
        return rows

    def _evaluate(self, assignments):
        working = deepcopy(self.state)
        violations = []
        cost = 0
        for index, assignment in enumerate(assignments):
            check = self.engine.validate_assignment(working, assignment)
            violations.extend(check["violations"])
            if not check["valid"]:
                break
            working["shifts"].append(dict(assignment, id=f"agent-preview-{index}", status="confirmed"))
            employee = next(row for row in working["employees"] if row["id"] == assignment["employee_id"])
            start, end = window(assignment)
            cost += round(employee["hourly_rate"] * (end - start).total_seconds() / 3600)
        return dict(valid=not violations, violations=violations, cost_cents=cost)

    def _add_option(self, identifier, kind, assignments):
        evaluation = self._evaluate(assignments)
        if evaluation["valid"]:
            duration = sum((window(row)[1] - window(row)[0]).total_seconds() / 3600 for row in assignments)
            self.options[identifier] = dict(id=identifier, kind=kind, assignments=deepcopy(assignments),
                                            cost_cents=evaluation["cost_cents"], covered_hours=duration,
                                            requires_approval=kind == "transfer")

    def _split_plan(self):
        self.queried.add("split")
        start, end = window(self.target)
        points = {start, end}
        point = start + timedelta(minutes=30)
        while point < end:
            points.add(point)
            point += timedelta(minutes=30)
        for employee in self.state["employees"]:
            if employee["store_id"] == self.target["store_id"]:
                for row in employee["availability"]:
                    points.update(value for value in window(row) if start < value < end)
        for row in self.state["shifts"] + self.state["leaves"] + self.state["worked_time"]:
            points.update(value for value in window(row) if start < value < end)
        points = sorted(points)
        working = deepcopy(self.state)
        assignments = []
        candidate_rows = []
        for left, right in zip(points, points[1:]):
            gap = clipped(self.target, left, right)
            rows = self._candidates(gap, working)
            if not rows:
                continue
            assignment = rows[0]["assignment"]
            working["shifts"].append(dict(assignment, id=f"agent-split-{len(assignments)}-{left.isoformat()}", status="confirmed"))
            if assignments and assignments[-1]["employee_id"] == assignment["employee_id"] and assignments[-1]["end_at"] == assignment["start_at"]:
                assignments[-1]["end_at"] = assignment["end_at"]
            else:
                assignments.append(dict(assignment))
                candidate_rows.append(rows[0])
        if assignments:
            self._add_option("split", "local", assignments)
        if "split" in self.options:
            rates = {row["id"]: row["hourly_rate"] for row in self.state["employees"]}
            evidence = []
            for assignment, candidate in zip(assignments, candidate_rows):
                employee_id = assignment["employee_id"]
                left, right = window(assignment)
                cost = round(rates[employee_id] * (right - left).total_seconds() / 3600)
                facts = candidate_evidence(self.state, assignment, [dict(candidate, cost=cost)])
                evidence.append(dict(facts["candidates"][0], assignment=assignment,
                                     peak_required_staff=facts["gap"]["peak_required_staff"]))
            self.alternative_evidence["split"] = evidence
        self.observations["split"] = self.options.get("split", {"assignments": []})
        record_step(self.event, "find_split_plan", self.target, self.observations["split"],
                    f"按可用时间和半小时边界试排，得到 {len(assignments)} 段可确认班次")

    def _transfers(self):
        self.queried.add("transfer")
        rows = self._candidates(dict(self.target, allow_cross_store=True))
        external = [row for row in rows if row.get("requires_transfer")]
        facts = candidate_evidence(self.state, self.target, external)
        for row, candidate in zip(external, facts["candidates"]):
            plan_id = "transfer:" + row["employee_id"]
            self._add_option(plan_id, "transfer", [row["assignment"]])
            if plan_id in self.options:
                self.alternative_evidence[plan_id] = [
                    dict(candidate, assignment=row["assignment"],
                         peak_required_staff=facts["gap"]["peak_required_staff"])
                ]
        self.observations["transfers"] = [row["employee_id"] for row in external]
        record_step(self.event, "find_transfer_candidates", self.target, self.observations["transfers"],
                    f"找到 {len(external)} 位可借调员工，借调需审批及员工确认")
