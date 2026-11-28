"""Member B workflow API and state transitions.

The workflow layer owns parsing and business state transitions, but it does
not own persistence. A caller passes an in-memory state and an injected
engine implementation; this module returns a new state and a stable result
envelope.
"""

import copy
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from .contracts import (
    CONSTRAINT_VIOLATION,
    IDEMPOTENCY_CONFLICT,
    INVALID_INPUT,
    NEEDS_INPUT,
    NOT_FOUND,
    OK,
    STALE_INVITATION,
    VERSION_CONFLICT,
    result,
)
from .engine_api import validate_engine_api
from .parser import parse_leave_message
from .candidate_planner import plan_candidates
from .coverage_agent import SchedulingAgent, remaining_gaps, record_step, event_costs, explain_result


def transition(state, command, engine_api):
    """Apply one workflow command and return ``(new_state, response)``."""

    validate_engine_api(engine_api)
    if not isinstance(state, dict):
        return state, result(False, INVALID_INPUT, "state must be a mapping")

    command = command if isinstance(command, dict) else {}
    working = _prepare_state(state)
    command_type = str(
        command.get("type", command.get("command", command.get("action", "")))
    ).strip().lower()
    request_id = command.get("request_id")
    fingerprint = _fingerprint(command)

    previous = _processed_result(working, request_id)
    if previous is not None:
        if previous.get("fingerprint") != fingerprint:
            return copy.deepcopy(state), result(
                False,
                IDEMPOTENCY_CONFLICT,
                "request_id has already been used with different content",
                version=_version(working),
                data=_project(working),
            )
        return copy.deepcopy(state), copy.deepcopy(previous["result"])

    expected_version = command.get("expected_version")
    if expected_version is not None and str(expected_version) != str(_version(working)):
        return copy.deepcopy(state), result(
            False,
            VERSION_CONFLICT,
            "expected_version does not match the current state",
            version=_version(working),
            data=_project(working),
        )

    if command_type in ("submit_leave", "submit_leave_event"):
        code, message, extra, changed = _submit_leave(working, command, engine_api)
    elif command_type in ("candidate_reply", "reply", "handle_candidate_reply"):
        code, message, extra, changed = _candidate_reply(working, command, engine_api)
    elif command_type == "approve_or_assign_transfer":
        nested_action = str(command.get("action", "")).lower().strip()
        if nested_action in ("approve", "reject"):
            code, message, extra, changed = _approval(working, command, nested_action)
        elif nested_action == "assign_transfer":
            code, message, extra, changed = _assign_transfer(working, command, engine_api)
        elif nested_action == "confirm_contingency":
            code, message, extra, changed = _confirm_contingency(working, command)
        else:
            code, message, extra, changed = INVALID_INPUT, "action must be approve, reject or assign_transfer", {}, False
    elif command_type in ("approve", "reject"):
        code, message, extra, changed = _approval(working, command, command_type)
    elif command_type == "assign_transfer":
        code, message, extra, changed = _assign_transfer(working, command, engine_api)
    elif command_type == "refresh":
        code, message, extra, changed = _refresh(working, engine_api)
    elif command_type == "employee_checkin":
        code, message, extra, changed = _employee_checkin(working, command)
    elif command_type == "agent_review":
        code, message, extra, changed = _apply_agent_review(working, command, engine_api)
    elif command_type == "tick":
        code, message, extra, changed = _refresh(working, engine_api, expired_only=True)
    else:
        code, message, extra, changed = INVALID_INPUT, "unsupported workflow command", {}, False

    if changed:
        working["version"] = _version(working) + 1
        _rebind_pending_versions(working)
        _update_metrics(working, engine_api, stage="final")

    response = result(
        code == OK,
        code,
        message,
        version=_version(working),
        data=_project(working),
        questions=extra.pop("questions", []),
        **extra
    )
    if request_id and changed and code not in (VERSION_CONFLICT, IDEMPOTENCY_CONFLICT):
        _record_processed(working, request_id, fingerprint, response)
    return (working if changed else copy.deepcopy(state)), response


def _submit_leave(state, command, engine_api):
    payload = command.get("payload", command)
    context = {}
    if isinstance(payload, dict):
        context.update(payload.get("context", {}))
        message = payload.get("message")
        request_payload = payload if message is None else message
    else:
        request_payload = payload
        message = payload if isinstance(payload, str) else None
    context.setdefault("employees", state.get("employees", []))
    canonical = "coverage_requirements" in state.get("rules", {})
    today = state.get("as_of", datetime.now().isoformat())[:10]
    context.setdefault("today", command.get("today", today))
    if canonical:
        context["allow_minutes"] = True

    if isinstance(request_payload, str) and not context.get("disable_model"):
        try:
            from .llm_client import get_default_model_client
            client = get_default_model_client()
            understand = getattr(client, "understand_leave_event", None) if client else None
            if understand:
                intent = understand(request_payload, context)
                intent["source"] = "model"
                context["model_client"] = lambda _message, _context: intent
                context["model_required"] = True
                context["allow_minutes"] = True
                context["agent_intent"] = intent
        except Exception as error:
            context["model_error"] = type(error).__name__
    parsed = parse_leave_message(request_payload, context)
    if not parsed.get("ok"):
        extra = {
            "fields": parsed.get("fields", {}),
            "missing": parsed.get("missing", []),
            "source_message": parsed.get("source_message", message),
            "questions": parsed.get("questions", []),
        }
        if parsed.get("errors"):
            extra["errors"] = parsed["errors"]
        if context.get("agent_intent"):
            extra["agent_intent"] = context["agent_intent"]
        return parsed.get("code", NEEDS_INPUT), parsed.get("message", "leave input is incomplete"), extra, False

    fields = parsed["fields"]
    _ensure_snapshots(state, engine_api)
    schedule = _get_schedule(state)
    employee_id = fields["employee_id"]
    leave = {
        "id": _next_id(state.get("leaves", []), "LE"),
        "employee_id": employee_id,
        "date": fields["date"],
        "start": fields["start"],
        "end": fields["end"],
        "reason": fields.get("reason", ""),
        "source_message": fields.get("source_message", parsed.get("source_message", "")),
        "status": "accepted",
    }
    if canonical:
        for key in ("date", "start", "end"):
            leave.pop(key)
        if "start_at" in fields:
            leave.update(start_at=fields["start_at"], end_at=fields["end_at"])
        else:
            offset = datetime.fromisoformat(state["as_of"]).tzinfo
            day = datetime.fromisoformat(fields["date"]).replace(tzinfo=offset)
            leave.update(start_at=(day + timedelta(hours=fields["start"])).isoformat(),
                         end_at=(day + timedelta(hours=fields["end"])).isoformat())
    if canonical:
        start, end = _timestamps(leave)
        windows = sorted(_timestamps(shift) for shift in schedule
                         if _employee_id(shift) == employee_id
                         and shift["status"] in ("scheduled", "confirmed", "in_progress"))
        covered_until = start
        for left, right in windows:
            if left > covered_until:
                break
            covered_until = max(covered_until, right)
        if covered_until < end:
            pending = []
            if context.get("availability_change") is True:
                pending = [row["assignment"] for row in state["invitations"]
                           if row.get("employee_id") == employee_id and row.get("status") == "pending"
                           and row.get("assignment") and not _is_expired(row)]
            if not any(left <= start < end <= right for left, right in map(_timestamps, pending)):
                return INVALID_INPUT, "请假时间须全部落在该员工已排的班段内。", {}, False
    state.setdefault("leaves", []).append(leave)

    affected = []
    new_schedule = []
    for shift in schedule:
        if (_employee_id(shift) != employee_id or not _overlap(shift, leave)
                or (canonical and shift["status"] not in ("scheduled", "confirmed", "in_progress"))):
            new_schedule.append(shift)
            continue
        gap = _intersection(shift, leave)
        affected.append((gap, shift))
        new_schedule.extend(_split_shift(shift, leave))
    _set_schedule(state, new_schedule)

    if canonical:
        originals = state["snapshots"]["original"]
        after_leave = originals
        for request in state["leaves"]:
            if request.get("status") in ("withdrawn", "cancelled", "rejected"):
                continue
            after_leave = [piece for row in after_leave
                           for piece in (_split_shift(row, request)
                                         if _employee_id(row) == _employee_id(request) and _overlap(row, request)
                                         else [row])]
        state["snapshots"]["after_leave"] = after_leave
        # Create events only for uncovered roles affected by the new absence.
        detect = getattr(engine_api, "detect_gaps", None)
        if detect:
            uncovered = detect(state)
            affected = [(dict(_intersection(gap, actual), missing=1), row)
                        for gap, row in affected for actual in uncovered
                        if (actual["store_id"], actual["role"]) == (gap["store_id"], gap["role"])
                        and _overlap(gap, actual)]
    elif not affected:
        affected = [({
            "date": fields["date"],
            "start": fields["start"],
            "end": fields["end"],
            "role": fields.get("role", "senior"),
            "missing": 1,
        }, None)]

    created = []
    for gap, source_shift in affected:
        event = {
            "id": _next_id(state.get("events", []), "EV"),
            "employee_id": employee_id,
            "absent": employee_id,
            "gap": copy.deepcopy(gap),
            "status": "pending_solve",
            "tried": [],
            "replies": [],
            "source_leave_id": leave["id"],
            "coverage_planning": canonical and (state.get("agent_mode") in ("rules", "auto")
                                                 or context.get("coverage_planning") is True),
            "affected_shift_id": source_shift.get("id") if source_shift else None,
        }
        if isinstance(context.get("agent_intent"), dict):
            event["understood_event"] = copy.deepcopy(context["agent_intent"])
        state.setdefault("events", []).append(event)
        _refresh_event(state, event, engine_api, reason="new leave")
        created.append(event["id"])

    _refresh_pending_events(state, engine_api, exclude=set(created))
    _update_metrics(state, engine_api, stage="after_leave")
    _log(state, "leave submitted: %s" % leave["id"])
    return OK, "leave event submitted", {"event_ids": created, "fields": fields}, True


