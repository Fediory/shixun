"""Employee conversations and manager scheduling assistant panels."""
import os
from hashlib import sha256
from uuid import uuid4

import streamlit as st

from engine import api as engine
from shared_store import StoreUnavailable
from ui.employee_access import EmployeeClient
from ui.engine_preview import preview_candidate
from workflow.deepseek import load_dotenv
from workflow.agent_runtime import configured_agent
from workflow.scheduling_agent import (
    ENERGY, MOODS, WILLINGNESS, POLICIES, draft_leave, draft_reply,
    inspect_upcoming, review_upcoming, parse_policy, rank_candidates, week_start,
)

SOURCES = {"model": "大模型建议", "rules": "本地规则建议", "fallback": "模型暂不可用，已按本地规则处理"}


def agent_model():
    load_dotenv()
    settings = dict(os.environ)
    keys = ("WORKFLOW_LLM_API_KEY", "WORKFLOW_LLM_BASE_URL", "WORKFLOW_LLM_MODEL",
            "WORKFLOW_LLM_TIMEOUT_SECONDS", "WORKFLOW_LLM_WIRE_API", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL",
            "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL")
    try:
        for key in keys:
            if key not in settings and key in st.secrets:
                settings[key] = st.secrets[key]
    except FileNotFoundError:
        pass
    return configured_agent(settings, st.session_state.get("selected_agent_model"))


def select_model(key):
    st.session_state.selected_agent_model = st.session_state[key]


def show_model_selector(location="login"):
    model = agent_model()
    if model is None:
        st.caption("智能体模型尚未连接，可配置 API 后启用。")
        return
    fingerprint = sha256((model.config.base_url + model.config.api_key).encode()).hexdigest()
    if st.session_state.get("agent_catalog_key") != fingerprint:
        try:
            available = model.list_models()
            excluded = ("image", "tts", "audio", "realtime", "embedding", "rerank", "speech", "search")
            choices = [name for name in available if name.startswith(("gpt-", "deepseek-", "claude-", "gemini-", "qwen", "glm-", "kimi-"))
                       and not any(word in name.lower() for word in excluded)]
            st.session_state.agent_models = list(dict.fromkeys([model.config.model, *choices]))
            st.session_state.agent_catalog_key = fingerprint
        except Exception:
            st.session_state.agent_models = [model.config.model]
    choices = st.session_state.get("agent_models", [model.config.model])
    selected = st.session_state.get("selected_agent_model", model.config.model)
    if selected not in choices:
        choices = [selected, *choices]
    key = f"agent_model_picker_{location}"
    st.selectbox("当前智能体模型", choices, index=choices.index(selected), key=key,
                 on_change=select_model, args=(key,))
    st.session_state.selected_agent_model = st.session_state[key]
    st.caption("API 已配置 · 请假、候选评估和补班协商使用所选模型")


def show_review(review, names, key):
    st.caption(f"{SOURCES.get(review['source'], '本地规则建议')} · {review['generated_at'][11:19]} 更新")
    if review.get("model"):
        st.caption(f"本次模型 · {review['model']}")
    st.caption(" → ".join(review["steps"]))
    if review.get("tool_trace"):
        with st.expander("本次智能体调用记录"):
            for item in review["tool_trace"]:
                st.write(f"{'完成' if item['ok'] else '需调整'} · {item['label']}")
    st.caption("补班费用包含 20% 补贴；仅按实际确认的补班时段计薪。")
    rows = review["candidates"]
    if not rows:
        st.info("当前没有愿意且符合条件的本店候选，可继续借调。")
        return
    st.dataframe([{"原费用顺位": row["previous_rank"], "建议顺位": row["rank"],
                   "员工": names.get(row["employee_id"], row["employee_id"]),
                   "补班费用": f"¥{row['cost'] / 100:.2f}", "简短原因": row["reason"]} for row in rows],
                 hide_index=True, width="stretch")
    with st.expander("查看候选人的当周日程与依据"):
        selected = st.selectbox("查看员工", [row["employee_id"] for row in rows], format_func=names.get,
                                 key=f"agent_profile_{key}")
        profile = next(row["profile"] for row in rows if row["employee_id"] == selected)
        st.dataframe([{"日期": row["date"], "工作时段": "、".join(row["periods"]) or "无工作安排"}
                      for row in profile["calendar"]], hide_index=True, width="stretch")
        st.caption(" · ".join(profile["facts"].values()))
        st.caption(f"排班负荷参考 {profile['workload_score']} / 100，综合周工时、连续工作、休息间隔和本人精力反馈。")


