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

- `engine.fixtures.make_demo_state()` 返回周五 20:30 的门店快照。400 名员工分布在枢纽、商场、办公区和社区等 10 家虚拟门店，规模为每店 26–52 人。数据包含周一至周五已完成工时，以及周六至下周一的早、中、晚班和分时段岗位需求。员工的休息日、可用时间、技能及模拟时薪各有差异。固定种子保证每次生成相同场景。
- 周五晚，S1 枢纽店的 E1 临时请假，周六 07:30–11:30 缺一名持证资深咖啡师，两名兼职及其他岗位保持覆盖。E2 本周已有 36 小时，可补完整班次。E3 已工作 39 小时，补班后超限。E6 只能到岗前半段，E7 同时段已在服务岗。其他门店也有可供审批的借调候选。
- `engine.scenarios.make_store_scenario(with_leave=False)` 生成同一份排班的请假前基线。`engine.fixtures.make_regression_state()` 保留先前的固定样例，供原有测试及依赖原日期或员工编号的演示使用。模拟工时、需求与时薪属于实训设定，统计按付薪时间段计算。
- `engine.api.calculate_weekly_hours(state, employee_id)` 以每个自然周的周一日期为键，返回 `completed_hours`、`scheduled_hours` 和 `total_hours`。后两项按有效班次与已完成记录的时间并集计算，重叠时间优先计入已完成工时。
- `engine.api.validate_assignment(state, assignment)` 接收员工 ID、门店 ID、岗位、开始和结束时间（字段为 `employee_id`、`store_id`、`role`、`start_at`、`end_at`），返回结构化校验结果。该接口用于新增班次，调用方先从输入状态移除要被替换的班段、拆分请假影响，再提交建议安排。

引擎初版将规则放在 `state["rules"]`。其中 `role_requirements` 按岗位配置技能、证书及可选员工身份，`weekly_limits` 按身份配置模拟上限，可设 `default`。有效班次状态为 `scheduled`、`confirmed`、`in_progress`。已结束工作通过 `worked_time` 提供。撤回、取消及拒绝的请假不参与冲突检查。跨店提交使用同一个校验入口，并检查该员工在所有门店的有效班次。

班次和可用时间采用带时区的 ISO 8601 半开区间。规则时区支持 `UTC` 或固定偏移，模拟数据用 `+08:00`，兼容 Python 3.7。Python 3.9+ 在具有相应时区数据时也支持 IANA 时区名称。启动测试时从仓库根目录执行 `python -m unittest -v`。

## 岗位缺口与候选接口

- `detect_gaps(state)` 返回缺口数组，每项包含 `store_id`、`role`、`start_at`、`end_at`、`missing`。每段先扣除有效请假，再从有效班次匹配有资格的员工。同一时段全门店最多为每人计算一个岗位。相邻时段缺岗人数相同则合并。同门店、同岗位的重叠需求窗口取最大人数。
- `find_candidates(state, gap)` 返回 `candidates`、`excluded`、`ranking_order`。候选包含 `employee_id`、`assignment`、`cost`（分）、`weekly_hours`（涉及自然周的当前工时合计）、`weekly_hours_by_week` 和 `requires_transfer`。排除项包含 `employee_id` 与 `violations`。默认只筛本店，显式传入 `allow_cross_store=True` 可纳入外店候选，并标记需要借调。流程层在员工同意后，仍应拿最新有效排班调用硬约束校验。

## 三档统计与建议安排

- `calculate_metrics(state)` 要求 `state["snapshots"]["original"]` 和 `state["snapshots"]["after_leave"]` 是同一事件的班次快照数组。当前有效班次扣除仍生效的请假后作为 `final`。可通过 `snapshots["scope"]` 传入 `start_at`、`end_at` 和可选 `store_id`，将三档都裁剪到同一统计范围。省略范围时比较全部班次，多个事件并行时建议指定范围并使用同一事件基线。
- 三档分别返回计划工资 `cost` 与 `hours_by_employee`，并返回两种成本差和各自的分员工工时差。采用同一输入状态的时薪（整数分每小时），按员工合计时长后四舍五入到分。工时历史用于周上限校验，计划工资统计只计有效排班，不计待确认班次。
- `solve_gaps(state, gaps)` 输入缺口数组，返回 `assignments`、`unresolved_gaps` 和 `strategy`。按时间、门店、岗位依次选择合规本店人选，临时加入排班供后续校验。输出是整段补位建议，需要流程层确认后落盘。剩余缺口表示此次贪心策略未填补，可以交给流程层尝试借调或其他策略。

快速联调示例

```python
from engine.api import calculate_metrics, detect_gaps, find_candidates, solve_gaps
from engine.fixtures import make_demo_state

state = make_demo_state()
gaps = detect_gaps(state)
ranking = find_candidates(state, gaps[0])
proposals = solve_gaps(state, gaps)
metrics = calculate_metrics(state)
```

## SQLite 模拟数据

`engine/data/demo.sqlite3` 是周五晚请假场景的数据库快照，可直接用 SQLite 工具查看。门店、员工、技能与证书、可用时间、排班、已完成工时、请假、岗位需求及班次快照分别存表。规则配置和场景元数据存放在 `scenario_settings`。表定义见 `engine/schema.sql`。

引擎可以直接读取数据库并复用已有接口：

```python
from engine.api import detect_gaps
from engine.database import load_demo_state

state = load_demo_state()
gaps = detect_gaps(state)
```

从项目根目录运行 `python -m engine.database --output engine/data/demo-copy.sqlite3` 可生成一份新副本。重新生成默认文件用 `python -m engine.database --replace`，会覆盖原文件。数据库用于读取和分发模拟场景，协商、回复和审批的运行状态仍由流程集成负责写入。

## 独立开发

在 feature/engine 分支开发，测试放 engine/tests/，本地依赖清单放 engine/requirements.txt（需要时创建）。使用自有 fixtures，不能写根目录 data/state.json。公共契约变更先协商，再由集成人修改。
