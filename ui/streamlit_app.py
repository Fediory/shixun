"""Streamlit entry point. Run with python -m streamlit run ui/streamlit_app.py."""
from datetime import date as calendar_date, datetime, timedelta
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
from ui.mock_client import DATE, SCENARIOS, MockClient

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


def get_client():
    if os.getenv("SHIXUN_UI_BACKEND") == "mock":
        if "mock_client" not in st.session_state:
            st.session_state.mock_client = MockClient()
        return st.session_state.mock_client
    if "local_client" not in st.session_state:
        st.session_state.local_client = top_level.LocalDemoClient()
    return st.session_state.local_client


def record_action(method, version, *args, **kwargs):
    st.session_state.feedback = method(uuid4().hex, *args, expected_version=version, **kwargs)


def run_action(method, version, *args, **kwargs):
    record_action(method, version, *args, **kwargs)
    st.rerun()


def record_reply(client, version, invitation_id, employee_id, answer, reason_key):
    reason = st.session_state.get(reason_key, "") if answer == "no" else ""
    record_action(client.handle_candidate_reply, version, invitation_id, employee_id, answer, reason=reason)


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


def timeline(schedule, gaps, names, date, active_events=()):
    def on_day(row):
        return row["start_at"].startswith(date)

    schedule = [row for row in schedule if on_day(row)]
    gaps = [row for row in gaps if on_day(row)]
    rows = sorted(schedule, key=lambda row: (row["role"] != "senior", row["start_at"], row["id"]))
    if not rows and not gaps:
        st.info("当天暂无排班。")
        return

    axis_start = min(7, min(datetime.fromisoformat(row["start_at"]).hour for row in rows + gaps))

    def minutes(value):
        clock = datetime.fromisoformat(value)
        offset = (clock.date() - datetime.fromisoformat(date).date()).days * 24
        return (offset + clock.hour - axis_start) * 60 + clock.minute

    axis_end = max(11, axis_start + (max(minutes(row["end_at"]) for row in rows + gaps) + 59) // 60)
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

    ticks = "".join(
        f"<span>{hour % 24:02d}:00</span>" for hour in range(axis_start, axis_end + 1)
    )
    lanes = []
    for row in rows:
        name = names.get(row["employee_id"], row["employee_id"])
        role = ROLES.get(row["role"], row["role"])
        kind = "replacement" if row["id"].startswith("replacement-") else (
            "senior" if row["role"] == "senior" else "other"
        )
        label = period(row) + (" · 补班" if kind == "replacement" else "")
        lanes.append(
            f'<div class="timeline-row"><span class="staff-name">{escape(name)}<small>{escape(role)}</small></span>'
            f'<div class="track">{block(row, label, kind)}</div></div>'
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
    st.html(
        '<div class="timeline"><div class="timeline-row timeline-axis">'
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
        st.caption(f"{location}{day} {period(scope)} · 按时薪和计划出勤时长计算")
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


def show_leave_form(client, version, data, names):
    with st.expander("登记请假", expanded=not data.get("events")):
        mode = st.radio("登记方式", ("填请假单", "粘贴请假消息"), horizontal=True)
        if mode == "粘贴请假消息":
            with st.form("natural_leave"):
                message = st.text_area("请假消息", placeholder="小李明天7到11点请假")
                unavailable = st.checkbox("模拟模型不可用") if isinstance(client, MockClient) else False
                if st.form_submit_button("提交请假消息", type="primary", width="stretch"):
                    run_action(client.submit_leave_event, version,
                               {"message": message, "context": {"simulate_unavailable": unavailable}})
            return

        local = [e["id"] for e in data.get("employees", [])
                 if e.get("store_id") == data.get("manager_store_id")]
        if not local:
            st.info("加载本店员工后即可登记。")
            return
        with st.form("manual_leave"):
            employee = st.selectbox("请假员工", local, format_func=lambda key: names[key])
            start_col, end_col = st.columns(2)
            step = 60 if isinstance(client, MockClient) else 30
            scope = data.get("payroll_scope", {})
            defaults = [datetime.fromisoformat(scope[key]) for key in ("start_at", "end_at")]

            def clock(minute):
                return f"{minute // 60:02d}:{minute % 60:02d}"

            start_index, end_index = [(item.hour * 60 + item.minute) // step for item in defaults]
            with start_col:
                start = st.selectbox("开始时间", range(0, 1440, step), index=start_index, format_func=clock)
            with end_col:
                end = st.selectbox("结束时间", range(step, 1441, step), index=end_index - 1, format_func=clock)
            reason = st.text_input("请假原因（选填）")
            if st.form_submit_button("提交请假", type="primary", width="stretch"):
                if end <= start:
                    st.error("结束时间要晚于开始时间，请调整后再提交。")
                    return
                date = data.get("demo_date", DATE)
                midnight = datetime.fromisoformat(f"{date}T00:00:00+08:00")
                start_at = (midnight + timedelta(minutes=start)).isoformat()
                end_at = (midnight + timedelta(minutes=end)).isoformat()
                run_action(client.submit_leave_event, version,
                           dict(employee_id=employee, start_at=start_at, end_at=end_at, reason=reason))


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


def show_replay(data, names):
    events = data.get("replay_events", data.get("events", []))
    if not events:
        st.write("登记请假后可回放处理过程。")
        return

    current_day = data.get("demo_date", DATE)
    selected_day = st.date_input("按排班日期查找", calendar_date.fromisoformat(current_day))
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


def show_manager_entry():
    with st.container(key="manager_entry"):
        st.title("门店排班")
        st.write("查看当天班表，处理请假和补班。")
        with st.container(border=True):
            st.subheader("店长登录")
            if st.button("以演示店长登录", type="primary", width="stretch"):
                st.session_state.manager_demo = True
                st.rerun()


def main():
    st.set_page_config(page_title="门店排班", layout="wide", initial_sidebar_state="auto")
    st.html(f"<style>{STYLE_PATH.read_text(encoding='utf-8')}</style>")
    if not st.session_state.get("manager_demo"):
        show_manager_entry()
        return
    client = get_client()
    response = client.get_dashboard_state()
    feedback = st.session_state.get("feedback")
    if not response["ok"]:
        st.title("门店排班")
        st.error(response["message"])
        return
    data = response["data"]
    version = response["version"]
    date = data.get("demo_date") or next(
        (row["start_at"][:10] for row in data.get("schedule", [])), DATE)
    names = {row["id"]: row["name"] for row in data.get("employees", [])}
    scenario = data.get("scenario")
    store_id = data.get("manager_store_id")
    store_name = next((row["name"] for row in data.get("stores", []) if row["id"] == store_id), "")
    with st.sidebar:
        st.caption(f"{store_name} · 店长" if store_name else "本店店长")
        if st.button("退出登录", width="stretch"):
            for key in ("manager_demo", "mock_client", "local_client", "feedback"):
                st.session_state.pop(key, None)
            st.rerun()
        st.divider()
        st.header("演示控制")
        selected = st.selectbox("演示场景", SCENARIOS, format_func=SCENARIOS.get)
        if st.button("加载选中场景", width="stretch"):
            run_action(client.reset_demo_scenario, version, selected)
        if st.button("重置当前场景", width="stretch"):
            run_action(client.reset_demo_scenario, version, scenario or "normal")
        if scenario:
            st.caption(f"当前场景 · {SCENARIOS.get(scenario, scenario)}")

    st.title(f"{store_name}排班" if store_name else "门店排班")
    day = calendar_date.fromisoformat(date)
    weekday = "一二三四五六日"[day.weekday()]
    date_label = f"{day.year}年{day.month}月{day.day}日 周{weekday}"
    scope = data.get("payroll_scope")
    st.caption(f"{date_label} · 高峰 {period(scope)} · 演示数据" if scope else date_label)
    if feedback and feedback.get("message"):
        if feedback["ok"]:
            st.html(f'<div class="feedback-success" role="status">{escape(feedback["message"])}</div>')
        else:
            st.warning(feedback["message"])
            for question in feedback["questions"]:
                st.write(question)
    active = [event for event in data.get("events", []) if event["status"] in ACTIVE_STATUSES]
    tabs = ("今日班表", "变更单", "事件回放")
    has_engine = all((ROOT / "engine" / path).is_file()
                                   for path in ("api.py", "database.py", "data/demo.sqlite3"))
    panels = st.tabs(tabs + ("试排补班",) if has_engine else tabs)
    schedule_tab, report_tab, history_tab = panels[:3]
    with schedule_tab:
        gaps = [gap for gap in data.get("gaps", []) if gap["start_at"].startswith(date)]
        has_shifts = any(row["start_at"].startswith(date) for row in data.get("schedule", []))
        if gaps:
            message = "今天还有班次缺人"
            next_step = "点班表上的缺口，可查看对应的待处理事项。" if active else "在班表上查看缺人的时段和岗位。"
        else:
            message = "今天的班都排齐了" if has_shifts else "今天暂无排班"
            next_step = "收到员工请假时，可以在这里登记。" if not active else "你仍可查看待处理事项。"
        tone = "attention" if gaps else "ready"
        st.html(
            f'<div class="day-status {tone}"><strong>{message}</strong>'
            f'<span>{next_step}</span></div>'
        )
        left, right = st.columns([1.65, 1], gap="large")
        with left:
            st.subheader("班次时间轴")
            timeline(data.get("schedule", []), gaps, names, date, active)
            metrics = data.get("metrics", {})
            if metrics:
                show_payroll(metrics, data.get("employees", []), data.get("payroll_scope"), store_name)
        with right:
            if active:
                show_events(client, version, data, names, active)
            show_leave_form(client, version, data, names)
            latest = next(reversed(data.get("change_orders", [])), None)
            if latest:
                event = next((row for row in data.get("events", []) if row["id"] == latest["event_id"]), None)
                label = f"{names.get(event['employee_id'], event['employee_id'])}请假" if event else latest["event_id"]
                with st.expander(f"查看变更单 · {label}"):
                    show_order(latest, names, "dashboard")
    with report_tab:
        show_reports(data, names)
    with history_tab:
        show_replay(data, names)
    if has_engine:
        with panels[3]:
            show_engine_preview()


if __name__ == "__main__":
    main()