def employee_leave_chat(client, state, employee_id, day, save_action):
    key = f"leave_conversation_{employee_id}_{day}"
    st.caption(f"当前日期按 {day} 理解，你可以说明“明天”或具体日期。")
    message = st.text_area("说说你的请假安排", key=key,
                            placeholder="我周六上午要去医院，九点到十一点请假。", max_chars=1000)
    draft_key = key + "_draft"
    if st.button("整理请假单", type="primary"):
        with st.status("正在整理请假信息…", expanded=True) as progress:
            st.write("读取你的身份和实际班次")
            result = draft_leave(state, employee_id, message, day, agent_model())
            st.write("核对日期和请假时段")
            st.session_state[draft_key] = dict(result, message=message, version=state["version"])
            progress.update(label="请假信息已整理", state="complete")
    draft = st.session_state.get(draft_key)
    if not draft or draft["message"] != message:
        return
    st.caption(SOURCES[draft["source"]])
    for item in draft.get("tool_trace", []):
        st.caption(f"已调用 · {item['label']}")
    if not draft["ok"]:
        for question in draft["questions"]:
            st.info(question)
        return
    payload = draft["payload"]
    st.write(f"请假日期 {payload['start_at'][:10]} · {payload['start_at'][11:16]}–{payload['end_at'][11:16]}")
    st.write(f"原因 · {payload['reason'] or '未填写'}")
    if draft["version"] != state["version"]:
        st.info("班表已更新，请重新整理并核对请假单。")
        return
    if st.button("确认提交请假", type="primary"):
        save_action(EmployeeClient(client, employee_id).submit_leave_event, state["version"], payload)
        st.session_state.pop(draft_key, None)
        st.rerun()


def employee_checkin(client, state, employee_id, day, save_action):
    current = state.get("employee_checkins", {}).get(employee_id, {}).get(week_start(day), {})
    with st.expander("我的本周状态与补班意愿"):
        st.caption("这些反馈会用于本周的补班推荐，你可以随时更新。")
        with st.form(f"checkin_{employee_id}_{week_start(day)}"):
            energy = st.selectbox("精力状态", ENERGY, index=ENERGY.index(current.get("energy", "状态正常")))
            mood = st.selectbox("最近心情", MOODS, index=MOODS.index(current.get("mood", "暂不填写")))
            willingness = st.selectbox("补班意愿", WILLINGNESS,
                                      index=WILLINGNESS.index(current.get("willingness", "可以询问")))
            note = st.text_input("补充说明（选填）", value=current.get("note", ""), max_chars=500,
                                 placeholder="这周有些累，希望多休息；周日下午可以支援。")
            submitted = st.form_submit_button("更新本周状态", type="primary")
        if submitted:
            with st.spinner("正在更新状态和候选顺位…"):
                save_action(EmployeeClient(client, employee_id).update_employee_checkin, state["version"],
                            dict(day=day, energy=energy, mood=mood, willingness=willingness, note=note))
            st.rerun()


