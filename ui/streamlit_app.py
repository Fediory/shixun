"""Streamlit entry point. Run with python -m streamlit run ui/streamlit_app.py."""
from datetime import date as calendar_date, datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from html import escape
import os
import json
from pathlib import Path
import sys
from time import monotonic
from urllib.parse import quote
from uuid import uuid4

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import top_level
from shared_store import SharedScheduleStore, StoreUnavailable
from ui.mock_client import DATE, SCENARIOS, TZ, MockClient
from ui.employee_access import EmployeeClient, demo_credential, password_hash, verify_password
from workflow.llm_client import get_default_model_client
from workflow.parser import parse_leave_message
from workflow.replies import parse_candidate_reply

ROLES = {
    "senior": "持证咖啡师",
    "part_time": "兼职",
    "intern": "实习生",
    "service": "门店服务",
    "historical_work": "历史出勤",
}
ACTIVE_STATUSES = ("negotiating", "pending_approval", "pending_transfer", "unresolved")
STATES = {
    "negotiating": "待员工回复",
    "pending_approval": "待店长审批",
    "pending_transfer": "待借调落实",
    "completed": "已补位",
    "unresolved": "未解决",
    "no_schedule_impact": "班表未受影响",
}
STAGES = (("original", "请假前"), ("after_leave", "请假后未补位"), ("final", "当前排班"))
STYLE_PATH = Path(__file__).with_name("styles.css")
PAGES = ("门店总览", "智能体执行", "员工名册", "变更单", "事件回放")
EMPLOYMENT_TYPES = {"full_time": "全职", "part_time": "兼职", "intern": "实习生"}
SKILLS = {"coffee": "咖啡制作", "service": "门店服务"}


def _setting(name):
    value = os.getenv(name)
    if value is not None:
        return value
    try:
        return st.secrets.get(name)
    except FileNotFoundError:
        return None


@st.cache_resource
def shared_client(database_url, sqlite_path):
    store = SharedScheduleStore(database_url=database_url, sqlite_path=sqlite_path)
    return top_level.SharedScheduleClient(store, legacy_credentials=legacy_employee_credentials())


@st.cache_resource
def demo_client():
    return top_level.LocalDemoClient()


def get_client():
    if os.getenv("SHIXUN_UI_BACKEND") == "mock":
        if "mock_client" not in st.session_state:
            st.session_state.mock_client = MockClient()
        return st.session_state.mock_client
    return demo_client()


def save_action_result(method, version, *args, **kwargs):
    try:
        response = method(uuid4().hex, *args, expected_version=version, **kwargs)
        if response.get("ok"):
            if method.__name__ == "submit_leave_event":
                response["message"] = "请假已提交，补班事项已同步到店长工作台。"
            elif method.__name__ in ("reply_to_invitation", "handle_candidate_reply"):
                response["message"] = "回复已记录，班表和剩余补班事项已更新。"
    except StoreUnavailable as error:
        response = dict(ok=False, message=str(error), questions=[])
    st.session_state.feedback = response


def transfer_action(client, version, event_id, action, employee_id=None):
    payload = {"employee_id": employee_id, "confirmed": True} if employee_id else None
    save_action_result(client.approve_or_assign_transfer, version, event_id, action, payload=payload)
    result = st.session_state.feedback
    if result["ok"]:
        if action == "assign_transfer":
            employees = result["data"].get("employees", [])
            name = next((row["name"] for row in employees if row["id"] == employee_id), employee_id)
            result["message"] = f"借调成功。{name}已加入班表。"
        elif action == "approve":
            result["message"] = "已批准借调，请选择外店员工并确认入班。"
        else:
            result["message"] = "已驳回借调，当前班次仍有缺口。"
    elif action == "assign_transfer" and result.get("violations"):
        from ui.engine_preview import violation_text

        result["message"] = "借调校验未通过。"
        result["questions"] = [violation_text(row) for row in result["violations"]]


def record_reply(client, version, invitation_id, employee_id, answer, reason_key):
    reason = st.session_state.get(reason_key, "") if answer == "no" else ""
    save_action_result(client.handle_candidate_reply, version, invitation_id, employee_id, answer, reason=reason)


def preview_employee_reply(invitation, version):
    key = "employee_message_" + invitation["id"]
    text = st.session_state.get(key, "")
    parsed = parse_candidate_reply(text, invitation, get_default_model_client())
    st.session_state["employee_preview_" + invitation["id"]] = dict(parsed=parsed, text=text, version=version)


def submit_employee_reply(client, version, invitation):
    preview = st.session_state.get("employee_preview_" + invitation["id"], {})
    if preview.get("version") != version or preview.get("text") != st.session_state.get("employee_message_" + invitation["id"]):
        return
    parsed = preview["parsed"]
    if parsed["ok"]:
        fields = dict(parsed["fields"])
        answer = fields.pop("answer")
        save_action_result(client.handle_candidate_reply, version, invitation["id"], invitation["employee_id"], answer, **fields)
        st.session_state.pop("employee_preview_" + invitation["id"], None)


def show_agent_details(event, names):
    runs = event.get("agent_runs", [])
    if not runs:
        return
    latest = runs[-1]
    st.caption("目标 · " + event.get("agent_goal", "补齐岗位缺口"))
    st.write(f"已规划 {len(runs)} 轮 · 已确认 {len(event.get('confirmed_assignments', []))} 段补班")
    st.caption("本轮使用模型工具决策" if latest["source"] == "model" else "本轮使用默认工具流程")
    analysis = event.get("impact_analysis", {})
    if analysis:
        st.write(f"影响岗位 · {ROLES.get(analysis.get('impacted_role'), analysis.get('impacted_role'))}")
        if analysis.get("model_summary"):
            st.caption("模型理解 · " + analysis["model_summary"])
        st.caption("影响时段与缺口人数由排班规则复核")
    st.caption(f"本轮模型工具决策 {latest.get('model_tool_calls', 0)} 次 · 规划耗时 {latest['elapsed_ms']} 毫秒")
    st.caption(latest["summary"])
    plan = latest.get("selected_plan")
    if plan:
        st.markdown(f"**最近选择的方案 · 计划补位费用 {money(plan['cost_cents'])}**")
        st.html(table(("员工", "时段", "方式"), [
            (names.get(row["employee_id"], row["employee_id"]), period(row),
             "跨店借调" if plan["kind"] == "transfer" else "本店补班")
            for row in plan["assignments"]
        ], "payroll-table"))
    if event.get("replacement_cost") is not None:
        st.caption(f"已确认补位的计划工资合计 {money(event['replacement_cost'])}")
    costs = event.get("cost_summary")
    if costs:
        st.html(table(("请假前", "请假后未补位", "当前班表", "补位增量", "相对原计划"), [(
            money(costs["original"]), money(costs["after_leave"]), money(costs["final"]),
            money(costs["replacement_increment"]), money(costs["change_from_original"]))], "payroll-table"))
        st.caption("成本统计范围为本事件时段内的门店全部岗位。")
    with st.expander("方案对照与决策输入"):
        options = latest.get("options", [])
        if options:
            st.html(table(("方案", "覆盖小时", "增加费用", "待确认人数"), [
                (row["id"], f"{row['covered_hours']:g}", money(row["cost_cents"]),
                 len({item["employee_id"] for item in row["assignments"]})) for row in options
            ], "payroll-table"))
        st.caption("费用为时薪乘计划出勤时长；现有演示未配置额外加班费率。")
        for decision in event.get("decision_history", [])[-1:]:
            st.json(decision.get("evidence", {}))
    with st.expander("工具执行记录"):
        for step in event.get("agent_trace", []):
            st.write(step["summary"])
            st.caption(f"{step['tool']} · {step['time']}")
        st.json(event.get("agent_trace", []), expanded=False)
    st.download_button("下载智能体执行记录", json.dumps({
        "event_id": event["id"], "status": event["status"], "runs": runs,
        "trace": event.get("agent_trace", []), "confirmed_assignments": event.get("confirmed_assignments", []),
    }, ensure_ascii=False, indent=2), file_name=f"agent-{event['id']}.json", mime="application/json",
        key="agent_download_" + event["id"])


def time_of(value):
    return datetime.fromisoformat(value).strftime("%H:%M") if value else "—"


def period(row):
    return f"{time_of(row.get('start_at'))}–{time_of(row.get('end_at'))}"


def money(cents):
    if cents is None:
        return "—"
    return f"¥{cents / 100:,.2f}"


CANDIDATE_ROUND_TRIGGERS = {
    "new leave": "新增请假", "candidate rejected": "候补拒绝",
    "partial coverage": "仍有时段待补", "invitation expired": "邀请超时",
    "schedule changed": "班表变化", "manual refresh": "手动重算",
    "acceptance revalidation failed": "补班确认未通过复核",
}


def rule_position_reason(candidate, previous, names):
    if previous is None:
        return "费用排序首位，同价时优先周工时较少者"
    previous_id = previous["employee_id"]
    name = names.get(previous_id, previous_id)
    extra_cost = candidate["cost_cents"] - previous["cost_cents"]
    if extra_cost > 0:
        return f"比上一规则位次的{name}多 {money(extra_cost)}"
    extra_hours = candidate["weekly_hours"] - previous["weekly_hours"]
    if extra_hours > 0:
        return f"与{name}费用相同，周工时多 {extra_hours:g} 小时"
    return f"与{name}费用和周工时相同，按员工编号排后"