def _candidate_reply(state, command, engine_api):
    invitation = next((row for row in state["invitations"] if row["id"] == command.get("invitation_id")), {})
    event_id = invitation.get("event_id")
    event = next((row for row in state["events"] if row["id"] == event_id), {})
    handler = _candidate_reply_agent if event.get("coverage_planning") or event.get("agent_runs") else _candidate_reply_legacy
    return handler(state, command, engine_api)


def _candidate_reply_agent(state, command, engine_api):
    invitation_id = command.get("invitation_id")
    employee_id = command.get("employee_id")
    answer = str(command.get("answer", "")).lower().strip()
    if not invitation_id or not employee_id or answer not in ("yes", "no", "partial"):
        return INVALID_INPUT, "invitation_id, employee_id and answer=yes/no are required", {}, False
    invitation = next((x for x in state["invitations"] if x.get("id") == invitation_id), None)
    if invitation is None:
        return NOT_FOUND, "invitation not found", {}, False
    event = next((x for x in state["events"] if x.get("id") == invitation.get("event_id")), None)
    if event is None:
        return NOT_FOUND, "event not found", {}, False
    if invitation.get("status") != "pending":
        return STALE_INVITATION, "invitation is stale or no longer current", {"event_id": event.get("id")}, False
    if _is_expired(invitation):
        invitation["status"] = "expired"
        event.setdefault("tried", []).append(employee_id)
        event.pop("expires_at", None)
        _refresh_event(state, event, engine_api, reason="invitation expired")
        return STALE_INVITATION, "invitation has expired", {"event_id": event.get("id")}, True
    if (
        invitation.get("schedule_version") != _version(state)
        or invitation.get("employee_id") != employee_id
        or event.get("status") != "negotiating"
        or event.get("candidate") != employee_id
    ):
        return STALE_INVITATION, "invitation is stale or no longer current", {"event_id": event.get("id")}, False

    assignment = copy.deepcopy(invitation.get("assignment", event["gap"]))
    assignment.update(employee_id=employee_id, event_id=event["id"])
    if answer == "partial" or (answer == "yes" and (command.get("start_at") or command.get("end_at"))):
        if "start_at" not in assignment:
            return INVALID_INPUT, "分段回复请使用新版排班工作台。", {}, False
        try:
            left, right = _timestamps(assignment)
            offered = {key: command[key] for key in ("start_at", "end_at")}
            start, end = _timestamps(offered)
            if start.utcoffset() is None or end.utcoffset() is None or not left <= start < end <= right:
                raise ValueError
            assignment.update(start_at=start.isoformat(), end_at=end.isoformat())
            answer = "partial"
        except (KeyError, ValueError, TypeError):
            return INVALID_INPUT, "可补时段必须在本次邀请时段内，且结束晚于开始。", {}, False
    reason = command.get("reason", "")
    if "start_at" in event["gap"]:
        record_step(event, "observe_reply", {"invitation_id": invitation_id, "employee_id": employee_id},
                    {"answer": answer, "reason": reason, "assignment": assignment}, "收到员工回复，更新本事件约束")
    event.setdefault("replies", []).append({
        "invitation_id": invitation_id,
        "employee_id": employee_id,
        "answer": answer,
        "reason": reason,
    })
    if answer == "no":
        invitation.update({"status": "rejected", "reply": "no", "reason": reason})
        event.setdefault("tried", []).append(employee_id)
        _refresh_event(state, event, engine_api, reason="candidate rejected")
        _log(state, "candidate rejected invitation %s" % invitation_id)
        return OK, "candidate rejection recorded and next candidate selected", {"event_id": event["id"]}, True

    validation = engine_api.validate_assignment(copy.deepcopy(state), assignment)
    if "start_at" in event["gap"]:
        gaps = remaining_gaps(state, event, engine_api)
        if not any(_timestamps(gap)[0] <= _timestamps(assignment)[0]
                   and _timestamps(assignment)[1] <= _timestamps(gap)[1] for gap in gaps):
            validation = {"valid": False, "violations": [{"message": "岗位缺口已改变，需要重新规划。"}]}
        record_step(event, "validate_assignment", assignment, validation, "确认前使用最新班表校验")
    if not _valid_validation(validation):
        violations = _violations(validation)
        invitation.update({"status": "rejected", "reply": "yes", "reason": "; ".join(violations)})
        event.setdefault("tried", []).append(employee_id)
        _refresh_event(state, event, engine_api, reason="acceptance revalidation failed")
        return CONSTRAINT_VIOLATION, "candidate acceptance failed hard-constraint validation", {
            "event_id": event["id"],
            "violations": violations,
        }, True

    invitation.update({"status": "accepted", "reply": answer, "reason": reason})
    if answer == "partial":
        event.setdefault("reply_windows", {})[employee_id] = {
            key: assignment[key] for key in ("start_at", "end_at")}
    shift_id = "replacement-" + event["id"]
    if "start_at" in event["gap"]:
        shift_id += "-" + invitation_id
    shift = _make_shift(assignment, employee_id, shift_id, state)
    _append_shift(state, shift)
    if "start_at" in event["gap"]:
        return _finish_agent_assignment(state, event, shift, engine_api)
    event.update({
        "status": "completed",
        "replacement": employee_id,
        "replacement_cost": _shift_cost(state, shift),
        "completed_at": _now(),
    })
    state.setdefault("change_orders", []).append({
        "id": _next_id(state["change_orders"], "CO"),
        "event_id": event["id"],
        "before": {"employee_id": event.get("absent"), "gap": copy.deepcopy(event["gap"])},
        "after": {"employee_id": employee_id, "shift_id": shift["id"]},
        "reason": "candidate accepted",
    })
    _refresh_pending_events(state, engine_api, exclude={event["id"]})
    _update_metrics(state, engine_api, stage="final")
    _log(state, "candidate accepted invitation %s" % invitation_id)
    return OK, "candidate accepted and schedule updated", {"event_id": event["id"]}, True