def employee_invitations(client, state, employee_id, save_action):
    invitations = [row for row in state["invitations"] if row["employee_id"] == employee_id and row["status"] == "pending"]
    if not invitations:
        return
    st.subheader("有人需要你补一班")
    events = {row["id"]: row for row in state["events"]}
    for invitation in invitations:
        gap = events[invitation["event_id"]]["gap"]
        st.write(f"{gap['start_at'][:10]} · {gap['start_at'][11:16]}–{gap['end_at'][11:16]}")
        from engine.costs import cover_multiplier, cover_payroll
        from engine.hours import interval
        employee = next(row for row in state["employees"] if row["id"] == employee_id)
        factor = cover_multiplier(state)
        left, right = interval(gap)
        rate = employee["hourly_rate"]
        amount = cover_payroll(rate, right - left, factor)
        st.caption(f"补班按 {factor:g} 倍计薪 · 基础时薪 ¥{rate/100:.2f} · 补班时薪 ¥{rate*factor/100:.2f} · 整班合计 ¥{amount/100:.2f}")
        key = "invitation_reply_" + invitation["id"]
        message = st.text_input("你能来吗？", key=key, placeholder="可以，10点以后能来。", max_chars=500)
        if st.button("整理我的回复", key=key + "_parse"):
            with st.spinner("正在核对可到岗时间…"):
                draft = draft_reply(message, gap, agent_model())
                st.session_state[key + "_draft"] = dict(draft, message=message, version=state["version"])
        draft = st.session_state.get(key + "_draft")
        if not draft or draft["message"] != message:
            continue
        if not draft["ok"]:
            st.info(draft["questions"][0])
            continue
        st.caption(SOURCES[draft["source"]])
        summary = "这次无法补班" if draft["answer"] == "no" else (
            f"可以补班 {draft['start_at'][11:16]}–{draft['end_at'][11:16]}")
        st.write(summary)
        if draft["answer"] == "yes":
            left, right = interval(draft)
            accepted_pay = cover_payroll(rate, right - left, factor)
            base_pay = cover_payroll(rate, right - left, 1)
            st.caption(f"本次补班 ¥{accepted_pay/100:.2f} = 基础工资 ¥{base_pay/100:.2f} + 补贴 ¥{(accepted_pay-base_pay)/100:.2f}")
        if draft["answer"] == "yes" and (draft["start_at"] != gap["start_at"] or draft["end_at"] != gap["end_at"]):
            st.caption("剩余时段会继续寻找其他人补班。")
        if draft["version"] != state["version"]:
            st.info("班表已更新，请重新整理回复。")
            continue
        if st.button("确认回复", key=key + "_confirm", type="primary"):
            save_action(EmployeeClient(client, employee_id).reply_to_invitation, state["version"], invitation["id"],
                        draft["answer"], reason=message, start_at=draft.get("start_at"), end_at=draft.get("end_at"))
            st.session_state.pop(key + "_draft", None)
            st.rerun()


