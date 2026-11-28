"""Local demo entry points shared by the dashboard and integration tests."""

from collections import defaultdict
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import json
from pathlib import Path
from threading import RLock

from engine import api as engine
from engine.database import load_demo_state
from engine.roster_history import historical_shifts, restore_workspace_week
from workflow.api import transition
from workflow.contracts import INVALID_INPUT, OK, VERSION_CONFLICT, result


DEMO_SCENARIOS = {
    "normal": "正常补班",
    "refusal": "拒绝后顺延",
    "overtime": "主动顶班超限",
    "transfer": "无人可用与借调",
    "split": "两人分段补班",
    "partial_reply": "员工只能补部分时段",
    "extreme": "极端缺人运营预案",
    "conflict": "协商期间追加请假",
    "model_failure": "模型故障回退",
}


def _scope_rows(rows, scope):
    start, end = (datetime.fromisoformat(scope[key]) for key in ("start_at", "end_at"))
    return [row for row in rows if row["store_id"] == scope["store_id"]
            and datetime.fromisoformat(row["start_at"]) < end
            and start < datetime.fromisoformat(row["end_at"])]


def _seed(scenario, agent_mode=None):
    agent_demo = agent_mode is not None or scenario in ("split", "partial_reply", "extreme", "conflict", "model_failure")
    fixture = Path(__file__).parent / "engine" / "data" / "agent_demo.sqlite3"
    state = load_demo_state(fixture) if agent_demo else load_demo_state()
    if agent_demo:
        state["agent_mode"] = agent_mode or "rules"
        state["rules"]["transfer_minutes"] = 30
        state["rules"]["invitation_timeout_minutes"] = 15
        state["agent_simulate_failure"] = scenario == "model_failure"
    state["leaves"] = []
    state["scenario"] = scenario
    state["snapshots"]["after_leave"] = deepcopy(state["snapshots"]["original"])
    if scenario in ("transfer", "split", "extreme"):
        scope = state["snapshots"]["scope"]
        assigned = {row["employee_id"] for row in _scope_rows(state["shifts"], scope)}
        boundary = datetime.fromisoformat(scope["end_at"])
        for employee in state["employees"]:
            if ((employee["store_id"] == scope["store_id"] or scenario == "extreme") and employee["id"] not in assigned
                    and "senior_barista" in employee["certifications"]):
                employee["availability"] = [
                    dict(window, start_at=max(datetime.fromisoformat(window["start_at"]), boundary).isoformat())
                    for window in employee["availability"]
                    if datetime.fromisoformat(window["end_at"]) > boundary
                ]
        if scenario == "split":
            midpoint = datetime.fromisoformat(scope["start_at"]).replace(hour=9, minute=0).isoformat()
            for employee in state["employees"]:
                if employee["id"] == "E2":
                    employee["availability"] = [dict(start_at=scope["start_at"], end_at=midpoint)]
                elif employee["id"] == "E21":
                    employee["availability"] = [dict(start_at=midpoint, end_at=scope["end_at"])]
    return state


def _event_view(event, employees, leaves):
    row = dict(event, **event["gap"])
    row["reason"] = leaves.get(event.get("source_leave_id"), {}).get("reason", "")
    order = []
    for invitation in event.get("replies", []):
        eid = invitation["employee_id"]
        if invitation["answer"] == "no":
            order.append(dict(employee_id=eid, hourly_rate=employees[eid]["hourly_rate"],
                              cost=round(employees[eid]["hourly_rate"] * _hours(row)),
                              reasons=[invitation["reason"] or "已拒绝"]))
    for candidate in event.get("ranking", []):
        eid = candidate["employee_id"]
        order.append(dict(employee_id=eid, hourly_rate=employees[eid]["hourly_rate"],
                          cost=candidate["cost"], reasons=[],
                          plan_reason=candidate.get("plan_reason", "")))
    row["invitation_order"] = [dict(candidate, rank=index) for index, candidate in enumerate(order, 1)]
    row["exclusions"] = [
        dict(employee=item["employee_id"],
             reasons=item.get("reasons") or [reason["message"] for reason in item.get("violations", [])])
        for item in event.get("excluded", [])
        if not any(reason["code"] == "OTHER_STORE" for reason in item.get("violations", []))
    ]
    return row


def _hours(row):
    start, end = (datetime.fromisoformat(row[key]) for key in ("start_at", "end_at"))
    return (end - start).total_seconds() / 3600