def _candidate_reply_legacy(state, command, engine_api):
    invitation_id = command.get("invitation_id")
    employee_id = command.get("employee_id")
    answer = str(command.get("answer", "")).lower().strip()
    if answer == "partial":
        answer = "yes"
    if not invitation_id or not employee_id or answer not in ("yes", "no"):
        return INVALID_INPUT, "invitation_id, employee_id and answer=yes/no are required", {}, False
    invitation = next((x for x in state["invitations"] if x.get("id") == invitation_id), None)
    if invitation is None:
        return NOT_FOUND, "invitation not found", {}, False
    event = next((x for x in state["events"] if x.get("id") == invitation.get("event_id")), None)
    if event is None:
        return NOT_FOUND, "event not found", {}, False
    if invitation.get("status") != "pending":
        return STALE_INVITATION, "invitation is stale or no longer current", {"event_id": event.get("id")}, False
    if _is_expired(invitation):
        invitation["status"] = "expired"
        return STALE_INVITATION, "invitation has expired", {"event_id": event.get("id")}, True
    if (
        invitation.get("schedule_version") != _version(state)
        or invitation.get("employee_id") != employee_id
        or event.get("status") != "negotiating"
        or event.get("candidate") != employee_id
    ):
        return STALE_INVITATION, "invitation is stale or no longer current", {"event_id": event.get("id")}, False

    accepted_gap = copy.deepcopy(event["gap"])
    if answer == "yes" and (command.get("start_at") or command.get("end_at")):
        accepted_gap.update(start_at=command.get("start_at"), end_at=command.get("end_at"))
        try:
            left, right = _timestamps(event["gap"])
            start, end = _timestamps(accepted_gap)
            if not left <= start < end <= right:
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            return INVALID_INPUT, "补班时间须在邀请时段内。", {}, False
    reason = command.get("reason", "")
    event.setdefault("replies", []).append({
        "invitation_id": invitation_id,
        "employee_id": employee_id,
        "answer": answer,
        "reason": reason,
    })
    if answer == "no":
        invitation.update({"status": "rejected", "reply": "no", "reason": reason})
        event.setdefault("tried", []).append(employee_id)
        _refresh_event(state, event, engine_api, reason="candidate rejected")
        _log(state, "candidate rejected invitation %s" % invitation_id)
        return OK, "candidate rejection recorded and next candidate selected", {"event_id": event["id"]}, True

    assignment = copy.deepcopy(accepted_gap)
    assignment.update({"employee_id": employee_id, "event_id": event["id"]})
    validation = engine_api.validate_assignment(copy.deepcopy(state), assignment)
    if not _valid_validation(validation):
        violations = _violations(validation)
        invitation.update({"status": "rejected", "reply": "yes", "reason": "; ".join(violations)})
        event.setdefault("tried", []).append(employee_id)
        _refresh_event(state, event, engine_api, reason="acceptance revalidation failed")
        return CONSTRAINT_VIOLATION, "candidate acceptance failed hard-constraint validation", {
            "event_id": event["id"],
            "violations": violations,
        }, True

    invitation.update({"status": "accepted", "reply": "yes", "reason": reason})
    original_gap = copy.deepcopy(event["gap"])
    shift = _make_shift(accepted_gap, employee_id, "replacement-" + event["id"], state)
    _append_shift(state, shift)
    event.update({
        "status": "completed",
        "replacement": employee_id,
        "replacement_cost": _shift_cost(state, shift),
        "completed_at": _now(),
    })
    if accepted_gap != original_gap:
        event["requested_gap"] = original_gap
        event["gap"] = accepted_gap
        boundaries = [(original_gap["start_at"], accepted_gap["start_at"]),
                      (accepted_gap["end_at"], original_gap["end_at"])]
        for start, end in boundaries:
            if datetime.fromisoformat(start) >= datetime.fromisoformat(end):
                continue
            remaining = dict(id=_next_id(state["events"], "EV"), employee_id=event.get("employee_id"),
                             absent=event.get("absent"), source_leave_id=event.get("source_leave_id"),
                             gap=dict(original_gap, start_at=start, end_at=end), status="pending_solve",
                             tried=[], replies=[], parent_event_id=event["id"])
            state["events"].append(remaining)
            _refresh_event(state, remaining, engine_api, reason="partial cover")
    state.setdefault("change_orders", []).append({
        "id": _next_id(state["change_orders"], "CO"),
        "event_id": event["id"],
        "before": {"employee_id": event.get("absent"), "gap": copy.deepcopy(event["gap"])},
        "after": {"employee_id": employee_id, "shift_id": shift["id"]},
        "reason": "candidate accepted",
    })
    _refresh_pending_events(state, engine_api, exclude={event["id"]})
    _update_metrics(state, engine_api, stage="final")
    _log(state, "candidate accepted invitation %s" % invitation_id)
    return OK, "candidate accepted and schedule updated", {"event_id": event["id"]}, True