def manager_assistant(client, day, names, store_id, save_action):
    state = client.get_preview_state()
    st.subheader("未来七天排班检查")
    st.caption(f"从 {day} 起检查岗位缺口、连续工作和员工休息意愿。班表或反馈变化后自动更新。")
    model = agent_model()
    cache_key = (state["version"], store_id, day, model.config.model if model else None)
    if st.session_state.get("upcoming_agent_key") != cache_key:
        with st.spinner("智能体正在检查未来七天…"):
            st.session_state.upcoming_agent = review_upcoming(state, store_id, day, model)
            st.session_state.upcoming_agent_key = cache_key
    assessment = st.session_state.upcoming_agent
    upcoming = assessment["report"]
    st.caption(SOURCES[assessment["source"]])
    if assessment["tool_trace"]:
        st.caption("已调用 · " + " → ".join(row["label"] for row in assessment["tool_trace"]))
    if assessment["issues"]:
        first = assessment["issues"][0]
        who = names.get(first.get("employee_id"), "")
        st.info(f"优先关注 · {first['date']} {who} {first['detail']}")
    for item in upcoming["gaps"]:
        gap = item["gap"]
        candidates = item["review"]["candidates"]
        suggestion = names.get(candidates[0]["employee_id"], candidates[0]["employee_id"]) if candidates else "暂无本店候选"
        st.write(f"{gap['start_at'][:10]} {gap['start_at'][11:16]}–{gap['end_at'][11:16]} 缺 {gap['missing']} 人 · 建议询问 {suggestion}")
    if not upcoming["gaps"]:
        st.success("未来七天的已配置岗位需求均有覆盖。")
    for item in upcoming["workload"]:
        facts = item["profile"]["facts"]
        st.write(f"{names[item['employee_id']]} · {item['day']} · {facts['days']} · {facts['checkin']}")
    if not upcoming["workload"]:
        st.caption("目前没有连续工作五天以上或明确希望休息的待排班提醒。")
    st.subheader("一句话试排")
    if not upcoming["gaps"]:
        st.caption("出现缺口后，在这里说出安排偏好即可试排。")
        return
    index = st.selectbox("需要安排的班次", range(len(upcoming["gaps"])), format_func=lambda i: (
        f"{upcoming['gaps'][i]['gap']['start_at'][:10]} · "
        f"{upcoming['gaps'][i]['gap']['start_at'][11:16]}–{upcoming['gaps'][i]['gap']['end_at'][11:16]} · "
        f"{upcoming['gaps'][i]['gap']['role']}"))
    gap = upcoming["gaps"][index]["gap"]
    with st.form("manager_agent_plan", border=False):
        message = st.text_input("这班怎么安排", placeholder="这次优先照顾连续上班的人，看看谁适合来补班。", max_chars=500)
        generate = st.form_submit_button("生成试排方案", type="primary")
    event = next((row for row in state["events"] if row["status"] in ("negotiating", "pending_approval")
                  and all(row["gap"].get(key) == gap.get(key) for key in ("store_id", "role", "start_at", "end_at"))), None)
    if generate and not message.strip():
        st.info("请写下这次补班的安排偏好。")
    if generate and message.strip():
        with st.status("正在试排…", expanded=True) as progress:
            st.write("理解安排偏好")
            model = agent_model()
            policy, policy_source = parse_policy(message, model)
            st.write("读取候选人日程，核对工时与休息")
            review = rank_candidates(state, gap, tried=event.get("tried", []) if event else (), policy=policy, model=model)
            st.write("重新校验人选，计算费用和工时变化")
            st.session_state.agent_plan = dict(review=review, version=state["version"], gap=gap,
                                               event_id=event["id"] if event else None, message=message)
            progress.update(label="方案已生成", state="complete")
    plan = st.session_state.get("agent_plan")
    if not plan or plan["gap"] != gap or plan["message"] != message:
        return
    st.write(f"安排偏好 · {POLICIES[plan['review']['policy']]}")
    show_review(plan["review"], names, "manager_plan")
    if not plan["review"]["candidates"]:
        return
    first = plan["review"]["candidates"][0]
    preview, violations = preview_candidate(state, first)
    if violations:
        st.warning("人选条件已变化，请重新试排。")
        return
    st.write(f"建议 {names[first['employee_id']]} 补班 · 增加 ¥{first['cost']/100:.2f} · "
             f"补班前本周 {first['weekly_hours']:g} 小时")
    target_day = gap["start_at"][:10]
    hours = engine.calculate_weekly_hours(preview, first["employee_id"]).get(week_start(target_day), {})
    st.caption(f"补班后本周 {hours.get('total_hours', 0):g} 小时。确认后向该员工发出邀请，员工回复后入班。")
    if plan["version"] != state["version"]:
        st.info("班表或员工状态已更新，请重新生成方案。")
    elif st.button("采用方案并发出补班邀请", type="primary"):
        # Preserve this reviewed order rather than immediately triggering another model call.
        try:
            st.session_state.feedback = client.apply_agent_review(uuid4().hex, plan["review"],
                plan["event_id"], gap, expected_version=plan["version"])
        except StoreUnavailable as error:
            st.session_state.feedback = dict(ok=False, message=str(error), questions=[])
        st.session_state.pop("agent_plan", None)
        st.rerun()