def show_candidate_reasons(data, names, days, surface):
    store_id = data.get("manager_store_id")
    for event in data.get("events", []):
        if event["start_at"][:10] not in days or event.get("store_id", store_id) != store_id:
            continue
        employee = names.get(event["employee_id"], event["employee_id"])
        role = ROLES.get(event["role"], event["role"])
        status = STATES.get(event["status"], event["status"])
        day = day_label(event["start_at"][:10], short=True)
        with st.expander(f"候补排序依据 · {day} {period(event)} · {employee}请假 · {role} · {status}"):
            runs = event.get("agent_runs", [])
            decisions = event.get("decision_history", [])
            if runs:
                round_id = st.selectbox(
                    "规划轮次", range(len(runs) - 1, -1, -1),
                    format_func=lambda index: f"第 {index + 1} 轮 · "
                    + CANDIDATE_ROUND_TRIGGERS.get(runs[index].get("trigger"), "重新规划"),
                    key=f"candidate_round_{surface}_{event['id']}",
                )
                run = runs[round_id]
                decision = next((row for row in reversed(decisions)
                                 if row.get("state_version") == run["state_version"]
                                 and row.get("trigger") == run["trigger"]), {})
                evidence = run.get("candidate_evidence", decision.get("evidence", {}))
                gap = evidence.get("gap") or (run.get("remaining_gaps") or [event])[0]
                selected = run.get("selected_plan") or {}
                source = "模型选定" if run["source"] == "model" else "规则选定"
                whole = evidence.get("candidates", [])
                alternatives = run.get("alternative_evidence", {})
                if not evidence:
                    st.caption("这轮历史记录未保存完整的候补指标。")
                    if round_id == len(runs) - 1:
                        show_legacy_candidate_reasons(event, names)
                    continue
                st.caption(f"本轮缺口 {period(gap)} · 本店整班候补按费用、周工时、员工编号依次排序。")
                selected_id = selected.get("id", "")
                selected_whole = selected_id.removeprefix("whole:") if selected_id.startswith("whole:") else None
                rows = []
                for rank, candidate in enumerate(whole, 1):
                    reason = rule_position_reason(candidate, whole[rank - 2] if rank > 1 else None, names)
                    if candidate["employee_id"] == selected_whole:
                        reason = f"{source} · {run['summary']}。规则依据：{reason}"
                    rows.append((rank, candidate, gap, reason))
                if selected_whole:
                    rows.sort(key=lambda row: row[1]["employee_id"] != selected_whole)
                render_candidate_comparison(rows, names)
                alternative_rows = []
                for plan_id, candidates in alternatives.items():
                    strategy = "分段接力" if plan_id == "split" else "跨店借调"
                    if plan_id == selected_id:
                        reason = f"{strategy} · {source} · {run['summary']}"
                    else:
                        reason = f"{strategy} · 合规备选方案"
                    alternative_rows.extend(("—", row, row["assignment"], reason) for row in candidates)
                if alternative_rows:
                    st.markdown("**接力与借调候补**")
                    render_candidate_comparison(alternative_rows, names)
                if not rows and not alternative_rows:
                    st.caption("本轮没有可展示的合规补班候补。")
            else:
                show_legacy_candidate_reasons(event, names)


def show_legacy_candidate_reasons(event, names):
    decisions = event.get("decision_history", [])
    decision = decisions[-1] if decisions else {}
    evidence = decision.get("evidence", {})
    facts_by_id = {row["employee_id"]: row for row in evidence.get("candidates", [])}
    rows = []
    for rank, row in enumerate(event.get("ranking", []), 1):
        employee_id = row.get("employee_id") or row["employee"]
        cost = row["cost"] if "employee_id" in row else round(row["cost"] * 100)
        candidate = dict(employee_id=employee_id, cost_cents=cost, weekly_hours=row.get("weekly_hours"))
        candidate.update(facts_by_id.get(employee_id, {}))
        source = "模型排序" if decision.get("source") == "model" else "规则顺位"
        reason = f"{source} · {row['plan_reason']}" if row.get("plan_reason") else "合规候补"
        rows.append((rank, candidate, evidence.get("gap") or event, reason))
    if rows:
        render_candidate_comparison(rows, names)
    else:
        st.caption("没有可展示的合规补班候补。")


def render_candidate_comparison(rows, names):
    if not rows:
        return

    def hours(value):
        return f"{value:g} 小时" if value is not None else "—"

    display = []
    for rank, entry, slot, reason in rows:
        eid = entry["employee_id"]
        limit = entry.get("weekly_limit")
        weekly = hours(entry.get("weekly_hours"))
        if limit is not None:
            weekly += f" / 上限 {limit:g}"
        skills = [SKILLS.get(skill, skill) for skill in entry.get("skills", [])]
        certs = [ROLES.get(cert, cert) if cert != "senior_barista" else "资深咖啡师证"
                 for cert in entry.get("certifications", [])]
        demand = entry.get("peak_required_staff", slot.get("peak_required_staff"))
        coverage = period(slot)
        if demand is not None:
            coverage += f" · 时段最高需 {demand} 人"
        display.append((
            rank, names.get(eid, eid), money(entry.get("cost_cents")), weekly,
            hours(entry.get("recent_7_day_hours")), hours(entry.get("rest_hours")),
            entry.get("prior_role_shifts", "—"), "、".join(skills + certs) or "—",
            coverage, reason,
        ))
    headers = ("规则位次", "候补员工", "补班费用", "补班前周工时", "近 7 天工时", "班前休息",
               "同岗历史班次", "技能与证书", "补位时段与高峰需求", "排序或入选依据")
    st.html('<div class="weekly-scroll" tabindex="0" role="region" aria-label="候补排序依据">'
            + table(headers, display, "payroll-table candidate-table") + "</div>")


def table(headers, rows, css_class=""):
    header = "".join(f"<th scope='col'>{escape(str(item))}</th>" for item in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(item))}</td>" for item in row) + "</tr>"
        for row in rows
    )
    return f"<table class='{css_class}'><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"


def event_anchor(event_id):
    return "leave-" + quote(str(event_id), safe="")


def timeline(schedule, gaps, names, date, active_events=(), *, periods=()):
    def on_day(row):
        return row["start_at"].startswith(date)

    schedule = [row for row in schedule if on_day(row)]
    gaps = [row for row in gaps if on_day(row)]
    rows = sorted(schedule, key=lambda row: (row["role"] != "senior", row["start_at"], row["id"]))
    if not rows and not gaps:
        st.info("当天暂无排班。")
        return

    intervals = rows + gaps + list(periods)
    axis_start = min(datetime.fromisoformat(row["start_at"]).hour for row in intervals)

    def minutes(value):
        clock = datetime.fromisoformat(value)
        offset = (clock.date() - datetime.fromisoformat(date).date()).days * 24
        return (offset + clock.hour - axis_start) * 60 + clock.minute

    axis_end = axis_start + (max(minutes(row["end_at"]) for row in intervals) + 59) // 60
    duration = (axis_end - axis_start) * 60

    def block(row, label, kind):
        left = 100 * minutes(row["start_at"]) / duration
        width = 100 * (minutes(row["end_at"]) - minutes(row["start_at"])) / duration
        position = f"left:{left:.4f}%;width:{width:.4f}%"
        text = escape(label)
        title = escape(f"{period(row)} · {label}" if kind == "missing" else label)
        if kind == "missing":
            start, end = (datetime.fromisoformat(row[key]) for key in ("start_at", "end_at"))
            event = next((event for event in active_events
                          if event.get("role") == row["role"]
                          and event.get("start_at") and event.get("end_at")
                          and datetime.fromisoformat(event["start_at"]) < end
                          and datetime.fromisoformat(event["end_at"]) > start), None)
            if event:
                href = escape("#" + event_anchor(event["id"]))
                return (f'<a class="shift-block missing" href="{href}" style="{position}" '
                        f'aria-label="{title} · 查看待处理事件" title="{title}">{text}</a>')
        return f'<span class="shift-block {kind}" style="{position}" title="{title}">{text}</span>'

    tick_step = 2 if axis_end - axis_start >= 10 else 1
    tick_hours = sorted({*range(axis_start, axis_end, tick_step), axis_end})
    ticks = "".join(
        f'<span style="--tick:{100 * (hour - axis_start) / (axis_end - axis_start):.4f}%">'
        f'{hour % 24:02d}:00</span>'
        for hour in tick_hours
    )
    staff = {}
    for row in rows:
        staff.setdefault((row["employee_id"], row["role"]), []).append(row)
    lanes = []
    for (employee_id, role_id), shifts in staff.items():
        name = names.get(employee_id, employee_id)
        role = ROLES.get(role_id, role_id)
        blocks = []
        times = []
        for shift in shifts:
            kind = "replacement" if shift["id"].startswith(("replacement-", "transfer-")) else (
                "senior" if role_id == "senior" else "other"
            )
            label = period(shift) + (" · 补班" if kind == "replacement" else "")
            blocks.append(block(shift, label, kind))
            times.append(f"<span>{escape(label)}</span>")
        lanes.append(
            f'<div class="timeline-row timeline-staff"><span class="staff-name">{escape(name)}'
            f'<small>{escape(role)}</small></span>'
            f'<div class="track">{"".join(blocks)}</div>'
            f'<div class="staff-periods">{"".join(times)}</div></div>'
        )

    for role in dict.fromkeys(gap["role"] for gap in gaps):
        role_gaps = sorted((gap for gap in gaps if gap["role"] == role), key=lambda row: row["start_at"])
        segments = []
        for gap in role_gaps:
            if (segments and segments[-1]["end_at"] == gap["start_at"]
                    and segments[-1]["missing"] == gap["missing"]):
                segments[-1]["end_at"] = gap["end_at"]
            else:
                segments.append(dict(gap))
        blocks = "".join(block(gap, f"缺 {gap['missing']} 人", "missing") for gap in segments)
        role_name = ROLES.get(role, role)
        lanes.append(
            f'<div class="timeline-row"><span class="staff-name">{escape(role_name)}<small>岗位缺口</small></span>'
            f'<div class="track">{blocks}</div></div>'
        )
    axis_class = "timeline full-day" if axis_end - axis_start >= 10 else "timeline"
    st.html(
        f'<div class="{axis_class}"><div class="timeline-row timeline-axis">'
        f'<span>人员 / 岗位</span><div class="axis-ticks">{ticks}</div></div>{"".join(lanes)}</div>'
    )