def _approval(state, command, command_type):
    event_id = command.get("event_id")
    event = next((x for x in state["events"] if x.get("id") == event_id), None)
    if event is None:
        return NOT_FOUND, "event not found", {}, False
    if event.get("status") != "pending_approval":
        return CONSTRAINT_VIOLATION, "event is not waiting for store-manager approval", {"event_id": event_id}, False
    action = "approve" if command_type == "approve" else "reject"
    approval = {
        "id": _next_id(state.get("approvals", []), "AP"),
        "event_id": event_id,
        "action": action,
        "status": "approved" if action == "approve" else "rejected",
        "approver_id": command.get("approver_id"),
        "evidence": copy.deepcopy(command.get("payload", {})),
        "time": _now(),
    }
    state.setdefault("approvals", []).append(approval)
    if action == "approve":
        event["status"] = "pending_transfer"
        message = "emergency transfer proposal approved; waiting for confirmed assignment"
    else:
        event["status"] = "unresolved"
        message = "emergency transfer proposal rejected; gap remains unresolved"
    if "start_at" in event["gap"]:
        record_step(event, "record_manager_decision", {"action": action}, {"status": event["status"]},
                    "店长批准借调，等待员工确认" if action == "approve" else "店长驳回借调，缺口保留")
    _log(state, "%s %s" % (action, event_id))
    return OK, message, {"event_id": event_id, "approval_id": approval["id"]}, True


def _confirm_contingency(state, command):
    event = next((row for row in state["events"] if row["id"] == command.get("event_id")), None)
    if event is None:
        return NOT_FOUND, "找不到事件。", {}, False
    proposal = event.get("proposal", {})
    option_id = command.get("payload", {}).get("option_id")
    if (event["status"] != "unresolved" or proposal.get("type") != "operational_contingency"
            or option_id not in {row["id"] for row in proposal["options"]}):
        return INVALID_INPUT, "请选择当前事件中的有效运营预案。", {}, False
    proposal.update(approved=True, selected_option=option_id, confirmed_at=_now())
    record_step(event, "confirm_contingency", {"option_id": option_id}, {"status": "unresolved"},
                "店长确认运营预案，未补齐岗位继续显示缺口")
    _log(state, "运营预案已确认，岗位缺口仍待解决：%s" % event["id"])
    return OK, "已记录店长决定，岗位缺口继续保留。", {"event_id": event["id"]}, True


def _finish_agent_assignment(state, event, shift, engine_api):
    event.setdefault("confirmed_assignments", []).append(copy.deepcopy(shift))
    event["replacement"] = shift["employee_id"]
    event["replacement_cost"] = sum(_shift_cost(state, row) for row in event["confirmed_assignments"])
    record_step(event, "commit_assignment", shift, {"shift_id": shift["id"]}, "员工已确认，合规班次写入班表")
    gaps = remaining_gaps(state, event, engine_api)
    event["remaining_gaps"] = gaps
    record_step(event, "verify_coverage", event["gap"], gaps,
                "仍有缺口，继续规划" if gaps else "本事件涉及的岗位时段已全部覆盖")
    if gaps:
        _refresh_event(state, event, engine_api, reason="partial coverage")
    else:
        event.update(status="completed", candidate=None, completed_at=_now())
        event.pop("proposal", None)
        state.setdefault("change_orders", []).append({
            "id": _next_id(state["change_orders"], "CO"), "event_id": event["id"],
            "before": {"employee_id": event.get("absent"), "gap": copy.deepcopy(event["gap"])},
            "after": {"assignments": copy.deepcopy(event["confirmed_assignments"])},
            "reason": "员工逐段确认，复查岗位覆盖通过",
            "agent_trace": copy.deepcopy(event.get("agent_trace", [])),
        })
    _refresh_pending_events(state, engine_api, exclude={event["id"]})
    _update_metrics(state, engine_api, stage="final")
    costs = event_costs(state, event, engine_api)
    record_step(event, "build_change_report", event["gap"], costs, "汇总调整依据与实际确认后的成本变化")
    explain_result(event)
    if event.get("status") == "completed":
        order = next(row for row in reversed(state["change_orders"]) if row["event_id"] == event["id"])
        order["agent_trace"] = copy.deepcopy(event.get("agent_trace", []))
        order["result_explanation"] = copy.deepcopy(event.get("result_explanation", {}))
        order["cost_summary"] = copy.deepcopy(event.get("cost_summary", {}))
    _log(state, "员工 %s 已补班：%s 至 %s" % (shift["employee_id"], shift["start_at"], shift["end_at"]))
    return OK, "已登记本段补班，继续处理剩余缺口。" if gaps else "已补齐岗位缺口并生成变更单。", {"event_id": event["id"]}, True


def _assign_transfer(state, command, engine_api):
    event_id = command.get("event_id")
    event = next((row for row in state["events"] if row["id"] == event_id), {})
    handler = _assign_transfer_agent if event.get("coverage_planning") or event.get("agent_runs") else _assign_transfer_legacy
    return handler(state, command, engine_api)


def _assign_transfer_agent(state, command, engine_api):
    event_id = command.get("event_id")
    event = next((x for x in state["events"] if x.get("id") == event_id), None)
    if event is None:
        return NOT_FOUND, "event not found", {}, False
    if event.get("status") != "pending_transfer":
        return CONSTRAINT_VIOLATION, "event is not waiting for transfer assignment", {"event_id": event_id}, False
    payload = command.get("payload", {})
    if not isinstance(payload, dict):
        return INVALID_INPUT, "transfer payload must be a mapping", {}, False
    employee_id = payload.get("employee_id") or payload.get("employee")
    if not employee_id:
        return NEEDS_INPUT, "transfer employee_id is required", {"questions": ["Provide the employee to transfer."]}, False
    canonical = "start_at" in event["gap"]
    if payload.get("confirmed") is False or (canonical and payload.get("confirmed") is not True):
        return NEEDS_INPUT, "transfer requires explicit employee confirmation", {"questions": ["Confirm the transfer employee and shift."]}, False
    if canonical:
        source = next((row.get("store_id") for row in state["employees"]
                       if _employee_id(row) == employee_id), None)
        if not source or source == event["gap"]["store_id"]:
            return CONSTRAINT_VIOLATION, "请选择其他门店的员工。", {}, False
        payload = dict(payload, source_store_id=source, destination_store_id=event["gap"]["store_id"])
    assignment = copy.deepcopy(event.get("agent_target", event["gap"]))
    assignment.update({
        "employee_id": employee_id,
        "event_id": event_id,
        "source_store_id": payload.get("source_store_id"),
        "destination_store_id": payload.get("destination_store_id", state.get("store_id")),
        "borrowed": True,
    })
    blocked = _candidate_block_reason(state, employee_id, event["gap"], ignore_event=event_id)
    validation = engine_api.validate_assignment(copy.deepcopy(state), assignment)
    violations = _violations(validation)
    if blocked:
        violations.append(blocked)
    if canonical:
        gaps = remaining_gaps(state, event, engine_api)
        if not any(_timestamps(gap)[0] <= _timestamps(assignment)[0]
                   and _timestamps(assignment)[1] <= _timestamps(gap)[1] for gap in gaps):
            _refresh_event(state, event, engine_api, reason="schedule changed")
            return CONSTRAINT_VIOLATION, "缺口已改变，已重新规划。", {"event_id": event_id}, True
    if violations:
        return CONSTRAINT_VIOLATION, "transfer assignment failed validation", {
            "event_id": event_id,
            "violations": violations,
        }, False
    shift = _make_shift(assignment, employee_id, "transfer-" + event_id + "-" + str(len(event.get("confirmed_assignments", []))), state)
    shift.update({"borrowed": True, "source_store_id": payload.get("source_store_id")})
    _append_shift(state, shift)
    if canonical:
        event["transfer"] = copy.deepcopy(payload)
        for approval in state.get("approvals", []):
            if approval.get("event_id") == event_id and approval.get("action") == "approve":
                approval["status"] = "executed"
        return _finish_agent_assignment(state, event, shift, engine_api)
    event.update({"status": "completed", "replacement": employee_id, "transfer": copy.deepcopy(payload)})
    for approval in state.get("approvals", []):
        if approval.get("event_id") == event_id and approval.get("action") == "approve":
            approval["status"] = "executed"
    state.setdefault("change_orders", []).append({
        "id": _next_id(state["change_orders"], "CO"),
        "event_id": event_id,
        "after": {"employee_id": employee_id, "shift_id": shift["id"], "borrowed": True},
        "reason": "confirmed cross-store transfer",
    })
    _refresh_pending_events(state, engine_api, exclude={event_id})
    _log(state, "transfer assigned for %s" % event_id)
    return OK, "transfer confirmed and schedule updated", {"event_id": event_id}, True


