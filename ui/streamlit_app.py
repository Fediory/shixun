"""Streamlit entry point. Run with python -m streamlit run ui/streamlit_app.py."""
from datetime import date as calendar_date, datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from html import escape
import os
from pathlib import Path
import sys
from urllib.parse import quote
from uuid import uuid4

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import top_level
from shared_store import SharedScheduleStore, StoreUnavailable
from ui.mock_client import DATE, SCENARIOS, TZ, MockClient

ROLES = {
    "senior": "持证咖啡师",
    "part_time": "兼职",
    "intern": "实习生",
    "service": "门店服务",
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
PAGES = ("门店总览", "员工名册", "变更单", "事件回放")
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
    return top_level.SharedScheduleClient(store)


def get_client():
    if os.getenv("SHIXUN_UI_BACKEND") == "mock":
        if "mock_client" not in st.session_state:
            st.session_state.mock_client = MockClient()
        return st.session_state.mock_client
    if "local_client" not in st.session_state:
        st.session_state.local_client = top_level.LocalDemoClient()
    return st.session_state.local_client


def save_action_result(method, version, *args, **kwargs):
    try:
        response = method(uuid4().hex, *args, expected_version=version, **kwargs)
    except StoreUnavailable as error:
        response = dict(ok=False, message=str(error), questions=[])
    st.session_state.feedback = response


def run_action(method, version, *args, **kwargs):
    save_action_result(method, version, *args, **kwargs)
    st.rerun()


def record_reply(client, version, invitation_id, employee_id, answer, reason_key):
    reason = st.session_state.get(reason_key, "") if answer == "no" else ""
    save_action_result(client.handle_candidate_reply, version, invitation_id, employee_id, answer, reason=reason)


def time_of(value):
    return datetime.fromisoformat(value).strftime("%H:%M") if value else "—"


def period(row):
    return f"{time_of(row.get('start_at'))}–{time_of(row.get('end_at'))}"


def money(cents):
    if cents is None:
        return "—"
    return f"¥{cents / 100:,.2f}"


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
            kind = "replacement" if shift["id"].startswith("replacement-") else (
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


def show_payroll(metrics, employees, scope, store_name, *, engine=False, preview=False):
    """Use paid time in the displayed scope, independent of weekly hours."""
    current = metrics.get("final", {})
    cost = current.get("cost")
    if cost is None:
        return

    st.subheader("试排工资" if preview else "计划出勤工资")
    total_label = "试排合计" if preview else "当前班表合计"
    st.markdown(f"**{total_label} {money(cost)}**")
    if scope:
        day = scope["start_at"][:10]
        location = f"{store_name} · " if store_name else ""
        windows = "、".join(period(row) for row in scope.get("periods", [scope]))
        st.caption(f"{location}{day} · {windows} · 按时薪和计划出勤时长计算")
    with st.expander("工资怎么算"):
        st.caption("每人小计 = 时薪 × 计薪时长。请假时段从计薪时长中扣除。")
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
    return (
        f"<p>事件 {escape(order['event_id'])}　规则 {escape(order.get('rule_version', '—'))}</p>"
        f"{costs}<p>补位增加 {money(metrics.get('replacement_increment'))}　"
        f"相对原计划 {money(metrics.get('change_from_original'))}</p>"
        f"<h3>有变化的员工工时（小时）</h3>{hours_table}{''.join(schedules)}"
        f"<h3>候选顺序</h3>{ranking}<h3>排除依据</h3>{exclusions}<h3>操作日志</h3>{logs}"
    )


def submit_manual_leave(client, version, day):
    start = st.session_state[f"leave_start_{day}"]
    end = st.session_state[f"leave_end_{day}"]
    if end <= start:
        st.session_state.feedback = dict(ok=False, message="结束时间要晚于开始时间。", questions=[])
        return
    midnight = datetime.fromisoformat(f"{day}T00:00:00+08:00")
    save_action_result(client.submit_leave_event, version, dict(
        employee_id=st.session_state[f"leave_employee_{day}"],
        start_at=(midnight + timedelta(minutes=start)).isoformat(),
        end_at=(midnight + timedelta(minutes=end)).isoformat(),
        reason=st.session_state[f"leave_reason_{day}"],
    ))


def submit_natural_leave(client, version, day):
    save_action_result(client.submit_leave_event, version, dict(
        message=st.session_state.get(f"leave_message_{day}", ""),
        context={"simulate_unavailable": st.session_state.get(f"leave_unavailable_{day}", False)},
    ))


def show_leave_form(client, version, data, names, day, *, expanded=False):
    first_shift = next((row for row in data.get("schedule", []) if row["start_at"].startswith(day)), None)
    start_minute, end_minute = 420, 660
    if first_shift:
        start, end = (datetime.fromisoformat(first_shift[key]) for key in ("start_at", "end_at"))
        start_minute = start.hour * 60 + start.minute
        end_minute = min(1440, end.hour * 60 + end.minute + 1440 * (end.date() - start.date()).days)

    def clock(minute):
        return f"{minute // 60:02d}:{minute % 60:02d}"
    example_name = names.get(first_shift["employee_id"], "") if first_shift else ""
    with st.expander("登记请假", expanded=expanded):
        mode = st.radio("登记方式", ("填请假单", "粘贴请假消息"), horizontal=True)
        if mode == "粘贴请假消息":
            with st.form(f"natural_leave_{day}"):
                st.text_area("请假消息", key=f"leave_message_{day}",
                             placeholder=f"{example_name} {day} {clock(start_minute)}到{clock(end_minute)}请假".strip())
                if isinstance(client, MockClient):
                    st.checkbox("模拟模型不可用", key=f"leave_unavailable_{day}")
                st.form_submit_button("提交请假消息", type="primary", width="stretch",
                                      on_click=submit_natural_leave, args=(client, version, day))
            return

        local = [e["id"] for e in data.get("employees", [])
                 if e.get("store_id") == data.get("manager_store_id")]
        if not local:
            st.info("加载本店员工后即可登记。")
            return
        with st.form(f"manual_leave_{day}"):
            default_employee = first_shift["employee_id"] if first_shift else None
            index = local.index(default_employee) if default_employee in local else 0
            st.selectbox("请假员工", local, index=index, format_func=lambda key: names[key],
                         key=f"leave_employee_{day}")
            start_col, end_col = st.columns(2)
            step = 60 if isinstance(client, MockClient) else 30
            start_index = start_minute // step
            end_index = min(1440, end_minute + step - 1) // step
            with start_col:
                st.selectbox("开始时间", range(0, 1440, step), index=start_index, format_func=clock,
                             key=f"leave_start_{day}")
            with end_col:
                st.selectbox("结束时间", range(step, 1441, step), index=end_index - 1, format_func=clock,
                             key=f"leave_end_{day}")
            st.text_input("请假原因（选填）", key=f"leave_reason_{day}")
            st.form_submit_button("提交请假", type="primary", width="stretch",
                                  on_click=submit_manual_leave, args=(client, version, day))


def show_events(client, version, data, names, active):
    st.subheader("待处理事项")
    invitations = {row["event_id"]: row for row in data.get("invitations", [])
                   if row["status"] == "pending"}
    for event in active:
        event_id = event["id"]
        status = event["status"]
        st.html(f'<div class="event-anchor" id="{escape(event_anchor(event_id))}"></div>')
        st.markdown(f"**{names.get(event['employee_id'], event['employee_id'])}请假 · {period(event)}**")
        invitation = invitations.get(event_id)
        if invitation:
            employee_id = invitation["employee_id"]
            candidate = names.get(employee_id, employee_id)
            order = event.get("invitation_order", [])
            current = next((row for row in order if row["employee_id"] == employee_id), None)
            if current:
                st.markdown(f"**等候{candidate}回复 · 第 {current['rank']} 顺位**")
                st.caption(f"时薪 {money(current['hourly_rate'])}/小时 · 补这班 {money(current['cost'])}")
                skipped = [row for row in order if row["rank"] < current["rank"] and row["reasons"]]
                for row in skipped:
                    name = names.get(row["employee_id"], row["employee_id"])
                    st.text(f"第 {row['rank']} 顺位 · {name} · {money(row['hourly_rate'])}/小时")
                    st.caption("，".join(row["reasons"]))
                st.caption("先按岗位资格筛选，再按补班费用排序。同价时，周工时少的优先。")
            else:
                st.write(f"等候 {candidate} 回复")
            st.caption(f"以下操作用于模拟{candidate}的回复。")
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
        if status == "pending_approval":
            st.write("本店暂无人能补这班。是否向其他门店借人？")
            yes, no = st.columns(2)
            if yes.button("批准借调", key="approve_" + event_id, type="primary", width="stretch"):
                run_action(client.approve_or_assign_transfer, version, event_id, "approve")
            if no.button("驳回提案", key="reject_" + event_id, width="stretch"):
                run_action(client.approve_or_assign_transfer, version, event_id, "reject")
        if status == "pending_transfer":
            st.write("已批准借调。请选择一位员工并确认入班。")
            transfer_ids = event.get("transfer_candidates", [
                e["id"] for e in data.get("employees", []) if e.get("store_id") != data.get("manager_store_id")
            ])
            with st.form("assign_" + event_id):
                employee_id = st.selectbox("借调员工", transfer_ids, format_func=lambda key: names[key])
                if st.form_submit_button("校验并确认入班", type="primary", width="stretch",
                                         disabled=not transfer_ids):
                    run_action(client.approve_or_assign_transfer, version, event_id, "assign_transfer",
                               payload={"employee_id": employee_id, "confirmed": True})
        if status == "unresolved":
            st.caption("这班仍缺人。")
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


@st.cache_data(show_spinner=False)
def engine_sample(database_revision):
    from ui.engine_preview import load_sample, summarize

    state = load_sample()
    gaps, metrics = summarize(state)
    return state, gaps, metrics


@st.cache_data(show_spinner=False)
def engine_ranking(gap, database_revision):
    from engine.api import find_candidates

    state, _, _ = engine_sample(database_revision)
    return find_candidates(state, gap)


def show_engine_preview():
    from ui.engine_preview import display_period, preview_candidate, summarize, violation_text

    database_revision = (ROOT / "engine" / "data" / "demo.sqlite3").stat().st_mtime_ns
    state, gaps, metrics = engine_sample(database_revision)
    names = {employee["id"]: employee["name"] for employee in state["employees"]}
    stores = {store["id"]: store["name"] for store in state["stores"]}
    st.caption("枢纽店样例从小李请假开始。选择人选，看看补班后的班表和费用。")
    hours_scope = state["snapshots"]["scope"]
    scope_day = hours_scope["start_at"][:10]
    home = hours_scope["store_id"]
    store_column, date_column = st.columns(2)
    store = store_column.selectbox("门店", list(stores), index=list(stores).index(home), format_func=stores.get)
    days = sorted({row["start_at"][:10] for row in state["shifts"] if row["store_id"] == store})
    if not days:
        st.info("该门店暂无排班。")
        return
    date = date_column.selectbox("排班日期", days, index=days.index(scope_day) if scope_day in days else 0)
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
        ranking = engine_ranking(day_gaps[selected], database_revision)
        choices = {row["employee_id"]: row for row in ranking["candidates"]}
        if choices:
            candidate_id = st.selectbox(
                "选择补班员工", list(choices),
                format_func=lambda eid: names[eid],
            )
            candidate = choices[candidate_id]
            st.caption(f"补这班需 {money(candidate['cost'])} · 补班前本周 {candidate['weekly_hours']:g} 小时")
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

    schedule = state["snapshots"]["after_leave"]
    displayed_gaps = day_gaps
    if preview:
        remaining, metrics = summarize(preview)
        displayed_gaps = [row for row in remaining if row["store_id"] == store and row["start_at"].startswith(date)]
        schedule = schedule + [preview["shifts"][-1]]
        st.success(f"{names[preview['shifts'][-1]['employee_id']]}可以补这个班 · 试排预览")
    coverage = "仍有班次缺人" if displayed_gaps else "当日岗位已覆盖"
    st.subheader("试排后的班表" if preview else "当前班表")
    st.caption(coverage)
    timeline([row for row in schedule if row["store_id"] == store], displayed_gaps, names, date)
    if store == home and date == scope_day:
        show_payroll(metrics, state["employees"], hours_scope, stores[home], engine=True, preview=bool(preview))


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


def login_team(password):
    expected = sha256(password.encode()).digest()
    entered = st.session_state.get("team_password_input", "")
    if compare_digest(sha256(entered.encode()).digest(), expected):
        st.session_state.team_access = expected
        st.session_state.pop("team_login_error", None)
    else:
        st.session_state.team_login_error = True


def show_manager_entry(team_password=None):
    with st.container(key="manager_entry"):
        st.title("门店排班")
        st.write("查看一周班表，处理请假和补班。")
        with st.container(border=True):
            st.subheader("店长登录")
            if team_password is None:
                if st.button("以演示店长登录", type="primary", width="stretch"):
                    st.session_state.manager_demo = True
                    st.rerun()
                return
            with st.form("team_login", clear_on_submit=True):
                st.text_input("团队访问口令", type="password", key="team_password_input")
                st.form_submit_button("进入共享工作台", type="primary", width="stretch",
                                      on_click=login_team, args=(team_password,))
            if st.session_state.get("team_login_error"):
                st.error("访问口令不正确。")


@st.fragment(run_every="8s")
def sync_workspace(client, displayed_version):
    try:
        if client.get_revision() != displayed_version:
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


def show_week_selector(days, selected_day):
    with st.container(key="week_picker"):
        st.radio(
            "一周排班日期", days, index=days.index(selected_day), key="roster_date",
            format_func=lambda value: day_label(value, short=True),
            horizontal=True, label_visibility="collapsed", on_change=switch_schedule_day,
        )


def show_schedule(data, client, version, names, day, active, store_name):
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
        if active:
            show_events(client, version, data, names, active)
        show_leave_form(client, version, data, names, day, expanded=not active)
        event_ids = {row["id"]: row for row in data.get("events", [])
                     if row["start_at"].startswith(day)}
        latest = next((order for order in reversed(data.get("change_orders", []))
                       if order["event_id"] in event_ids), None)
        if latest:
            event = event_ids[latest["event_id"]]
            label = f"{names.get(event['employee_id'], event['employee_id'])}请假"
            with st.expander(f"查看变更单 · {label}"):
                show_order(latest, names, "dashboard")


def show_week_chart(data, days, store_id):
    schedule = [row for row in data.get("schedule", [])
                if not store_id or row.get("store_id") == store_id]
    gaps = [row for row in data.get("gaps", [])
            if not store_id or row.get("store_id") == store_id]
    payroll = data.get("payroll_by_date", {})
    intervals = schedule + gaps + [row["scope"] for row in payroll.values() if row.get("scope")]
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
                replacement = row["id"].startswith("replacement-")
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
    if is_shared:
        password = _setting("SHIXUN_TEAM_PASSWORD")
        if not isinstance(password, str) or not password.strip():
            st.error("共享工作台需要配置团队访问口令。")
            return
        access = st.session_state.get("team_access", b"")
        if not compare_digest(access, sha256(password.encode()).digest()):
            show_manager_entry(password)
            return
        try:
            client = shared_client(database_url, sqlite_path)
            response = client.get_dashboard_state()
        except (StoreUnavailable, ValueError) as error:
            st.error(str(error))
            return
    else:
        if not st.session_state.get("manager_demo"):
            show_manager_entry()
            return
        client = get_client()
        response = client.get_dashboard_state()
    if not response["ok"]:
        st.title("门店排班")
        st.error(response["message"])
        return
    data = response["data"]
    version = response["version"]
    if is_shared:
        sync_workspace(client, version)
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
    schedule_open = st.session_state.get("show_schedule", False)
    if "payroll_by_date" in data:
        payroll = data["payroll_by_date"].get(date, {})
        data = dict(data, metrics=payroll.get("metrics"), payroll_scope=payroll.get("scope"))
    names = {row["id"]: row["name"] for row in data.get("employees", [])}
    scenario = data.get("scenario")
    store_id = data.get("manager_store_id")
    store_name = next((row["name"] for row in data.get("stores", []) if row["id"] == store_id), "")
    has_engine = all((ROOT / "engine" / path).is_file()
                                   for path in ("api.py", "database.py", "data/demo.sqlite3"))
    pages = PAGES + (("试排补班",) if has_engine else ())
    if not schedule_open:
        with st.sidebar:
            st.markdown(f"**{store_name or '门店排班'}**")
            st.caption("店长工作台")
            if st.button("退出登录", width="stretch"):
                for key in ("manager_demo", "team_access", "mock_client", "local_client", "feedback",
                            "workspace_page", "schedule_day", "show_schedule", "roster_date"):
                    st.session_state.pop(key, None)
                st.rerun()
            st.divider()
            if is_shared:
                st.caption(f"团队共享 · 版本 {version}")
                st.button("刷新共享排班", width="stretch")
            else:
                with st.expander("演示控制"):
                    selected = st.selectbox("演示场景", SCENARIOS, format_func=SCENARIOS.get)
                    st.button("加载选中场景", width="stretch", on_click=save_action_result,
                              args=(client.reset_demo_scenario, version, selected))
                    st.button("重置当前场景", width="stretch", on_click=save_action_result,
                              args=(client.reset_demo_scenario, version, scenario or "normal"))
                    if scenario:
                        st.caption(f"当前场景 · {SCENARIOS.get(scenario, scenario)}")

    heading, action = st.columns([3, 1], vertical_alignment="center")
    with heading:
        title = f"{store_name or '门店'}一周班表" if schedule_open else f"{store_name or '门店'}排班"
        st.title(title)
        label = (f"{day_label(days[0])} 至 {day_label(days[-1])}"
                 if schedule_open and len(days) > 1 else day_label(date))
        st.caption(f"{label} · 团队共享" if is_shared else
                   f"{label} · 独立演示会话" if scenario else label)
    with action:
        if schedule_open:
            st.button("返回工作台", width="stretch", on_click=close_schedule)
        else:
            st.button("查看班表", width="stretch", type="primary", on_click=open_schedule)

    active = [event for event in data.get("events", [])
              if event["status"] in ACTIVE_STATUSES and event["start_at"].startswith(date)]
    if schedule_open:
        show_week_chart(data, days, store_id)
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
        show_directory(data, store_id, date)
    elif page == "变更单":
        show_reports(data, names)
    elif page == "事件回放":
        show_replay(data, names, date)
    elif page == "试排补班":
        show_engine_preview()


if __name__ == "__main__":
    main()