def show_payroll(metrics, employees, scope, store_name, *, engine=False, preview=False, historical=False):
    """Use paid time in the displayed scope, independent of weekly hours."""
    current = metrics.get("final", {})
    cost = current.get("cost")
    if cost is None:
        return

    st.subheader("历史出勤费用" if historical else "试排工资" if preview else "计划出勤工资")
    total_label = "已完成出勤合计" if historical else "试排合计" if preview else "当前班表合计"
    st.markdown(f"**{total_label} {money(cost)}**")
    if scope:
        day = scope["start_at"][:10]
        location = f"{store_name} · " if store_name else ""
        windows = "、".join(period(row) for row in scope.get("periods", [scope]))
        st.caption(f"{location}{day} · {windows} · 按时薪和计划出勤时长计算")
    with st.expander("工资怎么算"):
        st.caption("按已完成的工时与员工时薪计算。" if historical else
                   "每人小计 = 时薪 × 计薪时长。请假时段从计薪时长中扣除。")
        field = "hours_by_employee" if engine else "paid_hours_by_employee"
        hours = current.get(field)
        if hours is not None:
            rows = []
            for employee in employees:
                paid_hours = hours.get(employee["id"], 0)
                if paid_hours <= 0:
                    continue
                rate = employee["hourly_rate"]
                if engine:
                    from engine.costs import payroll
                    subtotal = payroll(rate, timedelta(hours=paid_hours))
                else:
                    subtotal = rate * paid_hours
                rows.append((employee["name"], f"{money(rate)}/小时", f"{paid_hours:g} 小时", money(subtotal)))
            if rows:
                st.html(table(("员工", "时薪", "计薪时长", "小计"), rows, "payroll-table"))
            else:
                st.write("这个时段暂无计薪班次。")
        if historical:
            return
        st.html(table(("排班阶段", "计划出勤工资"), [
            ("试排后" if preview and stage == "final" else label, money(metrics[stage]["cost"]))
            for stage, label in STAGES if "cost" in metrics.get(stage, {})
        ], "payroll-table"))
        difference = metrics.get("change_from_original")
        if difference:
            direction = "多" if difference > 0 else "少"
            st.caption(f"比请假前{direction} {money(abs(difference))}")


def order_content(order, names):
    metrics = order.get("metrics", {})
    costs = table(("排班阶段", "计划成本"), [
        (label, money(metrics.get(stage, {}).get("cost"))) for stage, label in STAGES
    ])
    hours = [metrics.get(stage, {}).get("hours_by_employee", {}) for stage, _ in STAGES]
    employee_ids = sorted(set().union(*hours))
    hours_rows = []
    for employee_id in employee_ids:
        values = [stage.get(employee_id) for stage in hours]
        if len(set(values)) > 1:
            hours_rows.append((names.get(employee_id, employee_id),
                               *[value if value is not None else "—" for value in values]))
    hours_table = table(("员工", *(label for _, label in STAGES)), hours_rows)
    schedules = []
    for field, title in (("original_schedule", "调整前班次"), ("final_schedule", "调整后班次")):
        schedules.append(f"<h3>{title}</h3>" + table(("员工", "岗位", "时段"), [
            (names.get(row["employee_id"], row["employee_id"]), ROLES.get(row["role"], row["role"]), period(row))
            for row in order.get(field, [])
        ]))
    in_cents = "ranking_cents" in order
    ranked = order.get("ranking_cents") if in_cents else order.get("ranking", [])
    ranking = table(("顺位", "候选人", "补班成本", "补班前工时"), [
        (index, names.get(row["employee"], row["employee"]),
         money(row["cost"] if in_cents else 100 * row["cost"]), row["weekly_hours"])
        for index, row in enumerate(ranked, 1)
    ])
    exclusions = table(("员工", "排除依据"), [
        (names.get(row["employee"], row["employee"]), "，".join(row["reasons"]))
        for row in order.get("exclusions", [])
    ])
    logs = table(("时间", "操作"), [(row.get("time", ""), row["message"]) for row in order.get("logs", [])])
    agent_trace = order.get("agent_trace", [])
    agent_details = ""
    if agent_trace:
        agent_details = "<h3>智能体调整依据与执行结果</h3>" + table(("工具", "执行摘要"), [
            (row["tool"], row["summary"]) for row in agent_trace
        ])
    return (
        f"<p>事件 {escape(order['event_id'])}　规则 {escape(order.get('rule_version', '—'))}</p>"
        f"{costs}<p>补位增加 {money(metrics.get('replacement_increment'))}　"
        f"相对原计划 {money(metrics.get('change_from_original'))}</p>"
        f"<h3>有变化的员工工时（小时）</h3>{hours_table}{''.join(schedules)}"
        f"<h3>候选顺序</h3>{ranking}<h3>排除依据</h3>{exclusions}<h3>操作日志</h3>{logs}{agent_details}"
    )


def show_employee_work(employee_id, day, data, state=None):
    if state is None:
        shifts = data.get("schedule", [])
        hours = (data.get("metrics") or {}).get("final", {}).get("hours_by_employee", {}).get(employee_id)
    else:
        from engine.api import calculate_weekly_hours
        from engine.hours import ACTIVE_SHIFT_STATUSES

        shifts = [row for row in state["shifts"] if row["status"] in ACTIVE_SHIFT_STATUSES]
        day_value = calendar_date.fromisoformat(day)
        monday = (day_value - timedelta(days=day_value.weekday())).isoformat()
        hours = calculate_weekly_hours(state, employee_id).get(monday, {}).get("total_hours", 0)
    periods = sorted({period(row) for row in shifts if row["employee_id"] == employee_id
                      and row["start_at"].startswith(day)})
    day_text = "当天班段 " + "、".join(periods) if periods else "当天无排班"
    st.caption(f"{day_text} · 本周累计 {hours:g} 小时" if hours is not None else day_text)


def submit_manual_leave(client, version, day, employee, range_key):
    start, end = st.session_state[range_key]
    if end <= start:
        st.session_state.feedback = dict(ok=False, message="结束时间要晚于开始时间。", questions=[])
        return
    save_action_result(client.submit_leave_event, version, dict(
        context={"coverage_planning": st.session_state.get(f"coverage_planning_{day}", False)},
        employee_id=employee,
        start_at=start.replace(tzinfo=TZ).isoformat(),
        end_at=end.replace(tzinfo=TZ).isoformat(),
        reason=st.session_state[f"leave_reason_{day}"],
    ))


def preview_natural_leave(data, day, version, mock=False):
    message = st.session_state.get(f"leave_message_{day}", "").strip()
    context = dict(employees=[{"id": row["id"], "name": row["name"]}
                              for row in data.get("employees", [])
                              if row.get("store_id") == data.get("manager_store_id")],
                   today=datetime.now(TZ).date().isoformat(), allow_minutes=not mock,
                   disable_model=mock)
    model_response = None
    intent = None
    model_status = "未配置模型，使用本地规则解析"
    model = None if st.session_state.get(f"leave_unavailable_{day}", False) else get_default_model_client()
    if model and message:
        try:
            intent = model.understand_leave_event(message, context)
            intent["source"] = "model"
            model_response = intent
            context["model_client"] = lambda _message, _context: intent
            context["model_required"] = True
            model_status = f"模型已响应：{model.config.model}"
        except Exception as error:
            model_status = f"模型调用失败（{type(error).__name__}），使用本地规则解析"
    elif st.session_state.get(f"leave_unavailable_{day}", False):
        model_status = "模拟模型不可用，使用本地规则解析"
    parsed = parse_leave_message(message, context)
    if not parsed["ok"] and parsed["code"] == "NEEDS_INPUT" and model_response:
        proposed = parse_leave_message(model_response, context)
        employee_id = proposed.get("fields", {}).get("employee_id")
        employee = next((row for row in context["employees"] if row["id"] == employee_id), None)
        if employee and (employee["name"] in message or employee_id in message):
            parsed = proposed
    st.session_state[f"leave_preview_{day}"] = dict(
        message=message, version=version, parsed=parsed,
        model_response=model_response, model_status=model_status, intent=intent)


def leave_payload(fields):
    midnight = datetime.fromisoformat(f"{fields['date']}T00:00:00+08:00")
    return dict(employee_id=fields["employee_id"],
                start_at=(midnight + timedelta(hours=fields["start"])).isoformat(),
                end_at=(midnight + timedelta(hours=fields["end"])).isoformat(),
                reason=fields.get("reason", ""))


def confirm_natural_leave(client, version, day):
    preview = st.session_state.get(f"leave_preview_{day}")
    if (not preview or preview["version"] != version or
            preview["message"] != st.session_state.get(f"leave_message_{day}", "").strip()):
        return
    payload = leave_payload(preview["parsed"]["fields"])
    payload["context"] = {"coverage_planning": st.session_state.get(f"coverage_planning_{day}", False)}
    if preview.get("intent"):
        payload["context"]["agent_intent"] = preview["intent"]
    save_action_result(client.submit_leave_event, version, payload)
    if st.session_state.feedback["ok"]:
        st.session_state.pop(f"leave_preview_{day}", None)


def show_leave_form(client, version, data, names, day, state, *, expanded=False, employee_id=None):
    shifts = [row for row in data.get("schedule", []) if row["start_at"].startswith(day)]
    if employee_id:
        shifts = [row for row in shifts if row["employee_id"] == employee_id]
    demo_scope = data.get("demo_leave_scope", {})
    first_shift = next(
        (row for row in shifts if row["role"] == "senior"
         and row["start_at"] == demo_scope.get("start_at") and row["end_at"] == demo_scope.get("end_at")),
        shifts[0] if shifts else None
    )
    example = f"{names[first_shift['employee_id']]} {day} {period(first_shift)} 请假" if first_shift else ""
    with st.expander("登记请假", expanded=expanded):
        if not employee_id and not isinstance(client, MockClient) and not data.get("coverage_demo"):
            st.checkbox("允许按时段接力补班", key=f"coverage_planning_{day}")
        mode = "填请假单" if employee_id else st.radio("登记方式", ("填请假单", "粘贴请假消息"), horizontal=True)
        if mode == "粘贴请假消息":
            with st.form(f"natural_leave_{day}"):
                st.text_area("请假消息", key=f"leave_message_{day}",
                             placeholder=example)
                if isinstance(client, MockClient):
                    st.checkbox("模拟模型不可用", key=f"leave_unavailable_{day}")
                st.form_submit_button("解析请假消息", type="primary", width="stretch",
                                      on_click=preview_natural_leave,
                                      args=(data, day, version, isinstance(client, MockClient)))
            preview = st.session_state.get(f"leave_preview_{day}")
            if (preview and preview["version"] == version and
                    preview["message"] == st.session_state.get(f"leave_message_{day}", "").strip()):
                parsed = preview["parsed"]
                st.caption("处理日志")
                st.write(f"1. 收到消息：{preview['message']}")
                st.write(f"2. {preview['model_status']}")
                st.caption("模型核心响应" if preview["model_response"] is not None else "本地解析响应（未调用模型）")
                st.json(preview["model_response"] if preview["model_response"] is not None
                        else parsed.get("fields", {}))
                st.write(f"3. 校验结果：{parsed['message']}")
                if parsed["ok"]:
                    fields = parsed["fields"]
                    show_employee_work(fields["employee_id"], fields["date"], data, state)
                    normalized = leave_payload(fields)
                    st.caption("用于登记的 JSON")
                    st.json(normalized)
                    st.download_button("下载 JSON", json.dumps(normalized, ensure_ascii=False, indent=2),
                                       file_name="leave-request.json", mime="application/json")
                    st.info(f"请确认：{names.get(fields['employee_id'], fields['employee_id'])} "
                            f"{fields['date']} {clock(round(fields['start'] * 60))}"
                            f"–{clock(round(fields['end'] * 60))} 请假。")
                    st.button("确认请假时间并登记", type="primary", width="stretch",
                              on_click=confirm_natural_leave, args=(client, version, day))
                else:
                    for question in parsed.get("questions", []):
                        st.warning(question)
            return

        from engine.hours import merge_intervals

        staff = {}
        for row in shifts:
            times = tuple(datetime.fromisoformat(row[key]).astimezone(TZ).replace(tzinfo=None)
                          for key in ("start_at", "end_at"))
            staff.setdefault(row["employee_id"], []).append(times)
        if not staff:
            st.info("当天暂无可登记请假的班次。")
            return
        employees = list(staff)
        employee = employee_id or st.selectbox(
            "请假员工", employees, index=employees.index(first_shift["employee_id"]),
            format_func=lambda key: names.get(key, key), key=f"leave_employee_{day}")
        if not employee_id:
            show_employee_work(employee, day, data, state)
        windows = merge_intervals(staff[employee])
        if len(windows) > 1:
            bounds = st.selectbox("上班时段", windows, format_func=lambda window: (
                f"{window[0]:%H:%M}–{window[1]:%H:%M}"
            ), key=f"leave_shift_{day}_{employee}")
        else:
            bounds = windows[0]
        start, end = bounds
        step = timedelta(minutes=60 if isinstance(client, MockClient) else 30)
        if (end - start) % step:
            step = timedelta(minutes=1)
        range_key = f"leave_range_{day}_{employee}_{start.isoformat()}_{end.isoformat()}"
        with st.form(f"manual_leave_{day}"):
            st.slider("请假时段", min_value=start, max_value=end, value=bounds, step=step,
                      format="HH:mm", key=range_key,
                      help="左右两个滑块分别设置请假开始和结束时间。")
            st.text_input("请假原因（选填）", key=f"leave_reason_{day}")
            st.form_submit_button("提交请假", type="primary", width="stretch",
                                  on_click=submit_manual_leave, args=(client, version, day, employee, range_key))


