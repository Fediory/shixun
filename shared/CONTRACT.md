# 三人协作接口约定 v0.1

本文件是待三人联调确认的初始契约。engine、workflow、ui 分别独立开发；shared/、top_level.py、原 app.py、根目录配置由指定集成人统一维护。集成人身份待团队指定，任何成员不要自行更改公共签名。

## 分层与写入边界

CLI / Streamlit / 集成测试 → top_level → workflow → engine。

top_level 负责载入最新状态、检查版本、业务调用及统一持久化；workflow 返回转换后的状态；engine 提供不修改输入的计算函数。所有新界面只调 top_level。旧 app.py 暂保留独立 CLI 行为，迁移到统一入口是后续集成任务，本次仅建立目录与契约。

## 公共函数

所有函数返回统一字典，不把内部对象暴露给调用方。具体签名以根目录 top_level.py 为准。

| 函数 | 参数与用途 |
| --- | --- |
| submit_leave_event | request_id、payload、expected_version；payload 为结构化请假或 message 加解析 context |
| handle_candidate_reply | request_id、invitation_id、employee_id、answer、reason、expected_version；answer 为 yes/no/partial，partial 另带 start_at/end_at |
| approve_or_assign_transfer | request_id、event_id、action、payload、expected_version；action 区分 approve、reject、assign_transfer、confirm_contingency |
| refresh_agent / expire_invitations | request_id、expected_version；重新规划待处理事件 / 只处理超时邀请 |
| reset_demo_scenario | request_id、scenario_id、expected_version；重置是明确的写操作 |
| get_dashboard_state | 无参，只读当前状态与投影 |

request_id 是重试幂等键；相同键相同内容返回原结果，相同键不同内容报错。expected_version 不匹配时拒绝写入并返回 VERSION_CONFLICT；不能用旧页面状态覆盖最新状态。具体存储、锁和事务方案在集成时实现。

## 统一响应

```json
{
  "ok": true,
  "code": "OK",
  "message": "操作说明",
  "questions": [],
  "version": 1,
  "data": {
    "events": [], "invitations": [], "approvals": [],
    "schedule": [], "gaps": [], "metrics": {},
    "change_orders": [], "logs": []
  }
}
```

约定状态码：OK、NEEDS_INPUT、INVALID_INPUT、CONSTRAINT_VIOLATION、STALE_INVITATION、VERSION_CONFLICT、IDEMPOTENCY_CONFLICT、MODEL_UNAVAILABLE、NOT_FOUND、NOT_IMPLEMENTED。候选耗尽进入审批属于有效业务状态，可返回 OK，不能伪装为已完成。

## 数据字典

- employee：id、name、employment_type（full_time / part_time / intern）、skills、certifications、store_id、hourly_rate、availability。
- shift：id、employee_id、store_id、role、start_at、end_at、status。时间使用带时区的 ISO 8601，区间为左闭右开。
- worked_time：employee_id、start_at、end_at；只包含已完成时间，不与未来班次重复计算。
- leave_event：id、employee_id、start_at、end_at、reason、source_message、status、affected_shift_ids。
- invitation：id、event_id、employee_id、status、expires_at、schedule_version、reply、reason；新版另含 assignment（本次具体时段）、message。
- event 扩展：agent_goal、agent_target、remaining_gaps、agent_plan、agent_runs、agent_trace、reply_windows、confirmed_assignments、cost_summary；旧数据按缺省值兼容。
- approval_or_transfer：id、event_id、action、status、approver_id、source_store_id、employee_id、evidence。
- rule_set：version、timezone、weekly_limits、coverage_requirements、cost_rules；演示可配置 transfer_minutes、invitation_timeout_minutes。
- state：schema_version、version、employees、shifts、worked_time、leaves、events、invitations、approvals、snapshots、logs、processed_requests。

员工身份与技能不能合并成同一字段；每个员工在同一时段最多计入一个岗位。自然周按规则时区计算，跨周班次应拆分归属。

## 三档口径

metrics 包含 original（请假前）、after_leave（请假后未补位）、final（当前有效排班）三个快照，各含 cost 与 hours_by_employee。另含 replacement_increment = final.cost - after_leave.cost，以及 change_from_original = final.cost - original.cost。三档须使用相同统计范围、事件基线与规则版本，避免追加事件时混算。工时增量按员工同样计算；未确认借调不计入 final。金额建议采用整数分。

## 状态与审计

事件与邀请分开建模。事件可为 pending_parse、pending_solve、negotiating、pending_approval、pending_transfer、completed、unresolved、withdrawn；邀请可为 pending、accepted、rejected、expired、invalidated。

接受邀请时必须重新检查全部硬约束。批准应急提案只进入 pending_transfer，实际人员校验通过且确认入班后才可完成。日志记录事件、操作、前后版本、操作者、时间、候选及拦截依据。回放读取历史快照而不触发业务写入。

## 联调顺序

1. 三人确认字段、签名和各自 mock，用本目录契约作为唯一依据。
2. 集成人将 engine 与 workflow 接入 top_level，统一读写与日志；再迁移旧 CLI。
3. ui 从 mock 切换 top_level，验证异常、恢复及完整演示，再准备彩排和录屏。
