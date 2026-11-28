"""Session-local demonstration of the public top_level contract."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python versions without zoneinfo
    ZoneInfo = None

import app as legacy

DATE = "2026-11-29"
try:
    TZ = ZoneInfo("Asia/Shanghai") if ZoneInfo else timezone(timedelta(hours=8))
except Exception:  # tzdata may be absent on a minimal Python installation
    TZ = timezone(timedelta(hours=8))
MANAGER_STORE_ID = "S01"
DEMO_STORES = [
    {"id": MANAGER_STORE_ID, "name": "枢纽店"},
    {"id": "S02", "name": "商场店"},
]
SCENARIOS = {
    "normal": "正常补班",
    "refusal": "拒绝后顺延",
    "overtime": "主动顶班超限",
    "transfer": "无人可用与借调",
}
STATUSES = {
    "协商中": "negotiating",
    "待店长审批": "pending_approval",
    "待借调落实": "pending_transfer",
    "已完成": "completed",
    "未解决": "unresolved",
}


def iso(hour):
    if hour == 24:
        return "2026-11-30T00:00:00+08:00"
    return f"{DATE}T{hour:02d}:00:00+08:00"


def interval(item):
    return {"start_at": iso(item["start"]), "end_at": iso(item["end"])}


class MockClient:
    def __init__(self):
        self.version = 0
        self.requests = {}
        self._seed("normal")

    def _seed(self, scenario):
        self.state = legacy.seed()
        self.scenario = scenario
        self.invitations = []
        self.approvals = []
        self.history = []
        self.unassigned_leaves = []
        self.orders = []
        self.logs = []
        if scenario == "transfer":
            for employee_id in ("E2", "E3"):
                legacy.employee(self.state, employee_id)["other_hours"] = 39
        self.state["employees"].append(
            dict(id="T1", name="小许", role="senior", certified=True, rate=34,
                 other_hours=28, available=[0, 0])
        )

    def _schedule(self, shifts):
        return [
            dict(id=s["id"], employee_id=s["employee"], store_id=MANAGER_STORE_ID,
                 role=s["role"], status="scheduled", **interval(s))
            for s in sorted(shifts, key=lambda row: (row["start"], row["id"]))
        ]

    def _metrics(self, before, after_leave, current):
        def measure(shifts):
            paid_hours = {}
            for shift in shifts:
                eid = shift["employee"]
                paid_hours[eid] = paid_hours.get(eid, 0) + shift["end"] - shift["start"]
            hours = {e["id"]: e["other_hours"] + paid_hours.get(e["id"], 0)
                     for e in self.state["employees"]}
            return {"cost": 100 * legacy.cost(self.state, shifts), "hours_by_employee": hours,
                    "paid_hours_by_employee": paid_hours}

        original, unfilled, final = map(measure, (before, after_leave, current))
        return dict(original=original, after_leave=unfilled, final=final,
                    replacement_increment=final["cost"] - unfilled["cost"],
                    change_from_original=final["cost"] - original["cost"])

    def _order(self, event):
        prior = event["original_schedule"]
        remaining = event["after_leave_schedule"]
        final = deepcopy(remaining)
        if event.get("replacement"):
            final.append(dict(event["gap"], id="replacement-" + event["id"],
                              employee=event["replacement"]))
        return dict(event_id=event["id"], original_schedule=self._schedule(prior),
                    final_schedule=self._schedule(final),
                    metrics=self._metrics(prior, remaining, final), rule_version="demo-1",
                    ranking=deepcopy(event["ranking_history"]),
                    exclusions=deepcopy(event["excluded"]),
                    logs=[row for row in self.logs if row["event_id"] == event["id"]])

    def _invitation_order(self, event):
        """Explain the pay-based order before applying availability and hours checks."""
        gap = event["gap"]
        duration = gap["end"] - gap["start"]
        pool = [
            employee for employee in self.state["employees"]
            if employee["id"] not in (event["absent"], "T1")
            and employee["role"] == gap["role"]
            and (gap["role"] != "senior" or employee["certified"])
        ]
        pool.sort(key=lambda employee: (
            employee["rate"], event["before_hours"][employee["id"]], employee["id"]
        ))
        exclusions = {row["employee"]: row["reasons"] for row in event["excluded"]}
        replies = {row["employee"]: row for row in event["replies"] if row["answer"] == "no"}
        result = []
        for rank, employee in enumerate(pool, 1):
            eid = employee["id"]
            reasons = [reason for reason in exclusions.get(eid, [])
                       if reason != "本事件已联系，不再重复邀请"]
            if eid in replies:
                reason = replies[eid]["reason"]
                reasons = [f"已拒绝补班（{reason}）" if reason else "已拒绝补班"]
            elif any(reason.startswith("周工时 ") for reason in reasons):
                current = legacy.hours(self.state, eid)
                limit = self.state["rules"]["weekly_limit"]
                reasons = [
                    f"本周已有 {current:g} 小时，加上这班 {duration:g} 小时后是 "
                    f"{current + duration:g} 小时，超过 {limit:g} 小时上限"
                    if reason.startswith("周工时 ") else reason
                    for reason in reasons
                ]
            result.append(dict(
                employee_id=eid, rank=rank, hourly_rate=employee["rate"] * 100,
                cost=employee["rate"] * 100 * duration, reasons=reasons
            ))
        return result

    def _data(self):
        shifts = self.state["shifts"]
        events = [
            dict(id=e["id"], employee_id=e["absent"], status=STATUSES[e["status"]],
                 reason=e["reason"], role=e["gap"]["role"], ranking=e["ranking"],
                 exclusions=e["excluded"], invitation_order=self._invitation_order(e), **interval(e["gap"]))
            for e in self.state["events"]
        ]
        employees = [
            dict(id=e["id"], name=e["name"], employment_type=(
                "part_time" if e["role"] == "part_time" else "full_time"),
                 store_id="S02" if e["id"] == "T1" else MANAGER_STORE_ID, hourly_rate=e["rate"] * 100)
            for e in self.state["employees"]
        ]
        return dict(
            demo_date=DATE, scenario=self.scenario, employees=employees, events=events,
            manager_store_id=MANAGER_STORE_ID, stores=DEMO_STORES,
            payroll_scope=dict(store_id=MANAGER_STORE_ID, **interval({"start": 7, "end": 11})),
            schedule=self._schedule(shifts), original_schedule=self._schedule(self.state["original_shifts"]),
            gaps=[dict(store_id=MANAGER_STORE_ID, role=g["role"], missing=g["missing"], **interval(g))
                  for g in legacy.coverage(self.state)],
            invitations=self.invitations, approvals=self.approvals, logs=self.logs,
            history=self.history, change_orders=self.orders,
            replay_events=events + self.unassigned_leaves,
            metrics=self._metrics(self.state["original_shifts"],
                                  [s for s in shifts if not s["id"].startswith("replacement-")],
                                  shifts),
        )

    def _response(self, code="OK", message="", questions=()):
        return deepcopy(dict(ok=code == "OK", code=code, message=message,
                             questions=list(questions), version=self.version, data=self._data()))

    def _mutate(self, request_id, version, fingerprint, action):
        if request_id in self.requests:
            previous, result = self.requests[request_id]
            if previous != fingerprint:
                return self._response("IDEMPOTENCY_CONFLICT", "本次操作编号已用于其他请求。")
            return deepcopy(result)
        if version is not None and version != self.version:
            return self._response("VERSION_CONFLICT", "班表已更新，请查看最新状态后再操作。")
        log_start = len(self.logs)
        code, message, questions = action()
        if code == "OK":
            self.version += 1
            self._sync_invitations()
            changed_events = list(dict.fromkeys(row["event_id"] for row in self.logs[log_start:]))
            self.history.append(dict(version=self.version, description=message,
                                     event_ids=changed_events,
                                     schedule=self._schedule(self.state["shifts"]),
                                     gaps=self._data()["gaps"]))
        response = self._response(code, message, questions)
        # Preserve the exact response for an identical retry.
        self.requests[request_id] = (deepcopy(fingerprint), deepcopy(response))
        return response

    def _event(self, event_id):
        return next((e for e in self.state["events"] if e["id"] == event_id), None)

    def _record(self, event_id, message):
        self.logs.append(dict(event_id=event_id, message=message,
                              time=datetime.now(TZ).isoformat(timespec="seconds")))

    def _sync_invitations(self):
        for event in self.state["events"]:
            event_id = event["id"]
            candidate = event["candidate"] if event["status"] == "协商中" else None
            current = next((i for i in self.invitations
                            if i["event_id"] == event_id and i["status"] == "pending"), None)
            if current and current["employee_id"] != candidate:
                current["status"] = "invalidated"
                self._record(event_id, f"{legacy.employee(self.state, current['employee_id'])['name']}的邀请已失效")
                current = None
            if candidate and current is None:
                self.invitations.append(dict(id=f"INV{self.version}-{event_id}", event_id=event_id,
                                             employee_id=candidate, status="pending",
                                             schedule_version=self.version, expires_at=None,
                                             reply=None, reason=""))
                self._record(event_id, f"邀请{legacy.employee(self.state, candidate)['name']}补班")
            if event["status"] == "待店长审批" and not any(
                approval["event_id"] == event_id for approval in self.approvals
            ):
                self.approvals.append(dict(id=f"AP-{event_id}", event_id=event_id,
                                           status="pending", action="approve",
                                           evidence={"proposal": event["proposal"]}))
                self._record(event_id, "转店长审批，尝试跨店借调")
            if event["status"] == "已完成" and not any(o["event_id"] == event_id for o in self.orders):
                self.orders.append(self._order(event))

    def get_dashboard_state(self):
        return self._response()

    def reset_demo_scenario(self, request_id, scenario_id="normal", expected_version=None):
        def act():
            if scenario_id not in SCENARIOS:
                return "NOT_FOUND", "找不到演示场景。", ()
            self._seed(scenario_id)
            return "OK", f"已加载「{SCENARIOS[scenario_id]}」", ()
        return self._mutate(request_id, expected_version, ("reset", scenario_id), act)

    def submit_leave_event(self, request_id, payload, expected_version=None):
        def act():
            try:
                if "message" in payload:
                    if payload.get("context", {}).get("simulate_unavailable"):
                        return "MODEL_UNAVAILABLE", "请使用手动表单提交请假。", ()
                    try:
                        employee_id, date, start, end = legacy.parse_message(
                            self.state, payload["message"], "2026-11-28")
                    except ValueError:
                        return "NEEDS_INPUT", "请补充请假信息。", (
                            "谁请假？请提供日期和起止时间。",)
                else:
                    employee_id = payload["employee_id"]
                    start_at = datetime.fromisoformat(payload["start_at"])
                    end_at = datetime.fromisoformat(payload["end_at"])
                    date = start_at.date().isoformat()
                    start = start_at.hour
                    end = end_at.hour if end_at.date() == start_at.date() else 24
                    if (start_at.isoformat() != iso(start) or end_at.isoformat() != iso(end)):
                        raise ValueError("请选择演示日期内的整点时段。")
                if employee_id == "T1":
                    raise ValueError("请选择本店员工。")
                previous = deepcopy(self.state["shifts"])
                old_count = len(self.state["events"])
                # The CLI filters by availability. Keep the transfer employee out
                # of the local candidate pool until the store approves a transfer.
                legacy.leave(self.state, employee_id, date, start, end)
            except (KeyError, TypeError, StopIteration, ValueError) as error:
                return "INVALID_INPUT", str(error) or "请检查员工及请假时段。", ()
            for event in self.state["events"][old_count:]:
                event.update(reason=payload.get("reason", ""), original_schedule=previous,
                             after_leave_schedule=deepcopy(self.state["shifts"]),
                             ranking_history=deepcopy(event["ranking"]))
                self._record(event["id"], f"{legacy.employee(self.state, employee_id)['name']}请假")
            if len(self.state["events"]) == old_count:
                event_id = f"LEAVE-{self.version + 1}"
                self.unassigned_leaves.append(dict(
                    id=event_id, employee_id=employee_id, status="no_schedule_impact",
                    reason=payload.get("reason", ""), **interval({"start": start, "end": end})
                ))
                self._record(event_id, f"{legacy.employee(self.state, employee_id)['name']}请假，班表未受影响")
            return "OK", "已登记请假", ()
        return self._mutate(request_id, expected_version, ("leave", payload), act)

    def handle_candidate_reply(self, request_id, invitation_id, employee_id, answer,
                               reason="", expected_version=None):
        def act():
            invitation = next((i for i in self.invitations if i["id"] == invitation_id), None)
            if (not invitation or invitation["status"] != "pending"
                    or invitation["employee_id"] != employee_id):
                return "STALE_INVITATION", "这条邀请已处理或失效。", ()
            if answer not in ("yes", "no"):
                return "INVALID_INPUT", "请选择同意或拒绝。", ()
            event_id = invitation["event_id"]
            event = self._event(event_id)
            legacy.reply(self.state, event_id, employee_id, answer, reason)
            accepted = event["status"] == "已完成"
            status = "accepted" if accepted else "rejected" if answer == "no" else "invalidated"
            invitation.update(reply=answer, reason=reason, status=status)
            if accepted:
                # Another event may have invited the same employee for this time.
                for other in self.state["events"]:
                    candidate = other["candidate"]
                    if other["status"] == "协商中" and legacy.reasons(
                        self.state, legacy.employee(self.state, candidate), other["gap"]
                    ):
                        legacy.offer(self.state, other)
            for row in event["ranking"]:
                if row["employee"] not in {item["employee"] for item in event["ranking_history"]}:
                    event["ranking_history"].append(deepcopy(row))
            name = legacy.employee(self.state, employee_id)["name"]
            if accepted:
                message = f"{name}已确认补班"
            elif answer == "no":
                message = f"{name}已拒绝补班" + (f"（{reason}）" if reason else "")
            else:
                message = f"{name}的补班条件已变化，已重新筛选"
            self._record(event_id, message)
            return "OK", message, ()
        return self._mutate(request_id, expected_version,
                            ("reply", invitation_id, employee_id, answer, reason), act)

    def approve_or_assign_transfer(self, request_id, event_id, action, payload=None,
                                   expected_version=None):
        def act():
            event = self._event(event_id)
            approval = next((a for a in self.approvals if a["event_id"] == event_id), None)
            if not approval or not event:
                return "NOT_FOUND", "找不到待审批的事件。", ()
            if action in ("approve", "reject") and event["status"] == "待店长审批":
                approved = action == "approve"
                event["status"] = "待借调落实" if approved else "未解决"
                approval.update(status="approved" if approved else "rejected", action=action)
                message = "店长已批准，等待人员入班" if approved else "店长已驳回应急提案"
            elif action == "assign_transfer" and event["status"] == "待借调落实":
                if (payload or {}).get("employee_id") != "T1":
                    return "INVALID_INPUT", "请选择可借调的员工。", ()
                transfer = legacy.employee(self.state, "T1")
                qualified = dict(transfer, available=[7, 18])
                violations = legacy.reasons(self.state, qualified, event["gap"])
                if violations:
                    return "CONSTRAINT_VIOLATION", "；".join(violations), ()
                self.state["shifts"].append(dict(event["gap"], id=f"replacement-{event_id}",
                                                 employee="T1"))
                event.update(status="已完成", replacement="T1")
                approval.update(status="assigned", action=action, source_store_id="S02", employee_id="T1")
                message = "小许借调入班"
            else:
                return "INVALID_INPUT", "请根据当前审批状态操作。", ()
            self._record(event_id, message)
            return "OK", message, ()
        return self._mutate(request_id, expected_version,
                            ("approval", event_id, action, payload), act)