def show_events(client, version, data, names, active, state):
    st.subheader("待处理事项")
    invitations = {row["event_id"]: row for row in data.get("invitations", [])
                   if row["status"] == "pending"}
    for event in active:
        event_id = event["id"]
        status = event["status"]
        st.html(f'<div class="event-anchor" id="{escape(event_anchor(event_id))}"></div>')
        event_title = f"{names.get(event['employee_id'], event['employee_id'])}请假" if event.get("employee_id") else "岗位补班"
        st.markdown(f"**{event_title} · {period(event)}**")
        if event.get("agent_review"):
            from ui.agent_panel import show_review

            with st.expander("补班顺位如何调整"):
                show_review(event["agent_review"], names, event_id)
        if not isinstance(client, MockClient):
            if st.button("重新评估候选", key="rerank_" + event_id):
                from ui.agent_panel import agent_model

                with st.status("正在读取日程、评估状态并更新顺位…") as progress:
                    results = client.refresh_agent_rankings(agent_model())
                    progress.update(label="候选评估完成", state="complete")
                st.session_state.feedback = next((row for row in results if not row["ok"]),
                    dict(ok=True, message="候选顺位已更新。", questions=[]))
                st.rerun()
        invitation = invitations.get(event_id)
        if invitation:
            employee_id = invitation["employee_id"]
            candidate = names.get(employee_id, employee_id)
            order = event.get("invitation_order", [])
            current = next((row for row in order if row["employee_id"] == employee_id), None)
            if current:
                st.markdown(f"**等候{candidate}回复 · 第 {current['rank']} 顺位**")
                st.caption(f"时薪 {money(current['hourly_rate'])}/小时 · 补这班 {money(current['cost'])}")
                if current.get("plan_reason"):
                    st.caption("推荐理由 · " + current["plan_reason"])
                skipped = [row for row in order if row["rank"] < current["rank"] and row["reasons"]]
                for row in skipped:
                    name = names.get(row["employee_id"], row["employee_id"])
                    st.text(f"第 {row['rank']} 顺位 · {name} · {money(row['hourly_rate'])}/小时")
                    st.caption("，".join(row["reasons"]))
                st.caption("已结合本周日程、休息和员工反馈更新顺位。" if event.get("agent_review") else
                           "先按岗位资格筛选，再按补班费用排序。同价时，周工时少的优先。")
            else:
                st.write(f"等候 {candidate} 回复")
            show_employee_work(employee_id, event["start_at"][:10], data, state)
            st.caption(f"以下操作用于模拟{candidate}的回复。")
            if invitation.get("assignment"):
                st.info(f"本次邀请 · {period(invitation['assignment'])}")
                st.caption(invitation.get("message", ""))
            reason_key = "reply_reason_" + invitation["id"]
            with st.form("reply_" + invitation["id"]):
                st.text_input("拒绝原因（选填）", key=reason_key)
                yes, no = st.columns(2)
                with yes:
                    st.form_submit_button("同意补班", type="primary", width="stretch",
                                          on_click=record_reply,
                                          args=(client, version, invitation["id"], employee_id, "yes", reason_key))
                with no:
                    st.form_submit_button("拒绝补班", width="stretch", on_click=record_reply,
                                          args=(client, version, invitation["id"], employee_id, "no", reason_key))
            if invitation.get("assignment") and not isinstance(client, MockClient):
                with st.expander("用自然语言回复"):
                    st.text_input("员工回复", key="employee_message_" + invitation["id"],
                                  placeholder="例如：九点之前可以，或只能补 7:30-9:00")
                    st.button("解析员工回复", key="parse_reply_" + invitation["id"],
                              on_click=preview_employee_reply, args=(invitation, version))
                    preview = st.session_state.get("employee_preview_" + invitation["id"])
                    if (preview and preview["version"] == version and preview["text"] ==
                            st.session_state.get("employee_message_" + invitation["id"])):
                        parsed = preview["parsed"]
                        st.caption(parsed["message"])
                        st.json(parsed["fields"])
                        st.button("确认并执行员工回复", key="commit_reply_" + invitation["id"],
                                  disabled=not parsed["ok"], on_click=submit_employee_reply,
                                  args=(client, version, invitation))
        if status == "pending_approval":
            st.write("当前方案需要跨店借调，请店长审批。")
            st.caption(event.get("proposal", {}).get("message", ""))
            yes, no = st.columns(2)
            yes.button("批准借调", key="approve_" + event_id, type="primary", width="stretch",
                       on_click=transfer_action, args=(client, version, event_id, "approve"))
            no.button("驳回提案", key="reject_" + event_id, width="stretch",
                      on_click=transfer_action, args=(client, version, event_id, "reject"))
        if status == "pending_transfer":
            st.write("已批准借调。请选择一位员工并确认入班。")
            st.caption(f"演示通勤规则 · 单程预留 {data.get('transfer_minutes', 0)} 分钟")
            transfer_ids = event.get("transfer_candidates", [
                e["id"] for e in data.get("employees", []) if e.get("store_id") != data.get("manager_store_id")
            ])
            if transfer_ids:
                stores = {row["id"]: row["name"] for row in data.get("stores", [])}
                employee_stores = {row["id"]: stores.get(row["store_id"], row["store_id"])
                                   for row in data.get("employees", [])}
                employee_id = st.selectbox("借调员工", transfer_ids, key="transfer_employee_" + event_id,
                                           format_func=lambda key: f"{names[key]} · {employee_stores[key]}")
                show_employee_work(employee_id, event["start_at"][:10], data, state)
                st.button("校验并确认入班", key="assign_" + event_id, type="primary", width="stretch",
                          on_click=transfer_action, args=(client, version, event_id, "assign_transfer", employee_id))
            else:
                st.warning("其他门店暂无符合条件的员工，这个班次仍有缺口。")
        if status == "unresolved":
            st.caption("这班仍缺人。")
            proposal = event.get("proposal", {})
            if proposal.get("type") == "operational_contingency":
                st.warning(proposal["message"])
                for option in proposal["options"]:
                    st.write(f"**{option['title']}** · {option['detail']}")
                option_id = st.radio("店长选择运营预案", [row["id"] for row in proposal["options"]],
                                     format_func=lambda key: next(row["title"] for row in proposal["options"] if row["id"] == key),
                                     key="contingency_" + event_id)
                if st.button("确认运营预案", key="confirm_contingency_" + event_id,
                             disabled=proposal.get("approved", False)):
                    run_action(client.approve_or_assign_transfer, version, event_id, "confirm_contingency",
                               payload={"option_id": option_id})
                if proposal.get("approved"):
                    st.caption("店长已确认预案；岗位缺口继续保留。")
        if event.get("agent_runs"):
            with st.expander("补班决策记录"):
                show_agent_details(event, names)
        decisions = event.get("decision_history", [])
        if decisions and not event.get("agent_runs"):
            with st.expander("补班决策记录"):
                for decision in reversed(decisions):
                    source = "模型综合排序" if decision["source"] == "model" else "规则排序"
                    st.markdown(f"**{source} · {decision['time']}**")
                    triggers = {"new leave": "新增请假", "candidate rejected": "候选人拒绝",
                                "acceptance revalidation failed": "确认前校验未通过",
                                "schedule changed": "排班发生变化", "manual refresh": "手动刷新"}
                    st.caption("触发原因 · " + triggers.get(decision.get("trigger"), decision.get("trigger", "刷新")))
                    st.caption(decision["reason"])
                    ordered = decision.get("candidate_ids", [])
                    baseline = decision.get("baseline_ids", [])
                    if ordered:
                        st.write("推荐顺序 · " + " → ".join(names.get(eid, eid) for eid in ordered[:5]))
                    if decision["source"] == "model":
                        st.caption("费用排序对照 · " + " → ".join(names.get(eid, eid) for eid in baseline[:5]))
                        facts = {row["employee_id"]: row for row in decision["evidence"]["candidates"]}
                        comparison = []
                        for label, employee_key in (("模型首选", ordered[0]), ("费用首选", baseline[0])):
                            item = facts[employee_key]
                            rest = item["rest_hours"]
                            comparison.append((label, names.get(employee_key, employee_key),
                                               money(item["cost_cents"]),
                                               f"{item['weekly_hours']:g} 小时",
                                               f"{rest:g} 小时" if rest is not None else "无记录",
                                               item["prior_role_shifts"]))
                        st.html(table(("方案", "员工", "补班费用", "本周工时", "班前休息", "同岗位历史班次"),
                                      comparison, "payroll-table"))
                        for row in decision.get("model_response", {}).get("ranking", [])[:5]:
                            st.caption(f"{names.get(row['employee_id'], row['employee_id'])} · {row['reason']}")
                    elif decision.get("model_error"):
                        st.caption("模型调用或响应无效，已采用规则排序")
                    evidence = decision.get("evidence", {})
                    if evidence:
                        with st.expander("查看决策输入"):
                            st.json(evidence)
        with st.expander("谁能补班，谁来不了"):
            order = event.get("invitation_order", [])
            if order:
                rows = []
                for row in order:
                    employee = row["employee_id"]
                    status_text = "，".join(row["reasons"])
                    if invitation and invitation["employee_id"] == employee:
                        status_text = "已发出邀请，等回复"
                    rows.append((row["rank"], names.get(employee, employee),
                                 money(row["cost"]), status_text or "可邀请"))
                st.html(table(("顺位", "员工", "补班费用", "当前情况"), rows, "payroll-table"))
            else:
                for row in event.get("ranking", []):
                    eid = row.get("employee_id") or row["employee"]
                    cost = row["cost"] if "employee_id" in row else 100 * row["cost"]
                    st.write(f"{names.get(eid, eid)} · {money(cost)}")
            for row in event.get("exclusions", []):
                st.caption(f"{names.get(row['employee'], row['employee'])} · {'，'.join(row['reasons'])}")