def _daily_payroll(state, store_id, historical):
    by_day = defaultdict(list)
    for window in state["rules"]["coverage_requirements"]:
        if window["store_id"] == store_id:
            by_day[window["start_at"][:10]].append(window)
    result = {}
    for day, windows in sorted(by_day.items()):
        ordered = sorted(windows, key=lambda row: row["start_at"])
        scope = dict(store_id=store_id, start_at=ordered[0]["start_at"],
                     end_at=max(row["end_at"] for row in ordered))
        snapshot = dict(state, snapshots=dict(state["snapshots"], scope=scope))
        result[day] = dict(scope=dict(scope, periods=[
            {key: row[key] for key in ("start_at", "end_at")} for row in ordered
        ]), metrics=engine.calculate_metrics(snapshot))
    completed_by_day = defaultdict(list)
    for row in historical:
        completed_by_day[row["start_at"][:10]].append(dict(row, status="confirmed"))
    for day in state.get("historical_roster_dates", []):
        rows = completed_by_day[day]
        # Historical totals are based on completed work, separate from plan and leaves.
        snapshot = dict(original=rows, after_leave=rows)
        metrics = engine.calculate_metrics(dict(state, shifts=rows, leaves=[], snapshots=snapshot))
        result[day] = dict(historical=True, metrics=metrics)
    return dict(sorted(result.items()))


def _projection(state, history):
    scope = state["snapshots"]["scope"]
    employees = {row["id"]: row for row in state["employees"]}
    leaves = {row["id"]: row for row in state["leaves"]}
    schedule = [row for row in state["shifts"] if row["store_id"] == scope["store_id"]]
    events = [_event_view(row, employees, leaves) for row in state["events"]]
    for event in events:
        if event["status"] == "pending_transfer":
            ranked = engine.find_candidates(state, dict(event.get("agent_target", event["gap"]), allow_cross_store=True))
            event["transfer_candidates"] = [row["employee_id"] for row in ranked["candidates"]
                                            if row["requires_transfer"]]
    completed = historical_shifts(state, scope["store_id"])
    daily = _daily_payroll(state, scope["store_id"], completed)
    return dict(
        schedule_dates=list(daily), payroll_by_date=daily,
        demo_date=scope["start_at"][:10], demo_leave_scope=scope, scenario=state["scenario"],
        coverage_demo=state.get("agent_mode") is not None,
        manager_store_id=scope["store_id"], payroll_scope=scope,
        employees=state["employees"], stores=state["stores"], schedule=schedule,
        historical_schedule=completed,
        transfer_minutes=state["rules"].get("transfer_minutes", 0),
        gaps=[row for row in engine.detect_gaps(state) if row["store_id"] == scope["store_id"]],
        events=events, invitations=state["invitations"], approvals=state["approvals"],
        metrics=state.get("metrics") or engine.calculate_metrics(state),
        change_orders=state.get("change_orders", []), logs=state["logs"], history=history,
    )


def _preview_state(state):
    fields = ("employees", "stores", "shifts", "worked_time", "leaves", "rules", "snapshots",
              "version", "as_of", "events", "invitations")
    return deepcopy(dict({key: state[key] for key in fields},
                         historical_schedule=historical_shifts(state),
                         employee_checkins=state.get("employee_checkins", {})))