def _assign_transfer_legacy(state, command, engine_api):
    event_id = command.get("event_id")
    event = next((x for x in state["events"] if x.get("id") == event_id), None)
    if event is None:
        return NOT_FOUND, "event not found", {}, False
    if event.get("status") != "pending_transfer":
        return CONSTRAINT_VIOLATION, "event is not waiting for transfer assignment", {"event_id": event_id}, False
    payload = command.get("payload", {})
    if not isinstance(payload, dict):
        return INVALID_INPUT, "transfer payload must be a mapping", {}, False
    employee_id = payload.get("employee_id") or payload.get("employee")
    if not employee_id:
        return NEEDS_INPUT, "transfer employee_id is required", {"questions": ["Provide the employee to transfer."]}, False
    canonical = "start_at" in event["gap"]
    if payload.get("confirmed") is False or (canonical and payload.get("confirmed") is not True):
        return NEEDS_INPUT, "transfer requires explicit employee confirmation", {"questions": ["Confirm the transfer employee and shift."]}, False
    if canonical:
        source = next((row.get("store_id") for row in state["employees"]
                       if _employee_id(row) == employee_id), None)
        if not source or source == event["gap"]["store_id"]:
            return CONSTRAINT_VIOLATION, "请选择其他门店的员工。", {}, False
        payload = dict(payload, source_store_id=source, destination_store_id=event["gap"]["store_id"])
    assignment = copy.deepcopy(event["gap"])
    assignment.update({
        "employee_id": employee_id,
        "event_id": event_id,
        "source_store_id": payload.get("source_store_id"),
        "destination_store_id": payload.get("destination_store_id", state.get("store_id")),
        "borrowed": True,
    })
    blocked = _candidate_block_reason(state, employee_id, event["gap"], ignore_event=event_id)
    validation = engine_api.validate_assignment(copy.deepcopy(state), assignment)
    violations = _violations(validation)
    if blocked:
        violations.append(blocked)
    if violations:
        return CONSTRAINT_VIOLATION, "transfer assignment failed validation", {
            "event_id": event_id,
            "violations": violations,
        }, False
    shift = _make_shift(event["gap"], employee_id, "transfer-" + event_id, state)
    shift.update({"borrowed": True, "source_store_id": payload.get("source_store_id")})
    _append_shift(state, shift)
    event.update({"status": "completed", "replacement": employee_id, "transfer": copy.deepcopy(payload)})
    for approval in state.get("approvals", []):
        if approval.get("event_id") == event_id and approval.get("action") == "approve":
            approval["status"] = "executed"
    state.setdefault("change_orders", []).append({
        "id": _next_id(state["change_orders"], "CO"),
        "event_id": event_id,
        "after": {"employee_id": employee_id, "shift_id": shift["id"], "borrowed": True},
        "reason": "confirmed cross-store transfer",
    })
    _refresh_pending_events(state, engine_api, exclude={event_id})
    _log(state, "transfer assigned for %s" % event_id)
    return OK, "transfer confirmed and schedule updated", {"event_id": event_id}, True


def _employee_checkin(state, command):
    from .scheduling_agent import ENERGY, MOODS, WILLINGNESS, week_start

    employee_id = command.get("employee_id")
    payload = command.get("payload", {})
    if not any(row["id"] == employee_id for row in state["employees"]):
        return NOT_FOUND, "找不到员工。", {}, False
    if (not isinstance(payload, dict) or payload.get("energy") not in ENERGY
            or payload.get("mood") not in MOODS or payload.get("willingness") not in WILLINGNESS
            or not isinstance(payload.get("note", ""), str) or len(payload.get("note", "")) > 500):
        return INVALID_INPUT, "请核对本周状态和补班意愿。", {}, False
    try:
        week = week_start(payload["day"])
    except (KeyError, ValueError, TypeError):
        return INVALID_INPUT, "请选择状态适用日期。", {}, False
    checkin = {key: payload.get(key, "") for key in ("energy", "mood", "willingness", "note")}
    checkin["updated_at"] = _now()
    state.setdefault("employee_checkins", {}).setdefault(employee_id, {})[week] = checkin
    _log(state, "employee weekly status updated: %s" % employee_id)
    return OK, "本周状态已更新，正在重新评估补班顺位。", {}, True


def _apply_agent_review(state, command, engine_api):
    from .scheduling_agent import POLICIES, rank_candidates

    review = command.get("review")
    event_id = command.get("event_id")
    event = next((row for row in state["events"] if row["id"] == event_id), None)
    if event_id and (event is None or event["status"] not in ("negotiating", "pending_approval")):
        return STALE_INVITATION, "这个补班事项已更新，请重新试排。", {}, False
    gap = event["gap"] if event else command.get("gap")
    if (not isinstance(review, dict) or review.get("policy") not in POLICIES or not isinstance(gap, dict)
            or not isinstance(review.get("candidates"), list)):
        return INVALID_INPUT, "请先生成补班方案。", {}, False
    if event is None:
        valid_gaps = engine_api.detect_gaps(state)
        if not any(all(row.get(key) == gap.get(key) for key in ("store_id", "role", "start_at", "end_at"))
                   for row in valid_gaps):
            return CONSTRAINT_VIOLATION, "该时段已无对应缺口，请刷新排班。", {}, False
        if any(row["status"] in ("negotiating", "pending_approval", "pending_transfer")
               and row["gap"] == gap for row in state["events"]):
            return CONSTRAINT_VIOLATION, "该缺口已有待处理事项，请从原事项继续。", {}, False
    checked = rank_candidates(state, gap, tried=event.get("tried", []) if event else (),
                              policy=review["policy"], use_model=False)
    ids = [row.get("employee_id") for row in review.get("candidates", []) if isinstance(row, dict)]
    allowed = {row["employee_id"]: row for row in checked["candidates"]}
    if len(ids) != len(allowed) or set(ids) != set(allowed):
        return CONSTRAINT_VIOLATION, "候选条件已变化，请重新生成方案。", {}, False
    normalised = dict(checked, candidates=[allowed[eid] for eid in ids],
                      source=review.get("source", "rules"), model=review.get("model"),
                      tool_trace=copy.deepcopy(review.get("tool_trace", [])))
    for index, row in enumerate(normalised["candidates"], 1):
        row["rank"] = index
    if event is None:
        event = dict(id=_next_id(state["events"], "EV"), employee_id=None, absent=None,
                     gap=copy.deepcopy(gap), status="pending_solve", tried=[], replies=[])
        state["events"].append(event)
    history = event.setdefault("agent_history", [])
    history.append(dict(time=normalised["generated_at"], source=normalised["source"],
                        order=ids, previous_order=[row["employee_id"] for row in event.get("ranking", [])]))
    _refresh_event(state, event, engine_api, reason="agent ranking updated", review=normalised)
    _log(state, "candidate ranking updated for %s" % event["id"])
    return OK, "候选顺位已更新，补班邀请已同步。", {"event_id": event["id"]}, True