def show_reports(data, names):
    st.subheader("排班变更单")
    orders = data.get("change_orders", [])
    if not orders:
        st.write("补班确认后可下载变更单。")
        return
    events = {row["id"]: row for row in data.get("events", [])}

    def order_label(event_id):
        event = events.get(event_id)
        if not event:
            return event_id
        employee = names.get(event["employee_id"], event["employee_id"])
        day = event["start_at"][:10]
        return f"{employee}请假 · {day} {period(event)}"

    event_id = st.selectbox("选择请假记录", [row["event_id"] for row in orders], format_func=order_label)
    order = next(row for row in orders if row["event_id"] == event_id)
    show_order(order, names, "reports")


def show_order(order, names, location):
    event_id = order["event_id"]
    body = order_content(order, names)
    st.html(f'<div class="order-detail">{body}</div>')
    document = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>排班变更单</title>'
        '<style>body{font:16px/1.55 system-ui,sans-serif;margin:2em auto;padding:0 1em;max-width:58em}'
        'table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #d1d6d4;'
        'text-align:left;padding:.45em .6em}</style><h1>排班变更单</h1>' + body + '</html>'
    )
    st.download_button("下载变更单", document, f"排班变更单-{event_id}.html",
                       mime="text/html", type="primary", on_click="ignore",
                       key=f"download_{location}_{event_id}")


def show_replay(data, names, current_day):
    events = data.get("replay_events", data.get("events", []))
    if not events:
        st.write("登记请假后可回放处理过程。")
        return

    selected_day = st.date_input("按排班日期查找", calendar_date.fromisoformat(current_day),
                                 key=f"replay_day_{current_day}")
    day = selected_day.isoformat()
    events = [event for event in events
              if event.get("start_at") and event["start_at"][:10] <= day
              and (day == event["start_at"][:10] or (event.get("end_at") and
                   event["end_at"][0:19] > f"{day}T00:00:00"))]
    if not events:
        st.write("这一天没有请假事件。")
        return

    st.caption(f"{len(events)} 条请假记录")
    history = data.get("history", [])
    logs = data.get("logs", [])
    for event in sorted(events, key=lambda row: (row["start_at"], row["id"])):
        event_id = event["id"]
        name = names.get(event["employee_id"], event["employee_id"])
        status = STATES.get(event["status"], event["status"])
        with st.expander(f"{name}请假 · {period(event)} · {status}"):
            if event.get("reason"):
                st.write("请假原因 · " + event["reason"])
            event_logs = [row for row in logs if row.get("event_id") == event_id]
            for row in event_logs:
                st.html(
                    f'<div class="replay-step"><time>{escape(time_of(row.get("time")))}</time>'
                    f'<span>{escape(row["message"])}</span></div>'
                )
            snapshots = {row["version"]: row for row in history
                         if event_id in row.get("event_ids", [])}
            if snapshots:
                versions = list(reversed(snapshots))
                version = st.selectbox(
                    "查看当时班表", versions, key=f"replay_{event_id}",
                    format_func=lambda key: snapshots[key]["description"],
                )
                snapshot = snapshots[version]
                timeline(snapshot["schedule"], snapshot["gaps"], names, day)


def show_engine_preview(client, selected_day, version):
    from engine.api import detect_gaps, find_candidates
    from engine.coverage import active_leaves, effective_shifts
    from ui.engine_preview import display_period, preview_candidate, summarize, violation_text

    try:
        state = client.get_preview_state(displayed_version=version)
    except StoreUnavailable as error:
        st.warning(str(error))
        return
    gaps = detect_gaps(state)
    names = {employee["id"]: employee["name"] for employee in state["employees"]}
    stores = {store["id"]: store["name"] for store in state["stores"]}
    st.caption("根据当前排班试算补班人选和费用。")
    hours_scope = state["snapshots"]["scope"]
    home = hours_scope["store_id"]
    store_column, date_column = st.columns(2)
    store = store_column.selectbox("门店", list(stores), index=list(stores).index(home), format_func=stores.get)
    days = sorted({row["start_at"][:10] for row in state["rules"]["coverage_requirements"] + state["shifts"]
                   if row["store_id"] == store})
    if not days:
        st.info("该门店暂无排班。")
        return
    date = date_column.selectbox("排班日期", days, index=days.index(selected_day) if selected_day in days else 0,
                                 key=f"preview_date_{store}_{selected_day}")
    day_start = datetime.fromisoformat(f"{date}T00:00:00").replace(tzinfo=TZ)
    scope = dict(store_id=store, start_at=day_start.isoformat(),
                 end_at=(day_start + timedelta(days=1)).isoformat())
    state["snapshots"]["scope"] = scope
    day_gaps = [row for row in gaps if row["store_id"] == store and row["start_at"].startswith(date)]
    preview = None
    if day_gaps:
        st.markdown("**哪一班需要补人**")
        selected = st.selectbox(
            "选择缺人的岗位", range(len(day_gaps)),
            format_func=lambda idx: (
                f"{display_period(day_gaps[idx])} · {ROLES.get(day_gaps[idx]['role'], day_gaps[idx]['role'])}"
                f" · 缺 {day_gaps[idx]['missing']} 人"
            )
        )
        ranking = find_candidates(state, day_gaps[selected])
        choices = {row["employee_id"]: row for row in ranking["candidates"]}
        if choices:
            candidate_id = st.selectbox(
                "选择补班员工", list(choices),
                format_func=lambda eid: names[eid],
            )
            candidate = choices[candidate_id]
            st.caption(f"补这班需 {money(candidate['cost'])}")
            show_employee_work(candidate_id, date, {}, state)
            if st.checkbox("预览班表和费用", key=f"engine_preview_{store}_{date}_{selected}_{candidate_id}"):
                preview, violations = preview_candidate(state, candidate)
                for violation in violations:
                    st.warning(violation_text(violation))
        else:
            st.info("本店暂无合规候选。")
        with st.expander("谁不能补班，为什么"):
            rows = [(names[item["employee_id"]], "，".join(map(violation_text, item["violations"])))
                    for item in ranking["excluded"]
                    if all(v["code"] != "OTHER_STORE" for v in item["violations"])]
            if rows:
                st.html(table(("员工", "不能补班的原因"), rows, "cost-strip"))
            else:
                st.write("本店员工均符合这个班次的要求。")

    remaining, metrics = summarize(preview or state)
    displayed_gaps = [row for row in remaining if row["store_id"] == store and row["start_at"].startswith(date)]
    displayed_state = preview or state
    schedule = effective_shifts(displayed_state["shifts"], active_leaves(displayed_state))
    schedule = [dict(row, **{key: datetime.fromisoformat(row[key]).astimezone(TZ).isoformat()
                            for key in ("start_at", "end_at")})
                for row in schedule if row["store_id"] == store]
    if preview:
        st.success(f"{names[preview['shifts'][-1]['employee_id']]}可以补这个班 · 试排预览")
    coverage = "仍有班次缺人" if displayed_gaps else "当日岗位已覆盖"
    st.subheader("试排后的班表" if preview else "当前班表")
    st.caption(coverage)
    timeline(schedule, displayed_gaps, names, date)
    show_payroll(metrics, state["employees"], None, stores[store], engine=True, preview=bool(preview))


def navigate(page):
    st.session_state.workspace_page = page


def show_recent_records(data):
    logs = data.get("logs", [])
    if not logs:
        return
    with st.expander("最近处理记录"):
        for row in reversed(logs[-4:]):
            st.html(
                f'<div class="replay-step"><time>{escape(time_of(row.get("time")))}</time>'
                f'<span>{escape(row["message"])}</span></div>'
            )
        st.button("打开事件回放", on_click=navigate, args=("事件回放",))