class LocalDemoClient:
    """In-process business state for one demo session."""

    def __init__(self, *, agent_mode=None):
        if agent_mode not in (None, "auto", "rules"):
            raise ValueError("agent_mode 必须为 auto 或 rules")
        self._lock = RLock()
        self._agent_mode = agent_mode
        self._state = _seed("normal", agent_mode)
        self._history = []
        self._requests = {}
        self._action_results = {}

    def get_dashboard_state(self):
        with self._lock:
            return result(True, OK, "已加载本地排班。", self._state["version"],
                          _projection(self._state, self._history))

    def get_preview_state(self, *, displayed_version=None):
        with self._lock:
            return _preview_state(self._state)

    def get_revision(self):
        with self._lock:
            return self._state["version"]

    def _run(self, command):
        with self._lock:
            return self._apply(command)

    def _apply(self, command, *, cache_response=True):
        previous = self._state
        payload = command.get("payload")
        if command["type"] == "submit_leave_event":
            payload = {"message": payload} if isinstance(payload, str) else payload
            if isinstance(payload, dict):
                context = dict(payload.get("context") or {})
                context["disable_model"] = True
                context["today"] = previous["as_of"][:10]
                command = dict(command, payload=dict(payload, context=context))
        request_id = command.get("request_id")
        state, response = transition(previous, command, engine)
        cached = self._action_results.get(request_id) if cache_response else None
        if cached and cached[0] == command:
            return deepcopy(cached[1])
        changed = state["version"] != previous["version"]
        if changed:
            view = _projection(state, [])
            event_ids = response.get("event_ids", []) or [response.get("event_id")]
            for log in state["logs"][len(previous["logs"]):]:
                log.setdefault("event_id", event_ids[0] if event_ids else None)
            new_orders = state.get("change_orders", [])[len(previous.get("change_orders", [])):]
            for order in new_orders:
                event = next(row for row in view["events"] if row["id"] == order["event_id"])
                scope = {key: event[key] for key in ("store_id", "start_at", "end_at")}
                scoped_state = dict(state, snapshots=dict(state["snapshots"], scope=scope))
                order.update(
                    original_schedule=_scope_rows(state["snapshots"]["original"], scope),
                    final_schedule=_scope_rows(view["schedule"], scope),
                    metrics=engine.calculate_metrics(scoped_state),
                    rule_version=state["rules"]["version"], ranking=[],
                    ranking_cents=[dict(employee=row["employee_id"], cost=row["cost"],
                                        weekly_hours=row["weekly_hours"]) for row in event.get("ranking", [])],
                    exclusions=event["exclusions"],
                    logs=[row for row in state["logs"] if row.get("event_id") == order["event_id"]],
                )
            self._history.append(dict(version=state["version"], event_ids=event_ids,
                                      description=response["message"], schedule=view["schedule"], gaps=view["gaps"]))
            self._state = state
        response["data"] = deepcopy(_projection(self._state, self._history))
        if cache_response and changed and request_id:
            self._action_results[request_id] = deepcopy((command, response))
        return response

    def submit_leave_event(self, request_id, payload, expected_version=None):
        return self._run(dict(type="submit_leave_event", request_id=request_id, payload=payload,
                              expected_version=expected_version))

    def handle_candidate_reply(self, request_id, invitation_id, employee_id, answer,
                               reason="", expected_version=None, start_at=None, end_at=None):
        command = dict(type="handle_candidate_reply", request_id=request_id, invitation_id=invitation_id,
                       employee_id=employee_id, answer=answer, reason=reason, expected_version=expected_version)
        if start_at is not None or end_at is not None:
            command.update(start_at=start_at, end_at=end_at)
        return self._run(command)

    def update_employee_checkin(self, request_id, employee_id, payload, expected_version=None):
        return self._run(dict(type="employee_checkin", request_id=request_id, employee_id=employee_id,
                              payload=payload, expected_version=expected_version))

    def apply_agent_review(self, request_id, review, event_id=None, gap=None, expected_version=None):
        return self._run(dict(type="agent_review", request_id=request_id, review=review,
                              event_id=event_id, gap=gap, expected_version=expected_version))

    def refresh_agent_rankings(self, model=None):
        from uuid import uuid4
        from workflow.scheduling_agent import rank_candidates

        state = self.get_preview_state()
        event_ids = [row["id"] for row in state["events"]
                     if row["status"] in ("negotiating", "pending_approval")]
        results = []
        for event_id in event_ids:
            state = self.get_preview_state()
            event = next((row for row in state["events"] if row["id"] == event_id), None)
            if event is None or event["status"] not in ("negotiating", "pending_approval"):
                continue
            policy = event.get("agent_review", {}).get("policy", "balanced")
            review = rank_candidates(state, event["gap"], tried=event.get("tried", []), policy=policy, model=model)
            results.append(self.apply_agent_review(uuid4().hex, review, event_id,
                                                   expected_version=state["version"]))
        return results

    def approve_or_assign_transfer(self, request_id, event_id, action, payload=None, expected_version=None):
        return self._run(dict(type="approve_or_assign_transfer", request_id=request_id, event_id=event_id,
                              action=action, payload=payload or {}, expected_version=expected_version))

    def refresh_agent(self, request_id, expected_version=None):
        return self._run(dict(type="refresh", request_id=request_id, expected_version=expected_version))

    def expire_invitations(self, request_id, expected_version=None):
        return self._run(dict(type="tick", request_id=request_id, expected_version=expected_version))

    def reset_demo_scenario(self, request_id, scenario_id="normal", expected_version=None):
        with self._lock:
            version = self._state["version"]
            fingerprint = (scenario_id, expected_version)
            if request_id and request_id in self._requests:
                old, response = self._requests[request_id]
                if old == fingerprint:
                    return deepcopy(response)
                return result(False, "IDEMPOTENCY_CONFLICT", "此请求编号已用于其他操作。", version)
            if scenario_id not in DEMO_SCENARIOS:
                return result(False, INVALID_INPUT, "未知演示场景。", version)
            if expected_version is not None and version != expected_version:
                return result(False, VERSION_CONFLICT, "排班已更新，请重试。", version)
            self._state = _seed(scenario_id, self._agent_mode)
            self._state["version"] = version + 1
            self._history = []
            self._action_results.clear()
            response = self.get_dashboard_state()
            if request_id:
                self._requests[request_id] = (fingerprint, deepcopy(response))
            return response


