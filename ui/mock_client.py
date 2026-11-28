"""Session-local demonstration of the public top_level contract."""
from copy import deepcopy
from datetime import date as calendar_date, datetime, timedelta, timezone

import app as legacy

DATE = "2026-11-29"
WEEK = tuple((calendar_date.fromisoformat(DATE) - timedelta(days=offset)).isoformat()
             for offset in range(6, -1, -1))
TZ = timezone(timedelta(hours=8))
WEEKEND_PERIODS = ((7, 9), (9, 11), (11, 14), (14, 16), (16, 21))
WEEKDAY_PERIODS = ((7, 13), (13, 19))
DEMO_NAMES = ("林小满", "周拿铁", "陈泡泡", "赵不熬", "叶豆豆", "吴奶盖", "郑半糖", "宋小焙")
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


def iso(hour, day=DATE):
    if hour == 24:
        day = (calendar_date.fromisoformat(day) + timedelta(days=1)).isoformat()
        hour = 0
    return f"{day}T{hour:02d}:00:00+08:00"


def interval(item):
    return {"start_at": iso(item["start"], item["date"]), "end_at": iso(item["end"], item["date"])}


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
            dict(id="T1", name="许浓缩", role="senior", certified=True, rate=34,
                 other_hours=28, available=[0, 0])
        )

        self.state["employees"].extend([
            dict(id="E9", name="唐可颂", role="part_time", certified=False, rate=23,
                 other_hours=0, available=[7, 21]),
            dict(id="E10", name="苏布丁", role="part_time", certified=False, rate=24,
                 other_hours=0, available=[7, 21]),
        ])
        employees = {row["id"]: row for row in self.state["employees"]}
        for employee in employees.values():
            if employee["id"] != "T1":
                employee["available"] = [7, 21]
        for index, name in enumerate(DEMO_NAMES, 1):
            employees[f"E{index}"]["name"] = name

        weekday_rosters = (
            (("E2", "E5", "E7"), ("E1", "E6", "E8")),
            (("E3", "E6", "E8"), ("E4", "E5", "E7")),
            (("E4", "E5", "E7"), ("E2", "E6", "E8")),
            (("E2", "E6", "E8"), ("E3", "E5", "E7")),
            (("E3", "E7", "E8"), ("E1", "E5", "E6")),
        )
        weekend_roster = (
            ("E2", "E9", "E10"),
            ("E1", "E5", "E6"),
            ("E3", "E9", "E10"),
            ("E1", "E7", "E8"),
            ("E4", "E9", "E10"),
        )
        rosters = weekday_rosters + (weekend_roster,) * 2
        # Keep the weekly totals, counting the hours shown in the roster only once.
        for shift in self.state["shifts"]:
            employees[shift["employee"]]["other_hours"] += shift["end"] - shift["start"]
        self.state["shifts"].clear()
        scheduled_hours = dict.fromkeys(employees, 0)
        for day, roster in zip(WEEK, rosters):
            for (start, end), employee_ids in zip(self._staffed_periods(day), roster):
                for employee_id in employee_ids:
                    employee = employees[employee_id]
                    scheduled_hours[employee_id] += end - start
                    self.state["shifts"].append(dict(
                        id=f"{day}-{start}-{employee_id}", employee=employee_id, date=day,
                        start=start, end=end, role=employee["role"]
                    ))
        for employee in employees.values():
            employee["other_hours"] = max(0, employee["other_hours"] - scheduled_hours[employee["id"]])
        self.state["original_shifts"] = deepcopy(self.state["shifts"])

    def _staffed_periods(self, day):
        return WEEKEND_PERIODS if calendar_date.fromisoformat(day).weekday() >= 5 else WEEKDAY_PERIODS

    def _on_day(self, day):
        # The CLI's coverage and leave functions read a single operating date.
        return dict(self.state, rules=dict(self.state["rules"], peak_date=day))

    def _schedule(self, shifts):
        return [
            dict(id=s["id"], employee_id=s["employee"], store_id=MANAGER_STORE_ID,
                 role=s["role"], status="scheduled", **interval(s))
            for s in sorted(shifts, key=lambda row: (row["date"], row["start"], row["id"]))
        ]

    def _metrics(self, before, after_leave, current, day):
        def measure(shifts):
            hours = {e["id"]: e["other_hours"] for e in self.state["employees"]}
            day_shifts = []
            day_hours = {}
            for shift in shifts:
                eid = shift["employee"]
                duration = shift["end"] - shift["start"]
                hours[eid] += duration
                if shift["date"] == day:
                    day_shifts.append(shift)
                    day_hours[eid] = day_hours.get(eid, 0) + duration
            return {"cost": 100 * legacy.cost(self.state, day_shifts), "hours_by_employee": hours,
                    "paid_hours_by_employee": day_hours}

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
        day = event["gap"]["date"]
        return dict(event_id=event["id"],
                    original_schedule=self._schedule([row for row in prior if row["date"] == day]),
                    final_schedule=self._schedule([row for row in final if row["date"] == day]),
                    metrics=self._metrics(prior, remaining, final, day), rule_version="demo-1",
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
                 store_id="S02" if e["id"] == "T1" else MANAGER_STORE_ID,
                 hourly_rate=e["rate"] * 100,
                 skills=["coffee"] if e["role"] == "senior" else ["service"],
                 certifications=["senior_barista"] if e["certified"] else [])
            for e in self.state["employees"]
        ]
        remaining = [s for s in shifts if not s["id"].startswith("replacement-")]
        payroll_by_date = {}
        gaps = []
        for day in WEEK:
            periods = self._staffed_periods(day)
            payroll_by_date[day] = dict(
                scope=dict(
                    store_id=MANAGER_STORE_ID,
                    **interval(dict(date=day, start=periods[0][0], end=periods[-1][1])),
                    periods=[interval(dict(date=day, start=start, end=end)) for start, end in periods]
                ),
                metrics=self._metrics(self.state["original_shifts"], remaining, shifts, day)
            )
            day_state = self._on_day(day)
            for start, end in periods:
                day_state["rules"].update(start=start, end=end)
                gaps.extend(legacy.coverage(day_state))
        return dict(
            demo_date=DATE, schedule_dates=WEEK, scenario=self.scenario, employees=employees, events=events,
            weekly_hours_by_employee={eid: {
                (calendar_date.fromisoformat(DATE) - timedelta(days=6)).isoformat(): {
                    "total_hours": legacy.hours(self.state, eid)
                }
            } for eid in (e["id"] for e in self.state["employees"])},
            manager_store_id=MANAGER_STORE_ID, stores=DEMO_STORES,
            payroll_scope=payroll_by_date[DATE]["scope"], payroll_by_date=payroll_by_date,
            schedule=self._schedule(shifts), original_schedule=self._schedule(self.state["original_shifts"]),
            gaps=[dict(store_id=MANAGER_STORE_ID, role=gap["role"], missing=gap["missing"], **interval(gap))
                  for gap in gaps],
            invitations=self.invitations, approvals=self.approvals, logs=self.logs,
            history=self.history, change_orders=self.orders,
            replay_events=events + self.unassigned_leaves,
            metrics=payroll_by_date[DATE]["metrics"],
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
                    if start_at.isoformat() != iso(start, date) or end_at.isoformat() != iso(end, date):
                        raise ValueError("请选择同一天内的整点时段。")
                if date not in WEEK:
                    raise ValueError(f"请选择 {WEEK[0]} 至 {WEEK[-1]} 内的日期。")
                if employee_id == "T1":
                    raise ValueError("请选择本店员工。")
                hours = {hour for shift in self.state["shifts"]
                         if shift["date"] == date and shift["employee"] == employee_id
                         for hour in range(shift["start"], shift["end"])}
                if not 0 <= start < end <= 24 or not hours.issuperset(range(start, end)):
                    raise ValueError("请假时间须全部落在该员工已排的班段内。")
                previous = deepcopy(self.state["shifts"])
                old_count = len(self.state["events"])
                # The CLI filters by availability. Keep the transfer employee out
                # of the local candidate pool until the store approves a transfer.
                legacy.leave(self._on_day(date), employee_id, date, start, end)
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
                    reason=payload.get("reason", ""), **interval({"date": date, "start": start, "end": end})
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
                qualified = dict(transfer, available=[7, 21])
                violations = legacy.reasons(self.state, qualified, event["gap"])
                if violations:
                    return "CONSTRAINT_VIOLATION", "；".join(violations), ()
                self.state["shifts"].append(dict(event["gap"], id=f"replacement-{event_id}",
                                                 employee="T1"))
                event.update(status="已完成", replacement="T1")
                approval.update(status="assigned", action=action, source_store_id="S02", employee_id="T1")
                message = f"{transfer['name']}借调入班"
            else:
                return "INVALID_INPUT", "请根据当前审批状态操作。", ()
            self._record(event_id, message)
            return "OK", message, ()
        return self._mutate(request_id, expected_version,
                            ("approval", event_id, action, payload), act)