def show_directory(data, store_id, date):
    employees = [row for row in data.get("employees", [])
                 if not store_id or row.get("store_id") == store_id]
    st.subheader("员工名册")
    if not employees:
        st.info("当前门店暂无员工资料。")
        return

    name_col, type_col = st.columns(2)
    query = name_col.text_input("搜索姓名或工号").strip().casefold()
    types = list(dict.fromkeys(row.get("employment_type", "") for row in employees))
    selected_type = type_col.selectbox(
        "用工类型", [None, *types],
        format_func=lambda value: "全部类型" if value is None else EMPLOYMENT_TYPES.get(value, value or "未登记"),
    )
    visible = [row for row in employees
               if (selected_type is None or row.get("employment_type", "") == selected_type)
               and (not query or query in row["name"].casefold() or query in row["id"].casefold())]
    st.caption(f"显示 {len(visible)} / {len(employees)} 位员工")
    if not visible:
        st.write("没有匹配的员工，请换个关键词或用工类型。")
        return

    shifts_by_employee = {}
    for shift in data.get("schedule", []):
        if shift["start_at"].startswith(date):
            shifts_by_employee.setdefault(shift["employee_id"], []).append(shift)
    for employee in visible:
        employee_id = employee["id"]
        employment = employee.get("employment_type", "")
        employment_label = EMPLOYMENT_TYPES.get(employment, employment or "未登记")
        with st.expander(f"{employee['name']} · {employment_label} · {employee_id}"):
            rate = employee.get("hourly_rate")
            if rate is not None:
                st.write(f"时薪 {money(rate)}/小时")
            qualifications = [SKILLS.get(skill, skill) for skill in employee.get("skills", [])]
            if "senior_barista" in employee.get("certifications", []):
                qualifications.append("持证咖啡师")
            if qualifications:
                st.write("技能与资格 · " + "、".join(qualifications))
            shifts = shifts_by_employee.get(employee_id, [])
            if shifts:
                for shift in shifts:
                    role = ROLES.get(shift["role"], shift["role"])
                    st.caption(f"{period(shift)} · {role}")
            else:
                st.caption("当天暂无排班。")


def show_employee_account_management(client, data):
    stores = {row["id"]: row["name"] for row in data["stores"]}
    employees = {row["id"]: f"{row['name']} · {row['id']} · {stores.get(row['store_id'], row['store_id'])}"
                 for row in data["employees"]}
    with st.expander("员工账号管理"):
        employee_id = st.selectbox("选择员工", employees, format_func=employees.get, index=None,
                                   placeholder="搜索姓名、工号或门店")
        if employee_id is None:
            return
        try:
            active = bool(client.get_employee_credential(employee_id))
            st.caption("登录状态：已开通" if active else "登录状态：未开通或已停用")
            action = st.radio("账号操作", ("重置密码", "停用账号") if active else ("开通账号",),
                              horizontal=True, key=f"account_action_{employee_id}")

            with st.form(f"employee_account_{employee_id}_{action}", clear_on_submit=True):
                if action == "停用账号":
                    confirmed = st.checkbox("确认停用该员工的网页登录")
                else:
                    password = st.text_input("新密码", type="password", max_chars=128)
                    repeated = st.text_input("确认新密码", type="password", max_chars=128)
                submitted = st.form_submit_button(action, type="primary")
            if not submitted:
                return
            if action == "停用账号":
                if not confirmed:
                    st.warning("请勾选确认后再停用。")
                    return
                encoded = None
            else:
                if len(password) < 8 or repeated != password:
                    st.error("新密码至少 8 位，两次输入须一致。")
                    return
                encoded = password_hash(password)
            if not client.set_employee_credential(employee_id, encoded):
                st.error("当前员工档案或账号已变化，请刷新后重试。")
                return
            st.session_state.employee_account_notice = f"{employees[employee_id]} · 已{action}"
            st.rerun()
        except StoreUnavailable as error:
            st.error(str(error))


def login_team(password):
    expected = sha256(password.encode()).digest()
    entered = st.session_state.get("team_password_input", "")
    if compare_digest(sha256(entered.encode()).digest(), expected):
        st.session_state.team_access = expected
        st.session_state.pop("team_login_error", None)
    else:
        st.session_state.team_login_error = True


def legacy_employee_credentials():
    raw = _setting("SHIXUN_EMPLOYEE_PASSWORDS") or "{}"
    accounts = json.loads(raw) if isinstance(raw, str) else dict(raw)
    if not isinstance(accounts, dict) or any(not isinstance(value, str) for value in accounts.values()):
        raise ValueError("员工账号配置格式有误。")
    return accounts


def login_employee(client):
    employee_id = st.session_state.get("employee_id_input", "").strip()
    entered = st.session_state.get("employee_password_input", "")
    st.session_state.pop("employee_login_error", None)
    try:
        credential = (client.get_employee_credential(employee_id) if client is not None
                      else demo_credential(employee_id)) if employee_id else None
    except StoreUnavailable as error:
        st.session_state.employee_login_error = str(error)
        return
    if credential and verify_password(entered, credential):
        st.session_state.employee_access = (employee_id, sha256(credential.encode()).digest())
    else:
        st.session_state.employee_login_error = "工号或密码不正确。"


def logout():
    for key in list(st.session_state):
        if key not in ("selected_agent_model", "agent_models", "agent_catalog_key"):
            del st.session_state[key]


def show_manager_entry(team_password=None, client=None):
    with st.container(key="manager_entry"):
        st.title("门店排班")
        st.write("安排好每一班，也照顾好每一个人。")
        from ui.agent_panel import show_model_selector

        show_model_selector()
        manager, employee = st.columns(2, gap="large")
        with manager, st.container(border=True):
            st.subheader("店长通道")
            st.write("查看门店班表，处理请假与补班。")
            if team_password is None:
                if st.button("以演示店长登录", type="primary", width="stretch"):
                    st.session_state.manager_demo = True
                    st.rerun()
            else:
                with st.form("team_login", clear_on_submit=True):
                    st.text_input("团队访问口令", type="password", key="team_password_input")
                    st.form_submit_button("进入共享工作台", type="primary", width="stretch",
                                          on_click=login_team, args=(team_password,))
                if st.session_state.get("team_login_error"):
                    st.error("访问口令不正确。")
        with employee, st.container(border=True):
            st.subheader("员工通道")
            st.write("查看自己的班表，安排请假。")
            with st.form("employee_login", clear_on_submit=True):
                st.text_input("员工工号", key="employee_id_input")
                st.text_input("员工密码", type="password", key="employee_password_input")
                st.form_submit_button("进入员工工作台", type="primary", width="stretch",
                                      on_click=login_employee, args=(client,))
            if st.session_state.get("employee_login_error"):
                st.error(st.session_state.employee_login_error)
            if client is not None:
                st.caption("员工账号由店长在「员工名册 → 员工账号管理」开通。")
            else:
                with st.expander("查看演示账号"):
                    st.caption("密码为工号加 -2026，例如 E1 的密码是 E1-2026。")
                    st.write("林小满 · E1　周拿铁 · E2")


def show_employee_workspace(client, response, employee_id, *, fingerprint=None):
    actions = EmployeeClient(client, employee_id, fingerprint=fingerprint)
    data, version = response["data"], response["version"]
    employee = next((row for row in data["employees"] if row["id"] == employee_id), None)
    if employee is None:
        logout()
        st.error("该员工账号当前不可用，请重新登录。")
        st.button("返回登录")
        return
    state = None if isinstance(client, MockClient) else client.get_preview_state(displayed_version=version)
    schedule = data["schedule"] if state is None else state["shifts"]
    completed = data.get("historical_schedule", []) if state is None else state.get("historical_schedule", [])
    own_history = [row for row in completed if row["employee_id"] == employee_id]
    own_shifts = [row for row in schedule if row["employee_id"] == employee_id
                  and row.get("status", "scheduled") in ("scheduled", "confirmed", "in_progress")]
    days = tuple(sorted(set(data.get("schedule_dates", []))
                        | {row["start_at"][:10] for row in own_shifts}))
    if not days:
        days = (data.get("demo_date", DATE),)
    default_day = data.get("demo_date", days[0])
    day = st.session_state.get("schedule_day", default_day)
    if day not in days:
        day = days[0]
    store_name = next((row["name"] for row in data.get("stores", [])
                       if row["id"] == employee["store_id"]), employee["store_id"])
    with st.sidebar:
        st.markdown(f"**{employee['name']}**")
        st.caption(f"{store_name} · {employee_id}")
        from ui.agent_panel import show_model_selector

        show_model_selector("employee")
        st.button("退出登录", width="stretch", on_click=logout)
        st.button("刷新班表", width="stretch")
    days, day = select_roster_week(days, day, "employee_roster_week")
    historical = data.get("payroll_by_date", {}).get(day, {}).get("historical", False)
    st.title(f"{employee['name']}的工作台")
    st.caption(f"{store_name} · {day_label(day)}")
    show_feedback()
    if state is not None:
        from ui.agent_panel import employee_invitations

        employee_invitations(actions, state, employee_id, save_action_result)
    st.subheader("我的一周班表")
    scopes = {day: {"scope": row["scope"]} for day, row in data.get("payroll_by_date", {}).items()
              if row.get("scope")}
    personal = dict(data, employees=[employee], schedule=own_shifts, historical_schedule=own_history,
                    gaps=[], payroll_by_date=scopes)
    show_week_chart(personal, days, None)
    show_week_selector(days, day)
    if historical:
        st.caption("该日显示已完成出勤，只读。")
    else:
        show_employee_work(employee_id, day, personal, state)
    if state is not None:
        from engine.api import calculate_weekly_hours

        selected_date = calendar_date.fromisoformat(day)
        monday = (selected_date - timedelta(days=selected_date.weekday())).isoformat()
        hours = calculate_weekly_hours(state, employee_id).get(monday, {})
        st.caption(f"已完成 {hours.get('completed_hours', 0):g} 小时 · "
                   f"当前排班 {hours.get('scheduled_hours', 0):g} 小时。班表金额按计划出勤和时薪计算。")
    if not historical:
        leave_mode = st.radio("请假方式", ("填写请假单", "用一句话请假"), horizontal=True) if state is not None else "填写请假单"
        if leave_mode == "用一句话请假":
            from ui.agent_panel import employee_leave_chat

            employee_leave_chat(actions, state, employee_id, day, save_action_result)
        else:
            show_leave_form(actions, version, personal,
                            {employee_id: employee["name"]}, day, state, expanded=True, employee_id=employee_id)
        if state is not None:
            from ui.agent_panel import employee_checkin

            employee_checkin(actions, state, employee_id, day, save_action_result)
    st.subheader("我的请假记录")
    events = [event for event in data.get("events", []) if event["employee_id"] == employee_id]
    if not events:
        st.caption("暂无请假记录。")
    for event in reversed(events):
        label = f"{event['start_at'][:10]} · {period(event)} · {STATES.get(event['status'], event['status'])}"
        with st.expander(label):
            st.write(event.get("reason") or "未填写原因")
            st.caption("请假已登记，补班进度与店长工作台同步。")