class SharedScheduleClient(LocalDemoClient):
    """Same staffing commands, backed by one durable team workspace."""

    def __init__(self, store, *, legacy_credentials=None):
        self._lock = RLock()
        self._store = store
        self._legacy_credentials = legacy_credentials
        self._dashboard = None
        self._dashboard_state = None

    def _initialize(self):
        self._store.initialize(lambda: _seed("normal"), restore_workspace_week,
                               legacy_credentials=self._legacy_credentials)

    def get_employee_credential(self, employee_id):
        self._initialize()
        return self._store.employee_credential(employee_id)

    def set_employee_credential(self, employee_id, encoded):
        self._initialize()
        return self._store.set_employee_credential(employee_id, encoded)

    def get_revision(self):
        self._initialize()
        return self._store.revision()

    def get_dashboard_state(self):
        self._initialize()
        with self._lock:
            revision = self._dashboard["version"] if self._dashboard is not None else None
            document = self._store.read_if_changed(revision)
            return self._cached_dashboard(document)

    def get_employee_dashboard_state(self, employee_id, fingerprint):
        self._initialize()
        with self._lock:
            revision = self._dashboard["version"] if self._dashboard is not None else None
            raw, encoded = self._store.read_employee_view(employee_id, revision)
            if not encoded or not compare_digest(fingerprint, sha256(encoded.encode()).digest()):
                return None
            return self._cached_dashboard(json.loads(raw) if raw is not None else None)

    def _cached_dashboard(self, document):
        if document is not None:
            state = document["state"]
            self._dashboard = result(True, OK, "已加载团队排班。", state["version"],
                                     _projection(state, document["history"]))
            self._dashboard_state = state
        return deepcopy(self._dashboard)

    def get_preview_state(self, *, displayed_version=None):
        with self._lock:
            if (displayed_version is not None and self._dashboard is not None
                    and self._dashboard["version"] == displayed_version):
                return _preview_state(self._dashboard_state)
            self._initialize()
            return _preview_state(self._store.read()["state"])

    def _run(self, command):
        if not command.get("request_id") or command.get("expected_version") is None:
            return result(False, INVALID_INPUT, "共享操作需要请求编号和最新排班版本。")
        self._initialize()

        def execute(document):
            self._state, self._history = document["state"], document["history"]
            response = self._apply(command, cache_response=False)
            # The workflow retains the command fingerprint and result metadata.
            # Reconstruct the dashboard from the current revision when replaying a request.
            record = self._state["processed_requests"].get(command["request_id"])
            if record:
                record["result"].pop("data", None)
            response["version"] = self._state["version"]
            if response["code"] == VERSION_CONFLICT:
                response["message"] = "队友已更新排班。页面已刷新，请核对后再提交。"
            return dict(state=self._state, history=self._history), response

        with self._lock:
            return self._store.update(execute)

    def reset_demo_scenario(self, request_id, scenario_id="normal", expected_version=None):
        return result(False, INVALID_INPUT, "共享排班保留团队修改，不能用演示场景覆盖。", self.get_revision())


_client = LocalDemoClient()
get_dashboard_state = _client.get_dashboard_state
submit_leave_event = _client.submit_leave_event
handle_candidate_reply = _client.handle_candidate_reply
approve_or_assign_transfer = _client.approve_or_assign_transfer
reset_demo_scenario = _client.reset_demo_scenario