def _refresh(state, engine_api, expired_only=False):
    changed = False
    for event in list(state.get("events", [])):
        if expired_only and not any(row.get("event_id") == event["id"] and row.get("status") == "pending"
                                    and _is_expired(row) for row in state.get("invitations", [])):
            continue
        if event.get("status") in ("negotiating", "unresolved", "pending_approval", "pending_transfer"):
            _refresh_event(state, event, engine_api, reason="manual refresh")
            changed = True
    if changed:
        _log(state, "pending invitations refreshed")
    return OK, "pending invitations refreshed", {}, changed


def _prepare_state(state):
    working = copy.deepcopy(state)
    working.setdefault("schema_version", 1)
    working.setdefault("version", 0)
    working.setdefault("employees", [])
    working.setdefault("leaves", [])
    working.setdefault("events", [])
    working.setdefault("invitations", [])
    working.setdefault("approvals", [])
    working.setdefault("change_orders", [])
    working.setdefault("logs", [])
    working.setdefault("snapshots", {})
    working.setdefault("metrics", {})
    working.setdefault("processed_requests", {})
    if "schedule" not in working:
        working["schedule"] = working.get("shifts", [])
    if "shifts" in working:
        working["shifts"] = working["schedule"]
    return working


def _ensure_snapshots(state, engine_api):
    snapshots = state.setdefault("snapshots", {})
    if "original_schedule" not in snapshots:
        snapshots["original_schedule"] = copy.deepcopy(state.get("original_shifts", _get_schedule(state)))
    if "original" not in state.get("metrics", {}):
        _update_metrics(state, engine_api, stage="original")


def _refresh_pending_events(state, engine_api, exclude=None):
    exclude = exclude or set()
    for event in list(state.get("events", [])):
        if event.get("id") in exclude:
            continue
        if event.get("status") == "negotiating":
            candidate = event.get("candidate")
            gap = event.get("gap", {})
            if candidate:
                blocked = _candidate_block_reason(state, candidate, gap, ignore_event=event.get("id"))
                if event.get("coverage_planning") or event.get("agent_runs"):
                    invitation = next((row for row in state["invitations"] if row["id"] == event.get("invitation_id")), {})
                    assignment = invitation.get("assignment", dict(gap, employee_id=candidate))
                    blocked = not _valid_validation(engine_api.validate_assignment(state, assignment))
                    blocked = blocked or not any(_timestamps(row)[0] <= _timestamps(assignment)[0]
                                                 and _timestamps(assignment)[1] <= _timestamps(row)[1]
                                                 for row in remaining_gaps(state, event, engine_api))
                if blocked:
                    _refresh_event(state, event, engine_api, reason="schedule changed")


def _refresh_event(state, event, engine_api, reason="refresh", review=None):
    for invitation in state.get("invitations", []):
        if invitation.get("event_id") == event.get("id") and invitation.get("status") == "pending":
            expired = _is_expired(invitation)
            invitation.update({"status": "expired" if expired else "invalidated", "reason": reason})
            if expired:
                event.setdefault("tried", []).append(invitation["employee_id"])
                event.pop("expires_at", None)
                reason = "invitation expired"
    event["status"] = "pending_solve"
    if event.get("coverage_planning") or event.get("agent_runs"):
        _refresh_agent_event(state, event, engine_api, reason)
        return
    raw = engine_api.find_candidates(copy.deepcopy(state), copy.deepcopy(event["gap"]))
    excluded = []
    if isinstance(raw, dict):
        excluded = copy.deepcopy(raw.get("excluded", []))
        raw = raw.get("candidates", raw.get("ranking", raw.get("ranked", [])))
    raw = raw or []
    ranking = []
    for item in raw:
        candidate = _candidate_entry(item)
        employee_id = candidate.get("employee_id")
        if not employee_id:
            continue
        if employee_id in event.setdefault("tried", []):
            excluded.append({"employee_id": employee_id, "reasons": ["already tried for this event"]})
            continue
        blocked = _candidate_block_reason(state, employee_id, event["gap"], ignore_event=event.get("id"))
        if blocked:
            excluded.append({"employee_id": employee_id, "reasons": [blocked]})
            continue
        if "weekly_hours" not in candidate:
            candidate["weekly_hours"] = _employee_hours(state, employee_id, event["gap"].get("date"))
        if "cost" not in candidate:
            candidate["cost"] = _candidate_cost(state, employee_id, event["gap"])
        ranking.append(candidate)
    ranking.sort(key=lambda x: (x.get("cost", 0), x.get("weekly_hours", 0), x.get("employee_id", "")))
    if review is not None:
        by_id = {row["employee_id"]: row for row in ranking}
        ranking = [dict(by_id[row["employee_id"]], **{key: row[key] for key in
                   ("previous_rank", "rank", "profile", "reason")}) for row in review["candidates"]]
        excluded = copy.deepcopy(review["excluded"])
        event["agent_review"] = copy.deepcopy(review)
    else:
        event.pop("agent_review", None)
        if ranking and "start_at" not in event["gap"]:
            ranking, plan = plan_candidates(state, event["gap"], ranking)
            plan.update(time=_now(), trigger=reason, state_version=_version(state))
            event.setdefault("decision_history", []).append(plan)
    event["ranking"], event["excluded"] = ranking, excluded
    if not ranking:
        event.setdefault("decision_history", []).append({
            "source": "rules", "reason": "没有合规候选人，建议申请跨店借调",
            "candidate_ids": [], "baseline_ids": [], "time": _now(),
            "trigger": reason, "state_version": _version(state),
        })
        _log(state, "补班规划 %s：无合规候选人，转借调审批" % event["id"])
        event.update({
            "status": "pending_approval",
            "candidate": None,
            "proposal": {
                "type": "cross_store_transfer",
                "gap": copy.deepcopy(event["gap"]),
                "tried": list(event.get("tried", [])),
                "excluded": copy.deepcopy(excluded),
                "message": "No locally compliant candidate remains; manager approval is required.",
            },
        })
        return
    chosen = ranking[0]["employee_id"]
    event.update({"status": "negotiating", "candidate": chosen})
    invitation = {
        "id": _next_id(state.get("invitations", []), "INV"),
        "event_id": event["id"],
        "employee_id": chosen,
        "status": "pending",
        "expires_at": event.get("expires_at"),
        "schedule_version": _version(state),
        "reply": None,
        "reason": "",
    }
    state.setdefault("invitations", []).append(invitation)
    event["invitation_id"] = invitation["id"]


