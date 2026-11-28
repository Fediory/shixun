# 成员 A 规则与优化

本目录由成员 A 独立维护。实现文件、单元测试、合成数据和模型训练代码均放在本目录；不要修改 workflow/ 或 ui/。

## 任务

- 正式工、兼职、实习生与技能资格分开建模，同一时间人员不重复计入多个岗位。
- 多日期与自然周工时，区分已完成工时和未来已排班。
- 保留原排班、请假后未补位、最终排班三档成本和工时。
- 技能、可用性、班次和请假冲突、工时上限硬校验，输出计算依据。
- 用合成数据实现轻量疲劳度预测；评分仅供排序参考，不替代硬约束。
- 有余力再增加 OR-Tools 多人、多缺口联合优化。

## 对外契约

建议公开函数放在 api.py：validate_assignment(state, assignment)、find_candidates(state, gap)、calculate_metrics(state)、solve_gaps(state, gaps)。全部接收和返回可 JSON 序列化的字典；不得修改传入 state，不负责磁盘写入。

校验返回 {"valid": bool, "violations": [{"code": str, "message": str, "evidence": dict}]}。排序结果保留每名候选的成本、工时、疲劳参考和排序理由。完整契约见 ../shared/CONTRACT.md。

## 第一批可用接口

- `engine.fixtures.make_demo_state()` 返回独立的模拟数据，包含 6 名员工、局部请假、跨店班次和跨自然周班次。每次调用都会生成新状态。
- `engine.api.calculate_weekly_hours(state, employee_id)` 以每个自然周的周一日期为键，返回 `completed_hours`、`scheduled_hours` 和 `total_hours`。后两项按有效班次与已完成记录的时间并集计算，重叠时间优先计入已完成工时。
- `engine.api.validate_assignment(state, assignment)` 接收员工 ID、门店 ID、岗位、开始和结束时间（字段为 `employee_id`、`store_id`、`role`、`start_at`、`end_at`），返回结构化校验结果。该接口用于新增班次，调用方先从输入状态移除要被替换的班段、拆分请假影响，再提交建议安排。

引擎初版将规则放在 `state["rules"]`。其中 `role_requirements` 按岗位配置技能、证书及可选员工身份，`weekly_limits` 按身份配置模拟上限，可设 `default`。有效班次状态为 `scheduled`、`confirmed`、`in_progress`。已结束工作通过 `worked_time` 提供。撤回、取消及拒绝的请假不参与冲突检查。跨店提交使用同一个校验入口，并检查该员工在所有门店的有效班次。

班次和可用时间采用带时区的 ISO 8601 半开区间。规则时区支持 `UTC` 或固定偏移，模拟数据用 `+08:00`，兼容 Python 3.7。Python 3.9+ 在具有相应时区数据时也支持 IANA 时区名称。启动测试时从仓库根目录执行 `python -m unittest -v`。

## 独立开发

在 feature/engine 分支开发，测试放 engine/tests/，本地依赖清单放 engine/requirements.txt（需要时创建）。使用自有 fixtures，不能写根目录 data/state.json。公共契约变更先协商，再由集成人修改。