@st.fragment(run_every="8s")
def sync_workspace(client, displayed_version, invitations, first_poll_at):
    if monotonic() < first_poll_at:
        return
    try:
        if client.get_revision() != displayed_version:
            st.rerun()
        now = datetime.now(TZ)
        for invitation in invitations:
            if invitation.get("status") != "pending" or not invitation.get("expires_at"):
                continue
            expires = datetime.fromisoformat(invitation["expires_at"])
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=TZ)
            if expires < now:
                save_action_result(client.expire_invitations, displayed_version)
                st.rerun()
    except StoreUnavailable:
        st.caption("共享连接暂不可用，正在等待重新连接。")


def day_label(value, *, short=False):
    day = calendar_date.fromisoformat(value)
    weekday = "一二三四五六日"[day.weekday()]
    if short:
        return f"周{weekday} · {day.month}/{day.day}"
    return f"{day.year}年{day.month}月{day.day}日 周{weekday}"


def open_schedule():
    st.session_state.show_schedule = True


def close_schedule():
    st.session_state.show_schedule = False


def switch_schedule_day():
    st.session_state.schedule_day = st.session_state.roster_date
    st.session_state.pop("feedback", None)


def select_roster_week(days, selected_day, key):
    weeks = {}
    for day in days:
        date = calendar_date.fromisoformat(day)
        monday = (date - timedelta(days=date.weekday())).isoformat()
        weeks.setdefault(monday, []).append(day)
    if len(weeks) < 2:
        return days, selected_day
    keys = list(weeks)
    current = next((week for week, dates in weeks.items() if selected_day in dates), keys[0])
    week = st.selectbox("班表周次", keys, index=keys.index(current), key=key,
                        format_func=lambda value: f"{value} 起")
    selected = tuple(weeks[week])
    if selected_day not in selected:
        selected_day = selected[0]
        st.session_state.schedule_day = selected_day
        st.session_state.pop("roster_date", None)
    return selected, selected_day


def show_week_selector(days, selected_day):
    with st.container(key="week_picker"):
        st.radio(
            "一周排班日期", days, index=days.index(selected_day), key="roster_date",
            format_func=lambda value: day_label(value, short=True),
            horizontal=True, label_visibility="collapsed", on_change=switch_schedule_day,
        )


def show_schedule(data, client, version, names, day, active, store_name):
    if data.get("historical_day"):
        st.subheader("历史出勤")
        st.caption("由已完成工时恢复。当天没有可编辑的计划班次。")
        timeline(data.get("historical_schedule", []), [], names, day)
        if data.get("metrics"):
            show_payroll(data["metrics"], data.get("employees", []), None, store_name,
                         engine=True, historical=True)
        return
    shifts = data.get("schedule", [])
    gaps = [gap for gap in data.get("gaps", []) if gap["start_at"].startswith(day)]
    has_shifts = any(row["start_at"].startswith(day) for row in shifts)
    if gaps:
        message = "当天还有班次缺人"
        next_step = "从班表缺口可跳到对应事项。" if active else "在班表上查看缺人的时段和岗位。"
    else:
        message = "当天班次已排齐" if has_shifts else "当天暂无排班"
        next_step = ""
    tone = "attention" if gaps else "ready"
    detail = f"<span>{next_step}</span>" if next_step else ""
    st.html(f'<div class="day-status {tone}"><strong>{message}</strong>{detail}</div>')

    scope = data.get("payroll_scope") or {}
    periods = scope.get("periods", ())
    schedule, tasks = st.columns([1.65, 1], gap="large")
    with schedule:
        st.subheader("班次时间轴")
        if periods:
            st.caption(f"营业时段 · {period(scope)}")
        timeline(shifts, gaps, names, day, active, periods=periods)
        metrics = data.get("metrics")
        if metrics:
            show_payroll(metrics, data.get("employees", []), scope, store_name,
                         engine=not isinstance(client, MockClient))
    with tasks:
        try:
            state = None if isinstance(client, MockClient) else client.get_preview_state(displayed_version=version)
        except StoreUnavailable as error:
            st.warning(str(error))
            return
        if active:
            show_events(client, version, data, names, active, state)
        show_leave_form(client, version, data, names, day, state, expanded=not active)
        event_ids = {row["id"]: row for row in data.get("events", [])
                     if row["start_at"].startswith(day)}
        latest = next((order for order in reversed(data.get("change_orders", []))
                       if order["event_id"] in event_ids), None)
        if latest:
            event = event_ids[latest["event_id"]]
            label = f"{names.get(event['employee_id'], event['employee_id'])}请假"
            with st.expander(f"查看变更单 · {label}"):
                show_order(latest, names, "dashboard")
    show_candidate_reasons(data, names, (day,), "day")