def _refresh_agent_event(state, event, engine_api, reason):
    outcome = SchedulingAgent(engine_api).plan(state, event, reason)
    kind = outcome["kind"]
    event["candidate"] = None
    if kind == "covered":
        event.update(status="completed", completed_at=_now())
        return
    if kind == "contingency":
        event["status"] = "unresolved"
        return
    plan = outcome["plan"]
    assignment = plan["assignments"][0]
    if kind == "transfer":
        event.update(status="pending_approval", proposal=dict(
            type="cross_store_transfer", gap=copy.deepcopy(event["agent_target"]),
            suggested_employee=assignment["employee_id"], cost_cents=plan["cost_cents"],
            message="已验证借调候选的岗位、工时和原班表冲突，等待店长审批及员工确认。"))
        record_step(event, "request_transfer_approval", assignment, {"status": "pending_approval"},
                    "借调方案提交店长审批")
        return
    event.pop("proposal", None)
    chosen = assignment["employee_id"]
    ranked = event.get("ranking", [])
    selected = next((row for row in ranked if row["employee_id"] == chosen), None)
    if selected is None:
        candidates = engine_api.find_candidates(state, assignment)["candidates"]
        selected = next(row for row in candidates if row["employee_id"] == chosen)
    selected = dict(selected, plan_reason=event["agent_runs"][-1]["summary"])
    event["ranking"] = [selected] + [row for row in ranked if row["employee_id"] != chosen]
    event.update(status="negotiating", candidate=chosen)
    invitation = dict(id=_next_id(state["invitations"], "INV"), event_id=event["id"],
                      employee_id=chosen, assignment=copy.deepcopy(assignment), status="pending",
                      expires_at=event.get("expires_at") or (datetime.now(timezone.utc) + timedelta(
                          minutes=state["rules"].get("invitation_timeout_minutes", 15))).isoformat(),
                      schedule_version=_version(state), reply=None, reason="",
                      message="请确认能否补 %s 至 %s 的 %s 岗位，可回复同意、拒绝或能补的时段。" %
                              (assignment["start_at"], assignment["end_at"], assignment["role"]))
    state["invitations"].append(invitation)
    event["invitation_id"] = invitation["id"]
    record_step(event, "send_simulated_invitation", assignment,
                {"invitation_id": invitation["id"], "message": invitation["message"]}, "已模拟发出邀请，等待员工回复")


def _valid_validation(validation):
    if validation is None:
        return True
    if isinstance(validation, bool):
        return validation
    if not isinstance(validation, dict):
        return False
    return bool(validation.get("valid", False)) and not validation.get("violations")


def _violations(validation):
    if isinstance(validation, dict):
        values = validation.get("violations", [])
        return [value.get("message", str(value)) if isinstance(value, dict) else str(value) for value in values]
    if validation is False:
        return ["engine rejected the assignment"]
    return []


def _candidate_entry(item):
    if isinstance(item, str):
        return {"employee_id": item}
    if isinstance(item, dict):
        entry = copy.deepcopy(item)
        entry.setdefault("employee_id", entry.get("employee") or entry.get("candidate_id") or entry.get("id"))
        return entry
    return {}


def _candidate_block_reason(state, employee_id, gap, ignore_event=None):
    employee = next((x for x in state.get("employees", []) if _employee_id(x) == employee_id), None)
    if "start_at" in gap:
        # The engine already checks availability, hours and conflicts on canonical state.
        return None
    if employee is not None:
        role = gap.get("role")
        if role and employee.get("role") and employee.get("role") != role:
            return "role does not match gap"
        availability = employee.get("availability", employee.get("available"))
        if availability and isinstance(availability, (list, tuple)) and len(availability) == 2:
            if _number(gap.get("start")) < _number(availability[0]) or _number(gap.get("end")) > _number(availability[1]):
                return "outside employee availability"
    for leave in state.get("leaves", []):
        if _employee_id(leave) == employee_id and _overlap(leave, gap):
            return "employee has leave during the gap"
    for shift in _get_schedule(state):
        if _employee_id(shift) == employee_id and _overlap(shift, gap):
            return "employee has an overlapping shift"
    limit = state.get("rules", {}).get("weekly_limit")
    if limit is not None and _employee_hours(state, employee_id, gap.get("date")) + _duration(gap) > float(limit):
        return "weekly hours would exceed the configured limit"
    return None


def _employee_hours(state, employee_id, week_date=None):
    employee = next((x for x in state.get("employees", []) if _employee_id(x) == employee_id), {})
    if week_date is None:
        base = employee.get("other_hours", employee.get("worked_hours", 0)) or 0
        schedule_hours = sum(_duration(x) for x in _get_schedule(state) if _employee_id(x) == employee_id)
        worked_hours = sum(_duration(x) for x in state.get("worked_time", []) if _employee_id(x) == employee_id)
        return float(base) + schedule_hours + worked_hours
    target_week = _week_key(week_date)
    by_week = employee.get("other_hours_by_week")
    if isinstance(by_week, dict):
        base = by_week.get(target_week, 0) or 0
    else:
        peak_week = _week_key(state.get("rules", {}).get("peak_date"))
        base = employee.get("other_hours", employee.get("worked_hours", 0)) if target_week == peak_week else 0
    schedule_hours = sum(
        _duration(x)
        for x in _get_schedule(state)
        if _employee_id(x) == employee_id and _week_key(_date(x)) == target_week
    )
    worked_hours = sum(
        _duration(x)
        for x in state.get("worked_time", [])
        if _employee_id(x) == employee_id and _week_key(_date(x)) == target_week
    )
    return float(base or 0) + schedule_hours + worked_hours


def _candidate_cost(state, employee_id, gap):
    employee = next((x for x in state.get("employees", []) if _employee_id(x) == employee_id), {})
    return float(employee.get("rate", employee.get("hourly_rate", 0)) or 0) * _duration(gap)


def _update_metrics(state, engine_api, stage="final"):
    metrics = state.setdefault("metrics", {})
    if "coverage_requirements" in state.get("rules", {}):
        state["metrics"] = engine_api.calculate_metrics(state)
        return
    local = _local_metrics(state, _get_schedule(state))
    try:
        external = engine_api.calculate_metrics(copy.deepcopy(state))
        if isinstance(external, dict):
            local.update(copy.deepcopy(external))
    except Exception:
        pass
    if stage == "original":
        metrics.setdefault("original", local)
    elif stage == "after_leave":
        metrics["after_leave"] = local
    else:
        metrics["final"] = local
    if "original" in metrics and "after_leave" in metrics and "final" in metrics:
        metrics["replacement_increment"] = metrics["final"].get("cost", 0) - metrics["after_leave"].get("cost", 0)
        metrics["change_from_original"] = metrics["final"].get("cost", 0) - metrics["original"].get("cost", 0)


def _local_metrics(state, schedule):
    cost = sum(_shift_cost(state, shift) for shift in schedule)
    hours = {}
    for employee in state.get("employees", []):
        employee_id = _employee_id(employee)
        if employee_id:
            hours[employee_id] = _employee_hours(state, employee_id)
    return {"cost": cost, "hours_by_employee": hours}


def _project(state):
    return {
        "events": copy.deepcopy(state.get("events", [])),
        "invitations": copy.deepcopy(state.get("invitations", [])),
        "approvals": copy.deepcopy(state.get("approvals", [])),
        "schedule": copy.deepcopy(_get_schedule(state)),
        "gaps": _open_gaps(state),
        "metrics": copy.deepcopy(state.get("metrics", {})),
        "change_orders": copy.deepcopy(state.get("change_orders", [])),
        "logs": copy.deepcopy(state.get("logs", [])),
    }


def _open_gaps(state):
    return [
        copy.deepcopy(event["gap"])
        for event in state.get("events", [])
        if event.get("status") in ("negotiating", "pending_approval", "pending_transfer", "unresolved") and event.get("gap")
    ]


def _get_schedule(state):
    return state.setdefault("schedule", [])


def _set_schedule(state, schedule):
    state["schedule"] = schedule
    if "shifts" in state:
        state["shifts"] = schedule


def _append_shift(state, shift):
    schedule = _get_schedule(state)
    schedule.append(shift)
    _set_schedule(state, schedule)


def _make_shift(gap, employee_id, shift_id, state):
    if "start_at" in gap:
        return dict({key: gap[key] for key in ("store_id", "role", "start_at", "end_at")},
                    id=shift_id, employee_id=employee_id, status="confirmed")
    shift = {
        "id": shift_id,
        "employee_id": employee_id,
        "date": gap.get("date"),
        "start": gap.get("start"),
        "end": gap.get("end"),
        "role": gap.get("role"),
        "status": "scheduled",
    }
    if "shifts" in state:
        shift["employee"] = employee_id
    return shift


def _split_shift(shift, leave):
    if "start_at" in shift and "start_at" in leave:
        start, end = _timestamps(shift)
        left, right = _timestamps(leave)
        pieces = []
        for a, b, suffix in ((start, min(left, end), "L"), (max(right, start), end, "R")):
            if a < b:
                pieces.append(dict(shift, id=shift["id"] + suffix,
                                   start_at=a.isoformat(), end_at=b.isoformat()))
        return pieces
    start, end = _start(shift), _end(shift)
    leave_start, leave_end = _start(leave), _end(leave)
    pieces = []
    if start < leave_start:
        pieces.append(_copy_interval(shift, start, leave_start, "L"))
    if leave_end < end:
        pieces.append(_copy_interval(shift, leave_end, end, "R"))
    return pieces


def _copy_interval(source, start, end, suffix):
    item = copy.deepcopy(source)
    item["id"] = str(source.get("id", "shift")) + suffix
    item["start"], item["end"] = start, end
    return item


def _timestamps(row):
    return tuple(datetime.fromisoformat(row[key].replace("Z", "+00:00")) for key in ("start_at", "end_at"))


def _intersection(a, b):
    if "start_at" in a and "start_at" in b:
        left, right = _timestamps(a)
        start, end = _timestamps(b)
        return dict(store_id=a["store_id"], role=a["role"], missing=1,
                    start_at=max(left, start).isoformat(), end_at=min(right, end).isoformat())
    return {
        "date": _date(a) or _date(b),
        "start": max(_start(a), _start(b)),
        "end": min(_end(a), _end(b)),
        "role": a.get("role", b.get("role", "senior")),
        "missing": 1,
    }


def _overlap(a, b):
    if "start_at" in a and "start_at" in b:
        left, right = _timestamps(a)
        start, end = _timestamps(b)
        return left < end and start < right
    return _date(a) == _date(b) and _start(a) < _end(b) and _start(b) < _end(a)


def _date(item):
    value = item.get("date")
    if value:
        return str(value)[:10]
    value = item.get("start_at")
    return str(value)[:10] if value else None


def _week_key(value):
    text = str(value or "")[:10]
    try:
        iso = datetime.strptime(text, "%Y-%m-%d").date().isocalendar()
        return "%04d-W%02d" % (iso[0], iso[1])
    except (TypeError, ValueError):
        return "unknown"


def _start(item):
    value = item.get("start")
    if value is None:
        value = item.get("start_at", 0)
    return _number(value)


def _end(item):
    value = item.get("end")
    if value is None:
        value = item.get("end_at", 0)
    return _number(value)


def _number(value):
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"(\d{1,2})(?::(\d{2}))?", str(value))
    if not match:
        return 0.0
    return float(match.group(1)) + float(match.group(2) or 0) / 60.0


def _duration(item):
    if "start_at" in item:
        start, end = _timestamps(item)
        return max(0.0, (end - start).total_seconds() / 3600)
    return max(0.0, _end(item) - _start(item))


def _employee_id(item):
    if not isinstance(item, dict):
        return None
    return item.get("employee_id") or item.get("employee") or item.get("id")


def _shift_cost(state, shift):
    employee_id = _employee_id(shift)
    employee = next((x for x in state.get("employees", []) if _employee_id(x) == employee_id), {})
    rate = employee.get("rate", employee.get("hourly_rate", 0)) or 0
    return float(rate) * _duration(shift)


def _next_id(rows, prefix):
    numbers = []
    for row in rows or []:
        value = str(row.get("id", "")) if isinstance(row, dict) else ""
        match = re.match(re.escape(prefix) + r"(\d+)$", value)
        if match:
            numbers.append(int(match.group(1)))
    return "%s%d" % (prefix, max(numbers or [0]) + 1)


def _version(state):
    try:
        return int(state.get("version", 0))
    except (TypeError, ValueError):
        return 0


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _is_expired(invitation):
    value = invitation.get("expires_at")
    if not value:
        return False
    try:
        expires = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        now = datetime.now(expires.tzinfo) if expires.tzinfo else datetime.now()
        return now >= expires
    except (TypeError, ValueError):
        return False


def _log(state, message):
    state.setdefault("logs", []).append({"time": _now(), "message": message})


def _rebind_pending_versions(state):
    for invitation in state.get("invitations", []):
        if invitation.get("status") == "pending":
            invitation["schedule_version"] = _version(state)


def _fingerprint(command):
    payload = {key: value for key, value in command.items() if key != "request_id"}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _processed_result(state, request_id):
    if not request_id:
        return None
    rows = state.get("processed_requests", {})
    if isinstance(rows, dict):
        return rows.get(str(request_id))
    for row in rows:
        if isinstance(row, dict) and str(row.get("request_id")) == str(request_id):
            return row
    return None


def _record_processed(state, request_id, fingerprint, response):
    rows = state.setdefault("processed_requests", {})
    record = {"fingerprint": fingerprint, "result": copy.deepcopy(response)}
    if isinstance(rows, list):
        rows.append({"request_id": str(request_id), **record})
    else:
        rows[str(request_id)] = record


__all__ = ["parse_leave_message", "transition"]