def show_week_chart(data, days, store_id):
    schedule = [row for row in data.get("schedule", []) + data.get("historical_schedule", [])
                if row["start_at"][:10] in days and (not store_id or row.get("store_id") == store_id)]
    gaps = [row for row in data.get("gaps", []) if row["start_at"][:10] in days
            and (not store_id or row.get("store_id") == store_id)]
    payroll = data.get("payroll_by_date", {})
    intervals = schedule + gaps + [payroll[day]["scope"] for day in days
                                   if payroll.get(day, {}).get("scope")]
    if any(row.get("role") == "historical_work" for row in schedule):
        st.caption("过去日期显示已完成出勤。未来日期显示计划班次。")
    if not intervals:
        st.info("这周暂无班表。")
        return

    # Within each day, use the same hour scale so shift lengths can be compared.
    def minute_of(value, day):
        time = datetime.fromisoformat(value)
        offset = (time.date() - calendar_date.fromisoformat(day)).days
        return offset * 1440 + time.hour * 60 + time.minute

    start_hour = min(minute_of(row["start_at"], row["start_at"][:10]) for row in intervals) // 60
    end_hour = max(
        (minute_of(row["end_at"], row["start_at"][:10]) + 59) // 60 for row in intervals
    )
    span = max((end_hour - start_hour) * 60, 60)

    def track(rows, day, *, shortage=False):
        bars, labels = [], []
        for row in sorted(rows, key=lambda item: item["start_at"]):
            start = minute_of(row["start_at"], day) - start_hour * 60
            duration = minute_of(row["end_at"], day) - start_hour * 60 - start
            if shortage:
                role = ROLES.get(row["role"], row["role"])
                label = f"{period(row)} · {role}缺 {row['missing']} 人"
                kind = "shortage"
            else:
                replacement = row["id"].startswith(("replacement-", "transfer-"))
                label = period(row) + (" · 补班" if replacement else "")
                kind = "cover" if replacement else "assigned"
            bars.append(
                f'<i class="weekly-bar {kind}" style="left:{100 * start / span:.3f}%;'
                f'width:{100 * duration / span:.3f}%" title="{escape(label)}"></i>'
            )
            labels.append(f"<span>{escape(label)}</span>")
        detail = "".join(labels) if labels else "—"
        return (f'<div class="weekly-track" aria-hidden="true">{"".join(bars)}</div>'
                f'<div class="weekly-times">{detail}</div>')

    shifts_by_day = {day: {} for day in days}
    for row in schedule:
        day = row["start_at"][:10]
        if day in shifts_by_day:
            shifts_by_day[day].setdefault(row["employee_id"], []).append(row)
    employees = {row["id"]: row for row in data.get("employees", [])}
    employee_ids = dict.fromkeys(eid for day in days for eid in shifts_by_day[day])
    daily_hours = dict.fromkeys(days, 0)
    daily_costs = dict.fromkeys(days, 0)
    rows = []
    employee_order = dict.fromkeys([*employees, *employee_ids])
    for eid in employee_order:
        if eid not in employee_ids:
            continue
        employee = employees.get(eid, {})
        rate = employee.get("hourly_rate")
        total_hours = 0
        cells = []
        for day in days:
            shifts = shifts_by_day[day].get(eid, [])
            hours = sum(
                (minute_of(row["end_at"], day) - minute_of(row["start_at"], day)) / 60
                for row in shifts
            )
            daily_hours[day] += hours
            if hours and rate is None:
                daily_costs[day] = None
            elif daily_costs[day] is not None:
                daily_costs[day] += round(hours * (rate or 0))
            total_hours += hours
            cells.append(f"<td>{track(shifts, day)}</td>")
        total_cost = money(round(total_hours * rate)) if rate is not None else "—"
        rows.append(
            f'<tr><th scope="row">{escape(employee.get("name", eid))}</th>{"".join(cells)}'
            f'<td class="weekly-total"><strong>{total_hours:g} 小时</strong><span>{total_cost}</span></td></tr>'
        )

    if gaps:
        gap_cells = []
        for day in days:
            segments = []
            day_gaps = sorted(
                (row for row in gaps if row["start_at"].startswith(day)),
                key=lambda row: (row["role"], row["start_at"])
            )
            for row in day_gaps:
                if (segments and segments[-1]["role"] == row["role"]
                        and segments[-1]["missing"] == row["missing"]
                        and segments[-1]["end_at"] == row["start_at"]):
                    segments[-1]["end_at"] = row["end_at"]
                else:
                    segments.append(dict(row))
            gap_cells.append(f"<td>{track(segments, day, shortage=True)}</td>")
        rows.append(f'<tr><th scope="row">岗位缺口</th>{"".join(gap_cells)}<td>—</td></tr>')

    ticks = sorted({start_hour, (start_hour + end_hour) // 2, end_hour})
    axis = "".join(
        f'<span style="--tick:{100 * (hour - start_hour) * 60 / span:.3f}%">{hour % 24:02d}:00</span>'
        for hour in ticks
    )
    columns = "".join(
        f'<th scope="col"><strong>{day_label(day, short=True)}</strong>'
        f'<div class="weekly-axis">{axis}</div></th>' for day in days
    )
    for day in days:
        reported_cost = payroll.get(day, {}).get("metrics", {}).get("final", {}).get("cost")
        if reported_cost is not None:
            daily_costs[day] = reported_cost
    totals = "".join(
        f"<td><strong>{daily_hours[day]:g} 小时</strong><span>{money(daily_costs[day])}</span></td>"
        for day in days
    )
    week_cost = sum(daily_costs.values()) if all(value is not None for value in daily_costs.values()) else None
    total_label = "本周合计" if len(days) == 7 else "所列日期合计"
    if len(days) < 7:
        st.caption(f"当前场景提供 {len(days)} 天计划排班。")
    st.html(
        '<div class="weekly-scroll" tabindex="0" role="region" aria-label="一周排班时间轴">'
        '<table class="weekly-chart" aria-label="一周班次、排班工时和计划出勤工资">'
        '<thead><tr><th scope="col">员工</th>'
        f'{columns}<th scope="col">{total_label}</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody><tfoot><tr><th scope="row">工时 / 工资</th>{totals}'
        f'<td class="weekly-total"><strong>{sum(daily_hours.values()):g} 小时</strong>'
        f'<span>{money(week_cost)}</span></td></tr></tfoot></table></div>'
    )


def show_feedback():
    feedback = st.session_state.get("feedback")
    if feedback and feedback.get("message"):
        if feedback["ok"]:
            st.html(f'<div class="feedback-success" role="status">{escape(feedback["message"])}</div>')
        else:
            st.warning(feedback["message"])
            for question in feedback["questions"]:
                st.write(question)


def main():
    st.set_page_config(page_title="门店排班", layout="wide", initial_sidebar_state="auto")
    st.html(f"<style>{STYLE_PATH.read_text(encoding='utf-8')}</style>")
    database_url = _setting("SHIXUN_DATABASE_URL")
    sqlite_path = _setting("SHIXUN_SQLITE_PATH")
    is_shared = bool(database_url or sqlite_path)
    password = _setting("SHIXUN_TEAM_PASSWORD") if is_shared else None
    if is_shared and (not isinstance(password, str) or not password.strip()):
        st.error("共享工作台需要配置团队访问口令。")
        return
    employee_id = None
    response = None
    manager_access = (compare_digest(st.session_state.get("team_access", b""), sha256(password.encode()).digest())
                      if is_shared else st.session_state.get("manager_demo", False))
    try:
        client = shared_client(database_url, sqlite_path) if is_shared else None
        access = st.session_state.get("employee_access")
        if access:
            if is_shared:
                response = client.get_employee_dashboard_state(*access)
                if response is not None:
                    employee_id = access[0]
            elif compare_digest(access[1], sha256(demo_credential(access[0]).encode()).digest()):
                employee_id = access[0]
            if not employee_id:
                st.session_state.pop("employee_access", None)
        if not employee_id and not manager_access:
            show_manager_entry(password, client)
            return
        if client is None:
            client = get_client()
        if response is None:
            response = client.get_dashboard_state()
    except (StoreUnavailable, ValueError, TypeError) as error:
        st.error(str(error))
        return
    if not response["ok"]:
        st.title("门店排班")
        st.error(response["message"])
        return
    data = response["data"]
    version = response["version"]
    if not isinstance(client, MockClient):
        sync_workspace(client, version, data.get("invitations", []), monotonic() + 7)
    if employee_id:
        try:
            show_employee_workspace(client, response, employee_id,
                                    fingerprint=access[1] if is_shared else None)
        except StoreUnavailable as error:
            st.error(str(error))
        return
    default_day = data.get("demo_date") or next(
        (row["start_at"][:10] for row in data.get("schedule", [])), DATE)
    days = tuple(data.get("schedule_dates") or (default_day,))
    today = datetime.now(TZ).date().isoformat()
    if isinstance(client, MockClient) and today in days:
        default_day = today
    elif default_day not in days:
        default_day = days[0]
    date = st.session_state.get("schedule_day", default_day)
    if date not in days:
        st.session_state.pop("schedule_day", None)
        date = default_day
    days, date = select_roster_week(days, date, "manager_roster_week")
    schedule_open = st.session_state.get("show_schedule", False)
    if "payroll_by_date" in data:
        payroll = data["payroll_by_date"].get(date, {})
        data = dict(data, metrics=payroll.get("metrics"), payroll_scope=payroll.get("scope"),
                    historical_day=payroll.get("historical", False))
    names = {row["id"]: row["name"] for row in data.get("employees", [])}
    scenario = data.get("scenario")
    store_id = data.get("manager_store_id")
    store_name = next((row["name"] for row in data.get("stores", []) if row["id"] == store_id), "")
    pages = PAGES if isinstance(client, MockClient) else PAGES + ("试排补班", "排班助手")
    if not schedule_open:
        with st.sidebar:
            st.markdown(f"**{store_name or '门店排班'}**")
            st.caption("店长工作台")
            from ui.agent_panel import show_model_selector

            show_model_selector("manager")
            st.button("退出登录", width="stretch", on_click=logout)
            st.divider()
            if is_shared:
                st.caption(f"团队共享 · 版本 {version}")
                st.button("刷新共享排班", width="stretch")
            else:
                with st.expander("演示控制"):
                    scenario_options = SCENARIOS if isinstance(client, MockClient) else top_level.DEMO_SCENARIOS
                    selected = st.selectbox("演示场景", scenario_options, format_func=scenario_options.get)
                    st.button("加载选中场景", width="stretch", on_click=save_action_result,
                              args=(client.reset_demo_scenario, version, selected))
                    st.button("重置当前场景", width="stretch", on_click=save_action_result,
                              args=(client.reset_demo_scenario, version, scenario or "normal"))
                    if scenario:
                        st.caption(f"当前场景 · {scenario_options.get(scenario, scenario)}")
                    if not isinstance(client, MockClient):
                        start, end = ("07:30", "11:30") if data.get("coverage_demo") else ("09:00", "11:00")
                        st.caption(f"演示从林小满 11 月 28 日 {start}–{end} 请假开始。")
                        # Demo scenarios share the fixed source leave used by integration tests.
                        st.button("触发演示请假", key="trigger_agent_demo", on_click=save_action_result,
                                  args=(client.submit_leave_event, version, {
                                      "employee_id": "E1", "start_at": f"2026-11-28T{start}:00+08:00",
                                      "end_at": f"2026-11-28T{end}:00+08:00", "reason": "发烧请假"}))

    heading, action = st.columns([3, 1], vertical_alignment="center")
    with heading:
        title = f"{store_name or '门店'}一周班表" if schedule_open else f"{store_name or '门店'}排班"
        st.title(title)
        label = (f"{day_label(days[0])} 至 {day_label(days[-1])}"
                 if schedule_open and len(days) > 1 else day_label(date))
        st.caption(f"{label} · 团队共享" if is_shared else
                   f"{label} · 共享演示班表" if scenario else label)
    with action:
        if schedule_open:
            st.button("返回工作台", width="stretch", on_click=close_schedule)
        else:
            st.button("查看班表", width="stretch", type="primary", on_click=open_schedule)

    active = [event for event in data.get("events", [])
              if event["status"] in ACTIVE_STATUSES and event["start_at"].startswith(date)]
    if schedule_open:
        show_week_chart(data, days, store_id)
        show_candidate_reasons(data, names, days, "week")
        return

    show_feedback()
    if st.session_state.get("workspace_page") not in pages:
        st.session_state.workspace_page = pages[0]
    with st.container(key="workspace_nav"):
        page = st.radio("工作台栏目", pages, horizontal=True, key="workspace_page", label_visibility="collapsed")

    if page == "门店总览":
        if len(days) > 1:
            show_week_selector(days, date)
        show_schedule(data, client, version, names, date, active, store_name)
        show_recent_records(data)
    elif page == "员工名册":
        if is_shared and manager_access:
            if notice := st.session_state.pop("employee_account_notice", None):
                st.success(notice)
            show_employee_account_management(client, data)
        show_directory(data, store_id, date)
    elif page == "智能体执行":
        st.subheader("智能体执行")
        model_client = get_default_model_client()
        if model_client:
            st.caption(f"模型已配置 · {model_client.config.model}")
            if st.button("测试模型 API 连通"):
                try:
                    with st.spinner("正在验证模型 JSON 响应…"):
                        probe = model_client.probe_connection()
                    st.success(f"连接成功 · {probe['model']} · {probe['elapsed_ms']} 毫秒")
                except Exception as error:
                    st.error(f"连接失败 · {type(error).__name__} · {error}")
        else:
            st.warning("未配置模型密钥，智能体使用默认工具流程。")
        if not isinstance(client, MockClient):
            st.button("重新规划待处理事项", on_click=save_action_result,
                      args=(client.refresh_agent, version))
        events = data.get("events", [])
        if not events:
            st.info("登记请假后，在这里查看工具调用、候选方案和协商结果。")
        for event in reversed(events):
            st.markdown(f"**{event['id']} · {STATES.get(event['status'], event['status'])} · {period(event)}**")
            explanation = event.get("result_explanation")
            if explanation:
                st.write(explanation["summary"])
                st.caption("结果说明来源 · " + ("模型" if explanation.get("source") == "model" else "执行记录"))
                if explanation.get("reasons"):
                    st.caption("调整依据 · " + "；".join(explanation["reasons"][:5]))
            show_agent_details(event, names)
        with st.expander("固定场景验收与对照"):
            st.caption("在独立演示状态中运行八种场景。E2 在拒绝场景中拒绝，在部分回复场景中只补到 09:00；其他模拟员工同意。")
            st.caption("每个场景分别使用默认工具流程和已配置的模型。模型未配置或失败时，模型决策次数为 0。")
            if st.button("运行模型与规则对照"):
                from workflow.evaluation import run_demo_evaluation
                progress = st.progress(0, text="准备独立验收场景")
                with st.spinner("运行独立场景并复核覆盖、工时及成本…"):
                    st.session_state.agent_evaluation = run_demo_evaluation(
                        on_progress=lambda completed, total: progress.progress(
                            completed / total, text=f"已完成 {completed} / {total} 组场景"))
            evaluated = st.session_state.get("agent_evaluation")
            if evaluated:
                st.dataframe([{
                    "场景": top_level.DEMO_SCENARIOS[row["scenario"]],
                    "策略": "默认工具流程" if row["mode"] == "rules" else "模型优先",
                    "结果": STATES.get(row["status"], row["status"]), "覆盖率 %": row["coverage_percent"],
                    "硬约束违规": row["hard_violations"], "补位费用": money(row["replacement_cost_cents"]),
                    "相对原计划": money(row["cost_change_cents"]), "邀请次数": row["invitations"],
                    "模型决策次数": row["model_decisions"], "规划耗时 ms": row["planning_ms"],
                } for row in evaluated], hide_index=True)
                st.download_button("下载验收结果", json.dumps(evaluated, ensure_ascii=False, indent=2),
                                   file_name="agent-evaluation.json", mime="application/json")
    elif page == "变更单":
        show_reports(data, names)
    elif page == "事件回放":
        show_replay(data, names, date)
    elif page == "试排补班":
        show_engine_preview(client, date, version)
    elif page == "排班助手":
        from ui.agent_panel import manager_assistant

        manager_assistant(client, date, names, store_id, save_action_result, version)


if __name__ == "__main__":
    main()
